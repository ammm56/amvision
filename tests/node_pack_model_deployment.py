"""在隔离的本机嵌入式服务中登记 ONNX 构建，验证分类部署 REST 和子进程。"""

from hashlib import sha256
from time import perf_counter, sleep

import cv2
import numpy as np
import psutil

from backend.service.application.models.registry.yolov8_model_service import (
    SqlAlchemyYoloV8ModelService,
    YoloV8BuildRegistration,
    YoloV8TrainingOutputRegistration,
)
from tests.api_test_support import build_test_headers, create_api_test_context
from tests.node_pack_model_runtime import CASES


def _register(context, model, labels):
    """按类别顺序独立登记两个版本。占位 checkpoint 仅供登记，推理只加载 ONNX。"""
    storage = context.dataset_storage
    key = "fixture-" + "-".join(labels)
    prefix = "projects/project-1/models/" + key
    checkpoint, classes, artifact = (
        prefix + "/best.pt",
        prefix + "/labels.txt",
        prefix + "/classifier.onnx",
    )
    storage.write_bytes(checkpoint, b"unused registration fixture")
    storage.write_text(classes, "\n".join(labels) + "\n")
    storage.write_bytes(artifact, model)
    service = SqlAlchemyYoloV8ModelService(session_factory=context.session_factory)
    version_id = service.register_training_output(
        YoloV8TrainingOutputRegistration(
            project_id="project-1",
            training_task_id=key,
            model_name=key,
            model_scale="s",
            dataset_version_id="synthetic",
            checkpoint_file_id=key + "-checkpoint",
            checkpoint_file_uri=checkpoint,
            labels_file_id=key + "-labels",
            labels_file_uri=classes,
            task_type="classification",
            metadata={
                "category_names": list(labels),
                "input_size": {"height": 8, "width": 8},
            },
        )
    )
    build_id = service.register_build(
        YoloV8BuildRegistration(
            project_id="project-1",
            source_model_version_id=version_id,
            build_format="onnx",
            runtime_backend="onnxruntime",
            runtime_precision="fp32",
            build_file_id=key + "-onnx",
            build_file_uri=artifact,
            conversion_task_id=key + "-build",
        )
    )
    return version_id, build_id


def _run(context, model, matrix, expected, labels):
    """以真实部署子进程执行与当前类别顺序匹配的 ROI，检查进程身份和退出。"""
    client = context.client
    version_id, build_id = _register(context, model, labels)
    base = "/api/v1/models/classification/deployment-instances"
    response = client.post(
        base,
        json={
            "project_id": "project-1",
            "model_type": "yolov8",
            "model_build_id": build_id,
            "display_name": "fixture-" + labels[0],
        },
    )
    assert response.status_code == 201, response.text
    deployment = response.json()
    assert deployment["runtime_execution_mode"] == "onnxruntime:fp32:cpu"
    assert deployment["model_version_id"] == version_id
    assert deployment["model_build_id"] == build_id
    url = base + "/" + deployment["deployment_instance_id"]
    rows = []
    start = perf_counter()
    try:
        started = client.post(url + "/sync/start")
        assert started.status_code == 200, started.text
        while True:
            response = client.get(url + "/sync/health")
            assert response.status_code == 200, response.text
            health = response.json()
            if health["process_state"] == "running" and health["warmed_instance_count"]:
                break
            assert perf_counter() - start < 40 and not health["last_error"], health
            sleep(0.1)
        startup_ms = (perf_counter() - start) * 1000
        process = psutil.Process(health["process_id"])
        assert process.is_running()
        for (name, x, y, _, mapping, threshold), reference in zip(
            CASES, expected["rows"], strict=True
        ):
            if mapping != labels:
                continue
            roi = matrix[y : y + 8, x : x + 8]
            assert sha256(roi.tobytes()).hexdigest() == reference["roi"]
            ok, png = cv2.imencode(".png", roi)
            assert ok
            before = perf_counter()
            result = client.post(
                url + "/infer",
                data={"input_transport_mode": "memory", "top_k": "2"},
                files={"input_image": (name + ".png", png.tobytes(), "image/png")},
            )
            total = (perf_counter() - before) * 1000
            assert result.status_code == 200, result.text
            payload = result.json()
            assert payload.get("model_build_id") == build_id, payload
            assert payload["model_version_id"] == version_id
            assert (
                payload["deployment_instance_id"]
                == deployment["deployment_instance_id"]
            )
            assert payload["labels"] == list(labels)
            assert payload["runtime_session_info"]["metadata"]["provider_names"] == [
                "CPUExecutionProvider"
            ]
            assert payload["image_width"] == payload["image_height"] == 8
            assert payload["top_category"] == payload["categories"][0]
            categories = []
            for actual, ref in zip(
                payload["categories"], reference["categories"], strict=True
            ):
                assert [actual["class_id"], actual["class_name"]] == ref[:2]
                probability = actual["probability"]
                assert np.isfinite(probability) and 0 <= probability <= 1
                np.testing.assert_allclose(probability, ref[2], atol=1e-6, rtol=1e-6)
                categories.append([*ref[:2], probability])
            defects = [
                i for i, label, p in categories if label == "NG" and p >= threshold
            ]
            decision = "NG" if defects else "OK"
            assert defects == reference["defects"] and decision == reference["decision"]
            rows.append(
                {
                    "case": name,
                    "png_sha256": sha256(png).hexdigest(),
                    "categories": categories,
                    "decision": decision,
                    "total_ms": total,
                    **{
                        k: payload[k]
                        for k in (
                            "decode_ms",
                            "preprocess_ms",
                            "infer_ms",
                            "postprocess_ms",
                            "serialize_ms",
                        )
                    },
                }
            )
        status = client.get(url + "/sync/health").json()
        assert status["process_id"] == process.pid and status["restart_count"] == 0
    finally:
        stopped = client.post(url + "/sync/stop")
        assert stopped.status_code == 200, stopped.text
    assert stopped.json()["process_state"] == "stopped" and not process.is_running()
    return {
        "labels": labels,
        "version": version_id,
        "build": build_id,
        "runtime": deployment["runtime_execution_mode"],
        "startup_ms": startup_ms,
        "restart_count": 0,
        "shutdown_confirmed": True,
        "results": rows,
    }


def deployment_check(root, model, matrix, expected):
    """测试根目录下使用独立数据库、对象存储、队列、Broker 和真实子进程。"""
    root.mkdir()
    context = create_api_test_context(root, database_name="deploy.db")
    try:
        with context.client as client:
            client.headers.update(build_test_headers(scopes="models:read,models:write"))
            return [
                _run(context, model, matrix, expected, labels)
                for labels in dict.fromkeys(c[4] for c in CASES)
            ]
    finally:
        context.session_factory.engine.dispose()
