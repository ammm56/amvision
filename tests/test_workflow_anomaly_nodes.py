"""Phase 4 异常检测三端口 Workflow 核心节点、IPC 透传、OpenCV 连线、灰区路由与双轨示例校验测试。"""

from __future__ import annotations

import base64
import json
from io import BytesIO
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image

from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
    validate_flow_application_bindings,
    validate_workflow_graph_template,
)
from backend.nodes.core_catalog import (
    get_core_workflow_node_definitions,
    get_core_workflow_payload_contracts,
)
from backend.nodes.core_nodes.logic.value.anomaly_results_batch_to_items import (
    CORE_NODE_SPEC as ANOMALY_BATCH_ITEMS_SPEC,
)
from backend.nodes.core_nodes.model.deployment.deployment_anomaly_batch import (
    CORE_NODE_SPEC as ANOMALY_BATCH_SPEC,
)
from backend.nodes.core_nodes.support.deployment_result_payloads import (
    build_deployment_result_payload,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.runtime_support import build_storage_image_payload
from backend.service.application.deployments.published_inference_gateway import (
    PublishedInferenceBatchRequest,
    PublishedInferenceBatchResult,
    PublishedInferenceGatewayDispatcher,
    PublishedInferenceGatewayEventChannel,
    PublishedInferenceRequest,
    PublishedInferenceResult,
    _build_published_inference_result,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly.artifact_metadata import (
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalyDatasetBundle,
    AnomalySampleItem,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
)
from backend.service.application.models.anomaly.trainer import (
    AnomalyTrainingConfig,
    run_anomaly_training,
)
from backend.service.application.runtime.anomaly.predictors import (
    PyTorchAnomalyPredictor,
)
from backend.service.application.runtime.anomaly.runtime import (
    AnomalyModelRuntimeSession,
    AnomalyPredictionRequest,
    AnomalyRuntimeSessionInfo,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowGraphExecutor,
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from backend.service.application.workflows.worker.process import (
    build_published_inference_gateway,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PRETRAINED_ROOT = REPO_ROOT / "data" / "files" / "models" / "pretrained" / "anomaly"


def _make_rgb(seed: int, *, with_defect: bool = False, size: int = 128) -> np.ndarray:
    """生成高对比合成工业图，确保 PatchCore 在异常样本上输出明显缺陷区域。"""

    rng = np.random.default_rng(seed)
    base = np.full((size, size, 3), 120, dtype=np.int16)
    noise = rng.integers(-5, 6, size=(size, size, 3), dtype=np.int16)
    arr = np.clip(base + noise, 0, 255).astype(np.uint8)
    if with_defect:
        arr[36:84, 36:84] = np.array([245, 20, 20], dtype=np.uint8)
    return arr


def _save_png(path: Path, arr: np.ndarray) -> Path:
    """写入测试 PNG 文件并返回路径。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB" if arr.ndim == 3 else "L").save(path, format="PNG")
    return path


def _png_base64(arr: np.ndarray) -> str:
    """将图像编码为 Base64 字符串。"""

    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class _InProcessAnomalyGateway:
    """使用真实 AnomalyModelRuntimeSession 执行单图与批量推理的测试网关。"""

    def __init__(self, *, session: AnomalyModelRuntimeSession, storage: LocalDatasetStorage) -> None:
        self._session = session
        self._storage = storage

    def infer(self, request: PublishedInferenceRequest) -> PublishedInferenceResult:
        """执行单图异常推理并断言不透传任何临时阈值覆盖。"""

        assert request.task_type == "anomaly"
        assert request.score_threshold is None
        assert request.mask_threshold is None
        image_payload = request.image_payload
        object_key = image_payload.get("object_key")
        exec_res = self._session.predict(
            AnomalyPredictionRequest(
                input_uri=str(object_key) if isinstance(object_key, str) and object_key else None,
                input_image_bytes=request.input_image_bytes,
                save_result_image=request.save_result_image,
                gray_zone_margin=float(request.gray_zone_margin or 0.0),
                extra_options=dict(request.extra_options),
            )
        )
        return _build_published_inference_result(
            task_type="anomaly",
            deployment_instance_id=request.deployment_instance_id,
            instance_id="inproc-anomaly-0",
            execution_result=exec_res,
        )

    def infer_batch(
        self,
        request: PublishedInferenceBatchRequest,
    ) -> PublishedInferenceBatchResult:
        """按输入顺序执行批量异常推理并返回 PublishedInferenceBatchResult。"""

        results = tuple(self.infer(item) for item in request.requests)
        first = request.requests[0]
        return PublishedInferenceBatchResult(
            task_type="anomaly",
            deployment_instance_id=first.deployment_instance_id,
            instance_id="inproc-anomaly-batch-0",
            batch_latency_ms=sum(float(item.latency_ms or 0.0) for item in results),
            results=results,
        )


def _create_repository_executor() -> WorkflowGraphExecutor:
    """创建包含 core 节点与 custom_nodes（含 opencv_nodes）的完整执行器。"""

    custom_nodes_root = REPO_ROOT / "custom_nodes"
    node_pack_loader = LocalNodePackLoader(custom_nodes_root)
    node_pack_loader.refresh()
    runtime_registry_loader = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=node_pack_loader),
        node_pack_loader=node_pack_loader,
    )
    runtime_registry_loader.refresh()
    return WorkflowGraphExecutor(registry=runtime_registry_loader.get_runtime_registry())


def _train_real_patchcore_session(
    tmp_path: Path,
    storage: LocalDatasetStorage,
) -> tuple[AnomalyModelRuntimeSession, np.ndarray, np.ndarray]:
    """在本地离线资产上快速训练真实 PatchCore 会话用于工作流端到端测试。"""

    data_root = tmp_path / "dataset"
    train_samples: list[AnomalySampleItem] = []
    val_samples: list[AnomalySampleItem] = []

    for i in range(4):
        p = _save_png(data_root / "train" / f"ok_{i}.png", _make_rgb(10 + i, with_defect=False))
        train_samples.append(
            AnomalySampleItem(
                sample_id=f"tr-ok-{i}",
                split="train",
                image_path=p,
                label="normal",
                category="metal_plate",
                defect="good",
            )
        )
    ok_arr = _make_rgb(101, with_defect=False)
    ng_arr = _make_rgb(202, with_defect=True)
    ok_path = _save_png(data_root / "val" / "val_ok.png", ok_arr)
    ng_path = _save_png(data_root / "val" / "val_ng.png", ng_arr)
    mask_arr = np.zeros((128, 128), dtype=np.uint8)
    mask_arr[36:84, 36:84] = 255
    mask_path = _save_png(data_root / "val" / "val_ng_mask.png", mask_arr)

    val_samples.append(
        AnomalySampleItem(
            sample_id="val-ok-0",
            split="val",
            image_path=ok_path,
            label="normal",
            category="metal_plate",
            defect="good",
        )
    )
    val_samples.append(
        AnomalySampleItem(
            sample_id="val-ng-0",
            split="val",
            image_path=ng_path,
            label="anomaly",
            category="metal_plate",
            defect="scratch",
            mask_path=mask_path,
        )
    )

    bundle = AnomalyDatasetBundle(
        train=tuple(train_samples),
        val=tuple(val_samples),
        test=tuple(val_samples),
    )
    train_res = run_anomaly_training(
        dataset_bundle=bundle,
        config=AnomalyTrainingConfig(
            model_type="patchcore",
            model_scale="default",
            input_width=128,
            input_height=128,
            device="cpu",
            max_epochs=1,
            batch_size=2,
            seed=42,
            coreset_sampling_ratio=0.5,
            num_neighbors=3,
        ),
        output_dir=tmp_path / "train_out",
        pretrained_root=PRETRAINED_ROOT,
    )
    metadata = read_anomaly_artifact_metadata(train_res.metadata_path)
    predictor = PyTorchAnomalyPredictor(
        checkpoint_path=train_res.checkpoint_path,
        device_name="cpu",
    )
    session = AnomalyModelRuntimeSession(
        predictor=predictor,
        metadata=metadata,
        postprocessor=AnomalyPostProcessor(metadata),
        session_info=AnomalyRuntimeSessionInfo(
            model_type="patchcore",
            model_scale="default",
            runtime_backend="pytorch",
            device_name="cpu",
            runtime_precision="fp32",
            decision_threshold=metadata.active_thresholds.image_threshold,
            pixel_threshold=metadata.active_thresholds.pixel_threshold,
            threshold_source=metadata.active_thresholds.updated_from,
        ),
        dataset_storage=storage,
    )
    return session, ok_arr, ng_arr


def test_core_catalog_contains_anomaly_three_port_nodes_and_readonly_threshold_schema() -> None:
    """验证核心节点目录与契约目录注册了三端口异常节点，且不含临时阈值覆盖参数。"""

    definitions = {
        definition.node_type_id: definition
        for definition in get_core_workflow_node_definitions()
    }
    payload_ids = {
        contract.payload_type_id for contract in get_core_workflow_payload_contracts()
    }

    assert {"anomaly-result.v1", "anomaly-results-batch.v1"} <= payload_ids
    assert {
        "core.model.anomaly",
        "core.model.anomaly-batch",
        "core.logic.anomaly-results-batch-to-items",
    } <= set(definitions)

    single = definitions["core.model.anomaly"]
    assert [(p.name, p.payload_type_id) for p in single.output_ports] == [
        ("anomaly", "anomaly-result.v1"),
        ("heatmap_image", "image-ref.v1"),
        ("mask_image", "image-ref.v1"),
    ]
    single_props = set(single.parameter_schema["properties"].keys())
    assert {"deployment_instance_id", "gray_zone_margin"} <= single_props
    assert not (
        {"score_threshold", "mask_threshold", "decision_threshold", "pixel_threshold"}
        & single_props
    )

    batch = definitions["core.model.anomaly-batch"]
    assert [(p.name, p.payload_type_id) for p in batch.output_ports] == [
        ("anomaly_batch", "anomaly-results-batch.v1"),
        ("heatmap_images", "image-refs.v1"),
        ("mask_images", "image-refs.v1"),
    ]
    batch_props = set(batch.parameter_schema["properties"].keys())
    assert {"deployment_instance_id", "gray_zone_margin"} <= batch_props
    assert not (
        {"score_threshold", "mask_threshold", "decision_threshold", "pixel_threshold"}
        & batch_props
    )


def test_workflow_anomaly_result_preserves_zero_thresholds_and_requires_decision() -> None:
    """单图和批量节点保留部署的零阈值，拒绝将缺失判定的结果当作正常样本。"""

    def build_result(**decision: object) -> dict[str, object]:
        """将网关返回的判定字段转换成共享节点输出。"""

        return build_deployment_result_payload(
            task_type="anomaly",
            inference_result=PublishedInferenceResult(
                task_type="anomaly",
                deployment_instance_id="deploy-anom-1",
                latency_ms=1.0,
                image_width=128,
                image_height=128,
                anomaly={
                    "anomaly_score": 0.0,
                    "decision_threshold": 0.0,
                    "pixel_threshold": 0.0,
                    **decision,
                },
            ),
            source_image=None,
        )

    result = build_result(verdict="anomaly")
    assert result["is_anomalous"] is True
    assert result["decision_threshold"] == result["pixel_threshold"] == 0.0
    with pytest.raises(InvalidRequestError, match="判定"):
        build_result()
    with pytest.raises(InvalidRequestError, match="判定"):
        build_result(verdict="normal", is_anomalous=True)


def test_preview_gateway_ipc_roundtrip_preserves_anomaly_and_gray_zone_margin() -> None:
    """验证 Preview 跨进程网关透传 gray_zone_margin、anomaly 载荷与每图独立 artifact_object_prefix。"""

    channel = PublishedInferenceGatewayEventChannel(Queue(), Queue(), 2)
    deployment = Mock()
    req0 = PublishedInferenceRequest(
        task_type="anomaly",
        deployment_instance_id="deploy-anom-1",
        image_payload={"transport_kind": "storage", "object_key": "imgs/a.png"},
        gray_zone_margin=0.12,
        extra_options={"artifact_object_prefix": "workflows/runtime/run-1/n1/item-0000"},
    )
    req1 = PublishedInferenceRequest(
        task_type="anomaly",
        deployment_instance_id="deploy-anom-1",
        image_payload={"transport_kind": "storage", "object_key": "imgs/b.png"},
        gray_zone_margin=0.12,
        extra_options={"artifact_object_prefix": "workflows/runtime/run-1/n1/item-0001"},
    )
    res0 = PublishedInferenceResult(
        task_type="anomaly",
        deployment_instance_id="deploy-anom-1",
        latency_ms=8.5,
        image_width=128,
        image_height=128,
        anomaly={
            "verdict": "anomaly",
            "is_anomalous": True,
            "anomaly_score": 0.56,
            "raw_score": 2.1,
            "decision_threshold": 0.5,
            "pixel_threshold": 0.5,
            "gray_zone": True,
            "defect_regions": [{"region_id": 1, "area_pixels": 400}],
            "heatmap_object_key": "workflows/runtime/run-1/n1/item-0000/heatmap.png",
            "mask_object_key": "workflows/runtime/run-1/n1/item-0000/mask.png",
        },
    )
    res1 = PublishedInferenceResult(
        task_type="anomaly",
        deployment_instance_id="deploy-anom-1",
        latency_ms=7.2,
        image_width=128,
        image_height=128,
        anomaly={
            "verdict": "normal",
            "is_anomalous": False,
            "anomaly_score": 0.12,
            "raw_score": 0.4,
            "decision_threshold": 0.5,
            "pixel_threshold": 0.5,
            "gray_zone": False,
            "defect_regions": [],
            "heatmap_object_key": "workflows/runtime/run-1/n1/item-0001/heatmap.png",
            "mask_object_key": "workflows/runtime/run-1/n1/item-0001/mask.png",
        },
    )
    deployment.infer.return_value = res0
    deployment.infer_batch.return_value = PublishedInferenceBatchResult(
        task_type="anomaly",
        deployment_instance_id="deploy-anom-1",
        instance_id="inst-0",
        batch_latency_ms=15.7,
        results=(res0, res1),
    )

    dispatcher = PublishedInferenceGatewayDispatcher(channel=channel, gateway=deployment)
    dispatcher.start()
    client = build_published_inference_gateway(channel)
    try:
        single_out = client.infer(req0)
        assert single_out.anomaly is not None
        assert single_out.anomaly["gray_zone"] is True
        assert single_out.anomaly["heatmap_object_key"].endswith("item-0000/heatmap.png")
        deployment.infer.assert_called_once_with(req0)

        batch_out = client.infer_batch(PublishedInferenceBatchRequest(requests=(req0, req1)))
        assert len(batch_out.results) == 2
        assert batch_out.results[0].anomaly["verdict"] == "anomaly"
        assert batch_out.results[1].anomaly["verdict"] == "normal"
        deployment.infer_batch.assert_called_once_with(
            PublishedInferenceBatchRequest(requests=(req0, req1))
        )
    finally:
        client.close()
        dispatcher.stop()


def test_anomaly_workflow_three_ports_chain_to_opencv_and_gray_zone_branch(
    tmp_path: Path,
) -> None:
    """验证真实 PatchCore 经 core.model.anomaly 三端口直连 OpenCV 连通域面积与灰区条件分支。"""

    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path / "storage"))
    session, ok_arr, ng_arr = _train_real_patchcore_session(tmp_path, storage)
    gateway = _InProcessAnomalyGateway(session=session, storage=storage)
    executor = _create_repository_executor()
    runtime_context = WorkflowServiceNodeRuntimeContext(
        session_factory=SimpleNamespace(),  # type: ignore[arg-type]
        dataset_storage=storage,
        published_inference_gateway=gateway,
    )

    def build_template(*, gray_zone_margin: float) -> WorkflowGraphTemplate:
        return WorkflowGraphTemplate.model_validate(
            {
                "format_id": "amvision.workflow-graph-template.v1",
                "template_id": "test-anomaly-three-port",
                "template_version": "1.0.0",
                "display_name": "Test Anomaly Three Port",
                "nodes": [
                    {
                        "node_id": "decode_img",
                        "node_type_id": "core.io.image-base64-decode",
                        "parameters": {},
                    },
                    {
                        "node_id": "anom",
                        "node_type_id": "core.model.anomaly",
                        "parameters": {
                            "deployment_instance_id": "deploy-patchcore-1",
                            "gray_zone_margin": gray_zone_margin,
                            "auto_start_process": False,
                        },
                    },
                    {
                        "node_id": "cc",
                        "node_type_id": "custom.opencv.connected-components",
                        "parameters": {"foreground_threshold": 127, "connectivity": 8, "min_area": 1},
                    },
                    {
                        "node_id": "area_sum",
                        "node_type_id": "core.vision.regions-area-sum",
                        "parameters": {},
                    },
                    {
                        "node_id": "to_val",
                        "node_type_id": "core.logic.payload-to-value",
                        "parameters": {},
                    },
                    {
                        "node_id": "get_gz",
                        "node_type_id": "core.logic.value-field-extract",
                        "parameters": {"path": "gray_zone"},
                    },
                    {
                        "node_id": "cmp_gz",
                        "node_type_id": "core.logic.compare",
                        "parameters": {"operator": "eq", "right_value": True},
                    },
                    {
                        "node_id": "lbl_vlm",
                        "node_type_id": "core.logic.string-value",
                        "parameters": {"value": "route_vlm_secondary_review"},
                    },
                    {
                        "node_id": "lbl_direct",
                        "node_type_id": "core.logic.string-value",
                        "parameters": {"value": "direct_decision"},
                    },
                    {
                        "node_id": "route",
                        "node_type_id": "core.logic.if-else",
                        "parameters": {},
                    },
                ],
                "edges": [
                    {"edge_id": "e1", "source_node_id": "decode_img", "source_port": "image", "target_node_id": "anom", "target_port": "image"},
                    {"edge_id": "e2", "source_node_id": "anom", "source_port": "mask_image", "target_node_id": "cc", "target_port": "image"},
                    {"edge_id": "e3", "source_node_id": "decode_img", "source_port": "image", "target_node_id": "cc", "target_port": "source_image"},
                    {"edge_id": "e4", "source_node_id": "cc", "source_port": "regions", "target_node_id": "area_sum", "target_port": "regions"},
                    {"edge_id": "e5", "source_node_id": "anom", "source_port": "anomaly", "target_node_id": "to_val", "target_port": "anomaly"},
                    {"edge_id": "e6", "source_node_id": "to_val", "source_port": "value", "target_node_id": "get_gz", "target_port": "value"},
                    {"edge_id": "e7", "source_node_id": "get_gz", "source_port": "value", "target_node_id": "cmp_gz", "target_port": "left"},
                    {"edge_id": "e8", "source_node_id": "cmp_gz", "source_port": "result", "target_node_id": "route", "target_port": "condition"},
                    {"edge_id": "e9", "source_node_id": "lbl_vlm", "source_port": "value", "target_node_id": "route", "target_port": "if_true"},
                    {"edge_id": "e10", "source_node_id": "lbl_direct", "source_port": "value", "target_node_id": "route", "target_port": "if_false"},
                ],
                "template_inputs": [
                    {
                        "input_id": "img",
                        "display_name": "Image",
                        "payload_type_id": "image-base64.v1",
                        "target_node_id": "decode_img",
                        "target_port": "payload",
                    }
                ],
                "template_outputs": [
                    {"output_id": "anomaly", "display_name": "Anomaly", "payload_type_id": "anomaly-result.v1", "source_node_id": "anom", "source_port": "anomaly"},
                    {"output_id": "heatmap_image", "display_name": "Heatmap", "payload_type_id": "image-ref.v1", "source_node_id": "anom", "source_port": "heatmap_image"},
                    {"output_id": "mask_image", "display_name": "Mask", "payload_type_id": "image-ref.v1", "source_node_id": "anom", "source_port": "mask_image"},
                    {"output_id": "mask_area", "display_name": "Mask Area", "payload_type_id": "value.v1", "source_node_id": "area_sum", "source_port": "value"},
                    {"output_id": "review_route", "display_name": "Review Route", "payload_type_id": "value.v1", "source_node_id": "route", "source_port": "value"},
                ],
            }
        )

    # 1. 缺陷图 + gray_zone_margin=0.0：判定异常、OpenCV 掩膜面积 > 0、热图可读、直接判定分支
    ng_res = executor.execute(
        template=build_template(gray_zone_margin=0.0),
        input_values={"img": {"image_base64": _png_base64(ng_arr), "media_type": "image/png"}},
        execution_metadata={
            "workflow_run_id": "run-ng-direct",
            "dataset_storage": storage,
        },
        runtime_context=runtime_context,
    )
    assert ng_res.outputs["anomaly"]["is_anomalous"] is True
    assert ng_res.outputs["anomaly"]["verdict"] == "anomaly"
    assert ng_res.outputs["anomaly"]["gray_zone"] is False
    assert ng_res.outputs["review_route"]["value"] == "direct_decision"
    assert ng_res.outputs["mask_area"]["value"] > 0

    heatmap_path = storage.resolve(str(ng_res.outputs["heatmap_image"]["object_key"]))
    mask_path = storage.resolve(str(ng_res.outputs["mask_image"]["object_key"]))
    assert heatmap_path.is_file()
    assert mask_path.is_file()
    with Image.open(heatmap_path) as hm_img:
        assert hm_img.size == (128, 128)

    # 2. 缺陷图 + 宽 gray_zone_margin=0.5：命中灰区路由至 VLM 二次复判分支
    gz_res = executor.execute(
        template=build_template(gray_zone_margin=0.5),
        input_values={"img": {"image_base64": _png_base64(ng_arr), "media_type": "image/png"}},
        execution_metadata={
            "workflow_run_id": "run-ng-grayzone",
            "dataset_storage": storage,
        },
        runtime_context=runtime_context,
    )
    assert gz_res.outputs["anomaly"]["gray_zone"] is True
    assert gz_res.outputs["review_route"]["value"] == "route_vlm_secondary_review"

    # 3. 正常图：判定正常
    ok_res = executor.execute(
        template=build_template(gray_zone_margin=0.0),
        input_values={"img": {"image_base64": _png_base64(ok_arr), "media_type": "image/png"}},
        execution_metadata={
            "workflow_run_id": "run-ok-direct",
            "dataset_storage": storage,
        },
        runtime_context=runtime_context,
    )
    assert ok_res.outputs["anomaly"]["is_anomalous"] is False
    assert ok_res.outputs["anomaly"]["verdict"] == "normal"


def test_anomaly_batch_node_returns_three_ordered_ports_and_unpacks_to_items(
    tmp_path: Path,
) -> None:
    """验证 core.model.anomaly-batch 返回有序三端口并可经 anomaly-results-batch-to-items 拆箱。"""

    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path / "storage"))
    session, ok_arr, ng_arr = _train_real_patchcore_session(tmp_path, storage)
    gateway = _InProcessAnomalyGateway(session=session, storage=storage)
    runtime_context = WorkflowServiceNodeRuntimeContext(
        session_factory=SimpleNamespace(),  # type: ignore[arg-type]
        dataset_storage=storage,
        published_inference_gateway=gateway,
    )

    ok_key = "inputs/ok.png"
    ng_key = "inputs/ng.png"
    _save_png(storage.resolve(ok_key), ok_arr)
    _save_png(storage.resolve(ng_key), ng_arr)

    images_payload = {
        "count": 2,
        "items": [
            build_storage_image_payload(object_key=ok_key, width=128, height=128, media_type="image/png"),
            build_storage_image_payload(object_key=ng_key, width=128, height=128, media_type="image/png"),
        ],
    }
    batch_outputs = ANOMALY_BATCH_SPEC.handler(
        WorkflowNodeExecutionRequest(
            node_id="anomaly_batch_1",
            node_definition=ANOMALY_BATCH_SPEC.node_definition,
            parameters={
                "deployment_instance_id": "deploy-patchcore-1",
                "gray_zone_margin": 0.05,
                "auto_start_process": False,
            },
            input_values={"images": images_payload},
            execution_metadata={
                "workflow_run_id": "run-batch-1",
                "dataset_storage": storage,
            },
            runtime_context=runtime_context,
        )
    )

    assert batch_outputs["anomaly_batch"]["format_id"] == "amvision.anomaly-results-batch.v1"
    assert batch_outputs["anomaly_batch"]["count"] == 2
    assert batch_outputs["heatmap_images"]["count"] == 2
    assert batch_outputs["mask_images"]["count"] == 2

    items_out = ANOMALY_BATCH_ITEMS_SPEC.handler(
        WorkflowNodeExecutionRequest(
            node_id="unpack_1",
            node_definition=ANOMALY_BATCH_ITEMS_SPEC.node_definition,
            parameters={},
            input_values={"anomaly_batch": batch_outputs["anomaly_batch"]},
            execution_metadata={"workflow_run_id": "run-batch-1"},
        )
    )
    unpacked = items_out["items"]["value"]
    assert len(unpacked) == 2
    assert unpacked[0]["result"]["verdict"] == "normal"
    assert unpacked[1]["result"]["verdict"] == "anomaly"
    for ref in batch_outputs["heatmap_images"]["items"] + batch_outputs["mask_images"]["items"]:
        assert storage.resolve(str(ref["object_key"])).is_file()


def test_anomaly_dual_track_example_documents_are_valid() -> None:
    """验证双轨异常检测示例模板与应用可以通过仓库级图校验与绑定校验。"""

    example_dir = REPO_ROOT / "docs" / "examples" / "workflows"
    template_path = example_dir / "anomaly_dual_track_inspection.template.json"
    application_path = example_dir / "anomaly_dual_track_inspection.application.json"

    template = WorkflowGraphTemplate.model_validate(
        json.loads(template_path.read_text(encoding="utf-8"))
    )
    application = FlowApplication.model_validate(
        json.loads(application_path.read_text(encoding="utf-8"))
    )

    custom_nodes_root = REPO_ROOT / "custom_nodes"
    node_pack_loader = LocalNodePackLoader(custom_nodes_root)
    node_pack_loader.refresh()
    registry = NodeCatalogRegistry(node_pack_loader=node_pack_loader)

    validate_workflow_graph_template(
        template=template,
        node_definitions=registry.get_workflow_node_definitions(),
    )
    validate_flow_application_bindings(template=template, application=application)
    assert any(node.node_type_id == "core.model.anomaly" for node in template.nodes)
    assert any(node.node_type_id == "core.model.detection" for node in template.nodes)
    assert any(node.node_type_id == "custom.opencv.connected-components" for node in template.nodes)
