"""本机重标定、测试集评估、转换和三个调用入口的一致性验收。"""

import json
import os
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image

from tests.integration import yolo_model_full_chain_smoke as smoke
from tests.integration.test_anomaly_recalibration import _prepare


def _run(client, route, **params):
    """按正式任务状态等待，保留失败阶段与任务标识。"""
    task = client.post(
        "/models/anomaly/" + route, json={"project_id": "project-1", **params}
    )
    return smoke.poll_task(
        client=client, task_id=task["task_id"], label=route, timeout_seconds=1200
    )["result"]


def _publish(client, deployment):
    """选取仓库双轨示例中的异常检测分支，绑定本轮创建的候选部署。"""
    template, app = smoke.load_workflow_example_documents(
        "anomaly_dual_track_inspection"
    )
    keep = {"decode_request_image", "anomaly_request_input", "detect_unknown_anomaly"}
    template["nodes"] = [n for n in template["nodes"] if n["node_id"] in keep]
    template["edges"] = [
        e
        for e in template["edges"]
        if e["source_node_id"] in keep and e["target_node_id"] in keep
    ]
    template["template_inputs"] = [
        p for p in template["template_inputs"] if p["target_node_id"] in keep
    ]
    template["template_outputs"] = [
        p for p in template["template_outputs"] if p["source_node_id"] in keep
    ]
    key = uuid4().hex[:8]
    template["template_id"] = app["template_ref"]["template_id"] = (
        "verification-template-" + key
    )
    app["application_id"] = "verification-app-" + key
    ports = {p["input_id"] for p in template["template_inputs"]} | {
        p["output_id"] for p in template["template_outputs"]
    }
    app["bindings"] = [b for b in app["bindings"] if b["template_port_id"] in ports]
    node = next(
        n for n in template["nodes"] if n["node_type_id"] == "core.model.anomaly"
    )
    node["parameters"].update(deployment_instance_id=deployment, gray_zone_margin=0.0)
    smoke.save_workflow_example_documents(
        client=client, project_id="project-1", template=template, application=app
    )
    runtime = client.post(
        "/workflows/app-runtimes",
        json={
            "project_id": "project-1",
            "application_id": app["application_id"],
            "request_timeout_seconds": 60,
        },
    )
    return "/workflows/app-runtimes/" + runtime["workflow_runtime_id"]


def _pixels(storage, key):
    """对照原图坐标的灰度热图和实际二值掩膜。"""
    with Image.open(storage.resolve_filesystem_path(key)) as image:
        return np.asarray(image.convert("L"))


def _compare(storage, reference, other):
    """阈值和判定严格一致。同一构建和 CPU 后端比对逐像素输出。"""
    for field in (
        "is_anomalous",
        "verdict",
        "decision_threshold",
        "pixel_threshold",
        "gray_zone",
    ):
        assert reference[field] == other[field], field
    assert reference["anomaly_score"] == pytest.approx(other["anomaly_score"], abs=1e-5)
    for key in ("mask_object_key", "heatmap_object_key"):
        np.testing.assert_array_equal(
            _pixels(storage, reference[key]), _pixels(storage, other[key])
        )


def _channels(client, storage, build_id, samples, rows):
    """同步直调、工作流与异步请求按样本标识比对，轮流启停候选通道。"""
    base = "/models/anomaly"
    deployment = client.post(
        base + "/deployment-instances",
        json={
            "project_id": "project-1",
            "model_type": "patchcore",
            "model_build_id": build_id,
            "runtime_backend": "onnxruntime",
            "runtime_precision": "fp32",
            "device_name": "cpu",
        },
    )
    did = deployment["deployment_instance_id"]
    url = base + "/deployment-instances/" + did
    endpoint = _publish(client, did)
    direct = {}

    def inputs(pic):
        return {
            "model_type": "patchcore",
            "image_base64": smoke.build_image_base64_payload(pic)["image_base64"],
            "save_result_image": False,
        }

    client.post(url + "/sync/start")
    try:
        client.post(endpoint + "/start")
        try:
            for sid, pic in samples.items():
                value = client.post(url + "/infer", json=inputs(pic))
                assert value["model_build_id"] == build_id
                assert value["verdict"] == rows[sid]["predicted_label"]
                assert abs(value["anomaly_score"] - rows[sid]["score"]) <= 0.001
                direct[sid] = value
                run = client.post(
                    endpoint + "/invoke",
                    params={"response_mode": "run"},
                    json={
                        "input_bindings": {
                            "request_image_base64": smoke.build_image_base64_payload(
                                pic
                            ),
                            "anomaly_deployment_request": {
                                "value": {"deployment_instance_id": did}
                            },
                        },
                        "timeout_seconds": 60,
                    },
                )
                assert run["state"] == "succeeded", run.get("error")
                output = run["outputs"]
                for port in ("mask", "heatmap"):
                    assert (
                        output[port + "_image"]["object_key"]
                        == output["anomaly_result"][port + "_object_key"]
                    )
                _compare(storage, value, output["anomaly_result"])
        finally:
            client.post_no_json(endpoint + "/stop")
    finally:
        client.post_no_json(url + "/sync/stop")
    client.post(url + "/async/start")
    try:
        for sid, pic in samples.items():
            job = client.post(
                base + "/inference-tasks",
                json={
                    "project_id": "project-1",
                    "deployment_instance_id": did,
                    **inputs(pic),
                },
            )
            task = job["task_id"]
            smoke.poll_task(
                client=client, task_id=task, label="async", timeout_seconds=90
            )
            value = client.get(f"{base}/inference-tasks/{task}/result")["payload"]
            assert value["model_build_id"] == build_id
            _compare(storage, direct[sid], value)
    finally:
        client.post_no_json(url + "/async/stop")


def test_recalibrated_patchcore_delivery(tmp_path, monkeypatch):
    """只在本轮项目创建模型与运行实例，不对比标定集上的拟合精度。"""
    vid = os.environ.get("AMVAR_DELIVERY_PATCHCORE")
    if not vid:
        pytest.skip("需提供含独立 val 和 test 的本机 PatchCore 版本")
    from backend.service.application.datasets.workspace_analysis import image_path
    from tests.integration import (
        test_non_detection_runtime_backend_smoke_matrix as matrix,
    )

    monkeypatch.setenv(
        "AMVISION_PROJECTS__ITEMS",
        json.dumps([{"project_id": "project-1", "display_name": "verification"}]),
    )
    port = smoke.find_free_port(5760, 5799)
    processes = smoke.start_service_processes(
        run_dir=tmp_path, port=port, service_timeout_seconds=120
    )
    client = smoke.SmokeApiClient(
        base_url=f"http://127.0.0.1:{port}",
        token=smoke.DEFAULT_TOKEN,
        timeout_seconds=160,
    )
    factory = matrix.SessionFactory(
        matrix.DatabaseSettings(
            url=f"sqlite:///{(tmp_path / 'runtime/amvision.db').as_posix()}"
        )
    )
    try:
        storage = matrix._create_dataset_storage(tmp_path / "storage")
        ctx = SimpleNamespace(session_factory=factory, dataset_storage=storage)
        _, source, dataset, _, val = _prepare(ctx, vid, include_test=True)
        samples = {
            s.sample_id: image_path(storage, dataset, s)
            for s in dataset.samples
            if s.split == "test"
        }
        assert samples and samples.keys().isdisjoint(s.sample_id for s in val)
        result = _run(
            client,
            "recalibration-tasks",
            model_version_id=source,
            dataset_version_id=dataset.dataset_version_id,
        )
        candidate = result["model_version_id"]
        assert candidate != source and result["source_model_version_id"] == source
        build = _run(
            client,
            "conversion-tasks",
            source_model_version_id=candidate,
            target_format="onnx",
            precision="fp32",
        )
        assert build["source_model_version_id"] == candidate
        for version in (source, candidate):
            evaluation = _run(
                client,
                "evaluation-tasks/from-model",
                model_version_id=version,
                dataset_version_id=dataset.dataset_version_id,
                device="cpu",
                split_name="test",
            )
            assert evaluation["model_version_id"] == version
            rows = {
                r["sample_id"]: r
                for r in storage.read_json(evaluation["predictions_object_key"])
            }
            assert rows.keys() == samples.keys()
            report = storage.read_json(evaluation["report_object_key"])
            print(
                version, len(rows), report["image_f1"], report["pixel_f1"], flush=True
            )
        _channels(client, storage, build["model_build_id"], samples, rows)
    finally:
        factory.engine.dispose()
        client.close()
        smoke.stop_managed_processes(processes)
