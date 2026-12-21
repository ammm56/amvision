"""运行 python -m tests.node_pack_model，采集 D 阶段合成模型与大图 T2 对照。"""

import json
import tempfile
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import numpy as np

from tests import node_pack_model_runtime as fixture
from tests.test_author_node_sdk import _runtime
from tests.test_node_pack_workflow_execution import (
    CONSUMER,
    RUNTIMES,
    _change,
    _client,
    _documents,
)
from tests.test_node_pack_workflow_recovery import _publish_and_bind
from tests.test_node_sdk_images import _request


def model_bytes():
    """生成固定权重二分类器。红通道首像素为 128 时两个 logit 均为零。"""
    from onnx import TensorProto, checker, numpy_helper
    from onnx import helper as h

    weights = np.zeros((192, 2), np.float32)
    weights[0, 1] = 1
    bias = np.array(
        [
            0,
            -(np.float32(128) / np.float32(255) - np.float32(0.485))
            / np.float32(0.229),
        ],
        np.float32,
    )
    graph = h.make_graph(
        [
            h.make_node("Flatten", ["image"], ["x"]),
            h.make_node("Gemm", ["x", "w", "b"], ["z"]),
            h.make_node("Softmax", ["z"], ["out"], axis=1),
        ],
        "fixture",
        [h.make_tensor_value_info("image", TensorProto.FLOAT, [1, 3, 8, 8])],
        [h.make_tensor_value_info("out", TensorProto.FLOAT, [1, 2])],
        [numpy_helper.from_array(weights, "w"), numpy_helper.from_array(bias, "b")],
    )
    model = h.make_model(graph, ir_version=8, opset_imports=[h.make_opsetid("", 13)])
    checker.check_model(model)
    return model.SerializeToString()


def package(root, model):
    """创建独立包，锁定当前环境依赖版本，嵌入与平台相同的模型字节。"""
    from amvar_node_sdk.packaging import build_backend, json_bytes

    imports = {name: name for name in ("numpy", "onnxruntime")}
    manifest = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": CONSUMER,
        "version": "1.0.0",
        "module": "example_inspect",
        "sdk": ">=1.1,<2",
        "displayName": "模型对照",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node"],
        "entrypoints": {"backend": "custom_nodes.example_inspect.runtime:register"},
        "compatibility": {
            "api": ">=0.1,<1",
            "runtime": ">=3.12",
            "pythonDistributions": [f"{k}=={version(k)}" for k in imports],
        },
        "imports": imports,
        "timeout": {"defaultSeconds": 20, "maxSeconds": 30},
        "customNodeCatalogPath": "catalog.json",
    }
    common = {
        "category": "example.model",
        "implementation_kind": "custom-node",
        "runtime_kind": "python-callable",
        "version": "1.0.0",
        "node_pack_id": CONSUMER,
        "node_pack_version": "1.0.0",
        "parameter_schema": {"type": "object", "additionalProperties": False},
    }
    image = {"name": "image", "display_name": "原图", "payload_type_id": "image-ref.v1"}
    result = {
        "name": "result",
        "display_name": "判定",
        "payload_type_id": "example.prediction.v1",
    }
    catalog = {
        "node_definitions": [
            dict(
                **common,
                node_type_id="custom.example.frame",
                display_name="合成图",
                output_ports=[image],
            ),
            dict(
                **common,
                node_type_id="custom.example.inspect",
                display_name="分类",
                input_ports=[image],
                output_ports=[result],
            ),
        ],
        "payload_contracts": [
            {
                "payload_type_id": result["payload_type_id"],
                "display_name": "判定",
                "transport_kind": "inline-json",
                "json_schema": {"type": "object", "required": ["image", "rows", "ms"]},
            }
        ],
    }
    source = (
        Path(fixture.__file__).read_text(encoding="utf-8-sig")
        + f"\nMODEL = {model!r}\n"
    )
    return build_backend(
        root / "model.zip",
        publisher="example-tools",
        release="model-1",
        manifest=manifest,
        files={"catalog.json": json_bytes(catalog), "runtime.py": source.encode()},
    ).read_bytes()


def documents():
    """把原图源直接接到分类节点，输出结构化判定。"""
    from backend.contracts.workflows.workflow_graph import (
        WorkflowGraphEdge,
        WorkflowGraphNode,
    )

    template, app = _documents()
    source = WorkflowGraphNode(node_id="frame", node_type_id="custom.example.frame")
    edge = WorkflowGraphEdge(
        edge_id="pixels",
        source_node_id="frame",
        source_port="image",
        target_node_id="inspect",
        target_port="image",
    )
    output = template.template_outputs[0].model_copy(
        update={"payload_type_id": "example.prediction.v1"}
    )
    return template.model_copy(
        update={
            "nodes": (source, *template.nodes),
            "edges": (edge,),
            "template_outputs": (output,),
        }
    ), app


def compare(expected, actual):
    """结构和判定逐项严格核对，FP32 原始概率单独对比。"""
    assert expected["image"] == actual["image"]
    for left, right in zip(expected["rows"], actual["rows"], strict=True):
        for row in (left, right):
            json.dumps(row, allow_nan=False)
        assert {k: v for k, v in left.items() if k not in ("raw", "categories")} == {
            k: v for k, v in right.items() if k not in ("raw", "categories")
        }, right
        np.testing.assert_allclose(
            right["raw"], left["raw"], atol=1e-6, rtol=1e-6, equal_nan=False
        )
        for a, b in zip(left["categories"], right["categories"], strict=True):
            assert a[:2] == b[:2]
            np.testing.assert_allclose(
                a[2], b[2], atol=1e-6, rtol=1e-6, equal_nan=False
            )


def platform_predict(root, matrix, model, storage):
    """使用平台分类会话加载固定模型，旁路记录传给 ORT 的张量与原始输出。"""
    from dataclasses import replace

    import cv2

    from backend.service.application.runtime.predictors.yolov8.classification.onnxruntime import (
        OnnxRuntimeYoloV8ClassificationRuntimeSession as Session,
    )
    from backend.service.application.runtime.predictors.yolov8.classification.onnxruntime import (
        RuntimeTargetSnapshot,
        YoloV8ClassificationPredictionRequest,
    )

    path = root / "fixture.onnx"
    path.write_bytes(model)
    target = RuntimeTargetSnapshot(
        project_id="project-1",
        model_id="fixture",
        model_type="yolov8",
        model_version_id="v1",
        model_build_id="fixture-onnx",
        model_name="fixture",
        model_scale="s",
        task_type="classification",
        source_kind="model-build",
        runtime_profile_id=None,
        runtime_backend="onnxruntime",
        device_name="cpu",
        runtime_precision="fp32",
        input_size=(8, 8),
        labels=("OK", "NG"),
        runtime_artifact_file_id="fixture",
        runtime_artifact_storage_uri=path.name,
        runtime_artifact_path=path,
        runtime_artifact_file_type="onnx",
    )
    runtime = Session.load(dataset_storage=storage, runtime_target=target)
    run = runtime.session.run
    observed = {}

    def capture(names, inputs):
        """转发实际推理调用，记录原始的输入及返回值。"""
        observed["tensor"] = inputs["image"]
        outputs = run(names, inputs)
        observed["raw"] = outputs[0]
        return outputs

    runtime.session.run = capture
    rows = []
    for name, x, y, _, labels, threshold in fixture.CASES:
        runtime.runtime_target = replace(target, labels=labels)
        roi = matrix[y : y + 8, x : x + 8]
        ok, png = cv2.imencode(".png", roi)
        assert ok
        result = runtime.predict(
            YoloV8ClassificationPredictionRequest(
                top_k=2, save_result_image=False, input_image_bytes=png.tobytes()
            )
        )
        assert result.runtime_session_info.metadata["provider_names"] == [
            "CPUExecutionProvider"
        ]
        categories = [
            [c.class_id, c.class_name, c.probability] for c in result.categories
        ]
        rows.append(
            fixture.summarize(
                name, roi, observed["tensor"], observed["raw"], categories, threshold
            )
        )
    return {"image": sha256(matrix).hexdigest(), "rows": rows}


def measure(root, count=3):
    """在独立安装库预热一轮，串行调用 count 轮，返回逐次耗时。"""
    from amvar_node_sdk import ImageOutput
    from backend.service.application.workflows.node_sdk_images import prepare_images
    from tests.node_pack_model_deployment import deployment_check

    model = model_bytes()
    matrix = fixture.frame()
    image = ImageOutput(5000, 5000, "BGR24", memoryview(matrix).cast("B"))
    copy_ms = []
    expected = fixture.predict(matrix, model)
    assert [r["decision"] for r in expected["rows"]] == ["OK", "NG", "NG", "OK", "OK"]
    assert expected["rows"][1]["raw"] == [[0.5, 0.5]]
    deployments = deployment_check(root / "deployments", model, matrix, expected)
    data = package(root, model)
    client, factory = _client(root)
    times = []
    try:
        with client:
            platform_result = platform_predict(
                root, matrix, model, client.app.state.dataset_storage
            )
            compare(expected, platform_result)
            _change(client, CONSUMER, data, enabled=True)
            from backend.nodes.local_node_pack_loader import LocalNodePackLoader

            loader = LocalNodePackLoader(client.app.state.node_pack_root)
            loader.refresh()
            loader.isolated_registration = True
            registry = _runtime(loader).get_runtime_registry()
            node = registry.get_node_definition("custom.example.inspect")
            handler = registry.resolve_handler(node_definition=node)
            docs = documents()
            runtime, _ = _publish_and_bind(client, docs, "模型对照")
            url = RUNTIMES + "/" + runtime
            start = client.post(url + "/start")
            assert start.status_code == 200, start.text
            try:
                for index in range(count + 1):
                    copy_start = perf_counter()
                    _, copies = prepare_images({"image": image}, ("image",))
                    elapsed = (perf_counter() - copy_start) * 1000
                    assert not np.shares_memory(matrix, copies["image"])
                    assert np.array_equal(matrix, copies["image"])
                    del copies
                    if index:
                        copy_ms.append(elapsed)
                    request, store = _request(node, matrix)
                    try:
                        before = perf_counter()
                        direct = fixture.predict(matrix, model)
                        dispatched = perf_counter()
                        sdk = handler(request)["result"]
                        invoked = perf_counter()
                        response = client.post(
                            url + "/invoke", json={"input_bindings": {}}
                        )
                        end = perf_counter()
                        assert response.status_code == 200, response.text
                        assert response.json()["state"] == "succeeded", response.text
                        workflow = response.json()["results"]["result"]
                        for actual in (direct, sdk, workflow):
                            compare(expected, actual)
                        if index:
                            times.append(
                                {
                                    k: dict(
                                        total=duration * 1000,
                                        outside_algorithm=duration * 1000
                                        - sum(row["ms"].values()),
                                        **row["ms"],
                                    )
                                    for k, row, duration in (
                                        ("direct", direct, dispatched - before),
                                        ("sdk", sdk, invoked - dispatched),
                                        ("workflow", workflow, end - invoked),
                                    )
                                }
                            )
                    finally:
                        store.clear()
            finally:
                client.post(url + "/stop").raise_for_status()
    finally:
        factory.engine.dispose()
    import platform

    import psutil

    from amvar_node_sdk import __version__ as sdk_version
    from backend.version import BACKEND_VERSION

    process = psutil.Process()
    return {
        "platform": BACKEND_VERSION,
        "sdk": sdk_version,
        "cpu": platform.processor(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "libraries": {k: version(k) for k in ("numpy", "onnx", "onnxruntime")},
        "affinity": process.cpu_affinity()
        if hasattr(process, "cpu_affinity")
        else None,
        "background_process_count": len(psutil.pids()),
        "power_policy": None,
        "driver": None,
        "device": "CPUExecutionProvider FP32",
        "ort_intra_op_threads": 1,
        "platform_session_threads": "ORT default",
        "arrival": "sequential, no sleep",
        "warmup_rounds": 1,
        "concurrency": 1,
        "graph_sha256": sha256(docs[0].model_dump_json().encode()).hexdigest(),
        "input_spec": "5000x5000 BGR24 stride 15000, 8x8 ROI, no rotation or scaling, RGB NCHW ImageNet normalization",
        "cases_xy_red_labels_threshold": fixture.CASES,
        "criterion": "NG probability >= threshold after rounding to 6 decimals, no NMS",
        "atol": 1e-6,
        "rtol": 1e-6,
        "platform_predictor": "YOLOv8 classification Session.predict on lossless PNG ROIs",
        "deployment_api": deployments,
        "deployment_scope": "Embedded service, real synchronous workers and LocalBuffer broker. REST returns rounded categories. Raw tensors checked separately in Session.predict.",
        "scope": "Synthetic 2-class Gemm+Softmax. No field accuracy or production SLA. Workflow includes source, copy, API and worker. No queue or device wait probes.",
        "model_sha256": sha256(model).hexdigest(),
        "package_sha256": sha256(data).hexdigest(),
        "image": expected["image"],
        "cases": expected["rows"],
        "separate_prepare_images_copy_ms": copy_ms,
        "samples_ms": times,
    }


if __name__ == "__main__":
    base = Path(__file__).resolve().parents[1] / ".tmp"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix="d-model-") as directory:
        report = measure(Path(directory))
    (base / "d-model-final.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf-8"
    )
