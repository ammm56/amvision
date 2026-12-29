"""Phase 2 异常检测纯前向导出、四后端数值一致性、转换 Worker 与只读阈值推理契约测试。"""

from __future__ import annotations

from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
import torch
from PIL import Image

from backend.service.application.datasets.imports.service import (
    DatasetImportRequest,
    SqlAlchemyDatasetImportService,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalyDatasetBundle,
    AnomalySampleItem,
)
from backend.service.application.models.anomaly.exporter import (
    _tensorrt_onnx_bytes,
    export_anomaly_to_onnx,
    export_anomaly_to_openvino_ir,
    export_anomaly_to_tensorrt_engine,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
    preprocess_image_rgb,
)
from backend.service.application.models.anomaly.trainer import (
    AnomalyTrainingConfig,
    run_anomaly_training,
)
from backend.service.application.runtime.anomaly.predictors import (
    create_anomaly_predictor,
)
from backend.service.application.runtime.anomaly.runtime import (
    AnomalyPredictionRequest,
    DefaultAnomalyModelRuntime,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetSnapshot,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from backend.workers.conversion.anomaly_conversion_queue_worker import (
    AnomalyConversionQueueWorker,
)
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend
from backend.workers.training.anomaly_training_queue_worker import (
    AnomalyTrainingQueueWorker,
)
from tests.api_test_support import (
    build_test_headers,
    create_api_test_context,
    dispatch_queue_outbox,
)

PRETRAINED_ROOT = Path("data/files/models/pretrained/anomaly").resolve()


def _make_rgb_array(seed: int, *, with_defect: bool = False, size: int = 128) -> np.ndarray:
    """生成带轻微纹理噪声与高对比缺陷块的合成工业图。"""

    rng = np.random.default_rng(seed)
    base = np.full((size, size, 3), 118, dtype=np.int16)
    noise = rng.integers(-6, 7, size=(size, size, 3), dtype=np.int16)
    arr = np.clip(base + noise, 0, 255).astype(np.uint8)
    if with_defect:
        y0, y1 = size // 3, size // 3 + max(16, size // 5)
        x0, x1 = size // 3, size // 3 + max(16, size // 5)
        arr[y0:y1, x0:x1] = np.array([250, 20, 20], dtype=np.uint8)
    return arr


def _write_png(path: Path, arr: np.ndarray) -> Path:
    """将 RGB 或灰度数组保存为 PNG。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "RGB" if arr.ndim == 3 else "L"
    Image.fromarray(arr, mode=mode).save(path, format="PNG")
    return path


def _png_bytes(arr: np.ndarray) -> bytes:
    """编码数组为 PNG 字节流。"""

    buf = BytesIO()
    mode = "RGB" if arr.ndim == 3 else "L"
    Image.fromarray(arr, mode=mode).save(buf, format="PNG")
    return buf.getvalue()


def _build_bundle(root: Path, *, size: int = 128) -> tuple[AnomalyDatasetBundle, Path, Path]:
    """构造含正常训练集、验证集（正常+缺陷）及两张独立测试图的数据包。"""

    train_items: list[AnomalySampleItem] = []
    for idx in range(4):
        p = _write_png(root / f"train/ok_{idx}.png", _make_rgb_array(idx, size=size))
        train_items.append(
            AnomalySampleItem(sample_id=f"tr-{idx}", split="train", image_path=p, label="normal")
        )

    val_items: list[AnomalySampleItem] = []
    for idx in range(2):
        p = _write_png(root / f"val/ok_{idx}.png", _make_rgb_array(100 + idx, size=size))
        val_items.append(
            AnomalySampleItem(sample_id=f"vok-{idx}", split="val", image_path=p, label="normal")
        )
    for idx in range(2):
        p = _write_png(root / f"val/ng_{idx}.png", _make_rgb_array(200 + idx, with_defect=True, size=size))
        mask_arr = np.zeros((size, size), dtype=np.uint8)
        y0, y1 = size // 3, size // 3 + max(16, size // 5)
        x0, x1 = size // 3, size // 3 + max(16, size // 5)
        mask_arr[y0:y1, x0:x1] = 255
        mp = _write_png(root / f"val/ng_{idx}_mask.png", mask_arr)
        val_items.append(
            AnomalySampleItem(
                sample_id=f"vng-{idx}",
                split="val",
                image_path=p,
                label="anomaly",
                defect="scratch",
                mask_path=mp,
            )
        )

    probe_ok = _write_png(root / "probe/ok.png", _make_rgb_array(901, with_defect=False, size=size))
    probe_ng = _write_png(root / "probe/ng.png", _make_rgb_array(902, with_defect=True, size=size))
    return (
        AnomalyDatasetBundle(train=tuple(train_items), val=tuple(val_items), test=()),
        probe_ok,
        probe_ng,
    )


def _tensorrt_cuda_ready() -> bool:
    """检查当前环境是否具备 CUDA 与可用 TensorRT Python 运行时。"""

    if not torch.cuda.is_available() or find_spec("tensorrt") is None:
        return False
    try:
        from backend.service.application.runtime.support.tensorrt_runtime import (
            prepare_tensorrt_python_runtime,
        )

        prepare_tensorrt_python_runtime()
        import tensorrt  # noqa: F401

        return True
    except (ImportError, OSError, RuntimeError):
        return False


@pytest.mark.parametrize(
    ("model_type", "model_scale", "spatial_size", "extra_params"),
    [
        ("patchcore", "default", 128, {"coreset_sampling_ratio": 0.5, "num_neighbors": 3}),
        ("mh-patchcore", "default", 128, {"memory_bank_size": 128, "local_coreset_size": 64, "num_neighbors": 3}),
        ("efficient-ad", "small", 256, {"use_penalty_dataset": False}),
    ],
)
def test_anomaly_four_backend_export_and_numerical_parity(
    tmp_path: Path,
    model_type: str,
    model_scale: str,
    spatial_size: int,
    extra_params: dict[str, object],
) -> None:
    """验证 PatchCore 与 EfficientAD 导出 ONNX / OpenVINO / TensorRT 后与 PyTorch 数值一致性 ≤ 1e-3。"""

    bundle, probe_ok, probe_ng = _build_bundle(tmp_path / "data", size=spatial_size)
    input_spec = build_anomaly_model_input_spec(
        model_type=model_type,
        spatial_size=SpatialSize(width=spatial_size, height=spatial_size),
    )
    train_dir = tmp_path / "train_out"
    train_cfg = AnomalyTrainingConfig(
        model_type=model_type,
        model_scale=model_scale,
        input_width=spatial_size,
        input_height=spatial_size,
        device="cpu",
        max_epochs=1,
        batch_size=(1 if model_type == "efficient-ad" else 2),
        learning_rate=1e-4,
        seed=42,
        **extra_params,
    )
    train_res = run_anomaly_training(
        dataset_bundle=bundle,
        config=train_cfg,
        output_dir=train_dir,
        pretrained_root=PRETRAINED_ROOT,
    )
    ckpt_path = train_res.checkpoint_path
    meta_path = train_res.metadata_path
    metadata = read_anomaly_artifact_metadata(meta_path)
    postprocessor = AnomalyPostProcessor(metadata)

    # 1. 导出 ONNX（优化后产物）
    onnx_path = tmp_path / "export_onnx" / "model.optimized.onnx"
    onnx_res = export_anomaly_to_onnx(
        checkpoint_path=ckpt_path,
        metadata_path=meta_path,
        output_onnx_path=onnx_path,
        optimize=True,
    )
    assert Path(onnx_res["output_path"]).is_file()
    assert onnx_res["build_format"] == "onnx-optimized"

    # 2. 导出 OpenVINO IR (fp32)
    ov_xml = tmp_path / "export_ov" / "model.xml"
    ov_res = export_anomaly_to_openvino_ir(
        checkpoint_path=ckpt_path,
        metadata_path=meta_path,
        output_xml_path=ov_xml,
        precision="fp32",
    )
    assert ov_xml.is_file()
    assert ov_xml.with_suffix(".bin").is_file()
    assert ov_res["build_format"] == "openvino-ir"

    backend_specs: list[tuple[str, Path, str, str, float]] = [
        ("pytorch", ckpt_path, "cpu", "fp32", 0.0),
        ("onnxruntime", onnx_path, "cpu", "fp32", 1e-3),
        ("openvino", ov_xml, "cpu", "fp32", 1e-3),
    ]

    # 同一权重在 CUDA 离线评估与 CPU 部署之间也必须保持一致。
    if model_type in {"patchcore", "mh-patchcore"} and torch.cuda.is_available():
        backend_specs.append(("pytorch", ckpt_path, "cuda:0", "fp32", 1e-3))

    # 3. 当本机具备 CUDA + TensorRT 时，额外实测 TensorRT FP32 引擎一致性
    if _tensorrt_cuda_ready():
        trt_engine = tmp_path / "export_trt" / "model.engine"
        trt_res = export_anomaly_to_tensorrt_engine(
            checkpoint_path=ckpt_path,
            metadata_path=meta_path,
            output_engine_path=trt_engine,
            precision="fp32",
        )
        assert trt_engine.is_file()
        assert trt_res["build_format"] == "tensorrt-engine"
        backend_specs.append(("tensorrt", trt_engine, "cuda:0", "fp32", 1e-3))

    # 4. 使用共享 AnomalyPostProcessor 在正常图与缺陷图上校验四后端归一化输出一致性
    probe_images = {
        "normal": np.asarray(Image.open(probe_ok).convert("RGB"), dtype=np.uint8),
        "defect": np.asarray(Image.open(probe_ng).convert("RGB"), dtype=np.uint8),
    }

    baseline_outputs: dict[str, tuple[float, np.ndarray, bool]] = {}
    for backend_name, artifact_path, device_name, precision, atol in backend_specs:
        predictor = create_anomaly_predictor(
            runtime_backend=backend_name,
            artifact_path=artifact_path,
            device_name=device_name,
            runtime_precision=precision,
        )
        for label, rgb in probe_images.items():
            tensor = preprocess_image_rgb(rgb, input_spec, metadata.center_crop)
            raw_scores, raw_maps = predictor.predict_batch(tensor[None, ...])
            assert raw_scores.shape == (1,)
            assert raw_maps.ndim == 4 and raw_maps.shape[0] == 1 and raw_maps.shape[1] == 1
            post = postprocessor.postprocess(
                raw_score=float(raw_scores[0]),
                raw_map=raw_maps[0, 0],
                original_height=rgb.shape[0],
                original_width=rgb.shape[1],
            )
            if backend_name == "pytorch" and device_name == "cpu":
                baseline_outputs[label] = (post.anomaly_score, post.pixel_norm_orig, post.is_anomalous)
            else:
                ref_score, ref_map, ref_flag = baseline_outputs[label]
                assert abs(post.anomaly_score - ref_score) <= atol, (
                    f"{model_type} {backend_name} ({label}) score diff="
                    f"{abs(post.anomaly_score - ref_score):.6f} > {atol}"
                )
                max_pixel_diff = float(np.max(np.abs(post.pixel_norm_orig - ref_map)))
                assert max_pixel_diff <= atol, (
                    f"{model_type} {backend_name} ({label}) pixel diff={max_pixel_diff:.6f} > {atol}"
                )
                # 当样本得分不处于精确浮点边界（距离阈值 > atol）时，强断言跨后端判定 100% 一致
                if abs(ref_score - postprocessor.effective_image_threshold) > atol:
                    assert post.is_anomalous == ref_flag, (
                        f"{model_type} {backend_name} ({label}) verdict mismatch: "
                        f"{post.is_anomalous} vs {ref_flag}"
                    )

    # 5. 验证 DefaultAnomalyModelRuntime 通过 artifact_object_prefix 自动落盘 heatmap/mask/preview PNG
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path / "storage"))
    stored_meta_key = "models/meta/metadata.json"
    storage.write_bytes(stored_meta_key, meta_path.read_bytes())
    target = RuntimeTargetSnapshot(
        project_id="proj-parity",
        model_id="m-1",
        model_type=model_type,
        model_version_id="mv-1",
        model_build_id="mb-onnx",
        model_name=f"{model_type}-{model_scale}",
        model_scale=model_scale,
        task_type="anomaly",
        source_kind="training",
        runtime_profile_id=None,
        runtime_backend="onnxruntime",
        device_name="cpu",
        runtime_precision="fp32",
        input_size=(spatial_size, spatial_size),
        labels=("normal", "anomaly"),
        runtime_artifact_file_id="f-onnx",
        runtime_artifact_storage_uri="models/onnx/model.onnx",
        runtime_artifact_file_type="onnx",
        runtime_artifact_path=onnx_path,
        checkpoint_file_id="f-pt",
        checkpoint_storage_uri="models/pt/best.pt",
        checkpoint_path=ckpt_path,
        labels_storage_uri=None,
        model_config={"anomaly_metadata_storage_uri": stored_meta_key},
    )
    session = DefaultAnomalyModelRuntime().load_session(
        dataset_storage=storage,
        runtime_target=target,
    )
    exec_res = session.predict(
        AnomalyPredictionRequest(
            input_image_bytes=probe_ng.read_bytes(),
            save_result_image=True,
            gray_zone_margin=0.05,
            extra_options={"artifact_object_prefix": "projects/proj-parity/anomaly-inference/req-1"},
        )
    )
    assert exec_res.heatmap_object_key == "projects/proj-parity/anomaly-inference/req-1/heatmap.png"
    assert exec_res.mask_object_key == "projects/proj-parity/anomaly-inference/req-1/mask.png"
    assert exec_res.preview_object_key == "projects/proj-parity/anomaly-inference/req-1/preview.png"
    assert storage.resolve(exec_res.heatmap_object_key).is_file()
    assert storage.resolve(exec_res.mask_object_key).is_file()
    assert storage.resolve(exec_res.preview_object_key).is_file()
    assert exec_res.runtime_session_info is not None
    assert exec_res.runtime_session_info.runtime_backend == "onnxruntime"


def test_anomaly_conversion_api_worker_and_strict_readonly_threshold_inference(
    tmp_path: Path,
) -> None:
    """验证异常转换 API/Worker 注册 ModelBuild、部署阈值覆写与推理接口严格拒绝 422 临时阈值。"""

    ctx = create_api_test_context(
        tmp_path,
        database_name="phase2_conv.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    factory, storage = ctx.session_factory, ctx.dataset_storage
    headers = build_test_headers(
        scopes="models:read,models:write,datasets:read,datasets:write,tasks:read,tasks:write"
    )
    project_id = "project-1"

    try:
        # 1. 导入 MVTec ZIP 并通过训练 API + Worker 生成模型版本
        zip_path = tmp_path / "mvtec_small.zip"
        with ZipFile(zip_path, "w") as zf:
            for i in range(4):
                zf.writestr(f"train/good/ok_{i}.png", _png_bytes(_make_rgb_array(i, size=128)))
            for i in range(2):
                zf.writestr(f"test/good/ok_{i}.png", _png_bytes(_make_rgb_array(50 + i, size=128)))
            for i in range(2):
                zf.writestr(f"test/scratch/ng_{i}.png", _png_bytes(_make_rgb_array(90 + i, with_defect=True, size=128)))
                mask = np.zeros((128, 128), dtype=np.uint8)
                mask[40:72, 40:72] = 255
                zf.writestr(f"ground_truth/scratch/ng_{i}_mask.png", _png_bytes(mask))

        import_res = SqlAlchemyDatasetImportService(
            session_factory=factory,
            dataset_storage=storage,
        ).import_dataset(
            DatasetImportRequest(
                project_id=project_id,
                dataset_id="ds-phase2-conv",
                package_file_name=zip_path.name,
                task_type="anomaly",
                format_type=None,
            ),
            package_file=BytesIO(zip_path.read_bytes()),
        )
        dataset_version_id = import_res.dataset_version.dataset_version_id
        claiming_queue = TaskAttemptClaimingQueueBackend(
            queue_backend=ctx.queue_backend,
            session_factory=factory,
        )

        with ctx.client as client:
            # 直接使用数据集版本时，预检和提交都应接受同一来源，无需额外导出。
            preview = client.post(
                "/api/v1/models/anomaly/training-tasks/preview",
                headers=headers,
                json={
                    "project_id": project_id, "dataset_version_id": dataset_version_id,
                    "model_type": "patchcore", "model_scale": "default", "output_model_name": "phase2-patchcore",
                    "execution": {
                        "max_epochs": 1, "input_size": {"width": 128, "height": 128},
                        "batch": {"mode": "fixed", "size": 2},
                    },
                    "parameters": {"model": {"coreset_sampling_ratio": 0.5, "num_neighbors": 3}},
                },
            )
            assert preview.status_code == 200, preview.text
            assert preview.json()["dataset_version_id"] == dataset_version_id
            train_resp = client.post(
                "/api/v1/models/anomaly/training-tasks",
                headers=headers,
                json={
                    "project_id": project_id,
                    "dataset_version_id": dataset_version_id,
                    "model_type": "patchcore",
                    "model_scale": "default",
                    "output_model_name": "phase2-patchcore",
                    "execution": {
                        "max_epochs": 1,
                        "input_size": {"width": 128, "height": 128},
                        "batch": {"mode": "fixed", "size": 2},
                    },
                    "parameters": {
                        "runtime": {"device": "cpu", "seed": 42},
                        "model": {"coreset_sampling_ratio": 0.5, "num_neighbors": 3},
                    },
                },
            )
            assert train_resp.status_code == 202, train_resp.text
            train_task_id = train_resp.json()["task_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            train_worker = AnomalyTrainingQueueWorker(
                session_factory=factory,
                dataset_storage=storage,
                queue_backend=claiming_queue,
            )
            assert train_worker.run_once() is True

            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                train_task = uow.tasks.get_task(train_task_id)
                assert train_task is not None and train_task.state == "succeeded"
                model_version_id = str(train_task.result["model_version_id"])
                summary = train_task.result["calibration_summary"]
                assert (summary["normal_count"], summary["anomaly_count"]) == (2, 2)
                assert summary["recall_candidate_threshold"] is None  # 本例回退到 test 标定。
            finally:
                uow.close()

            # 未通过验收的精度即使绕过向导直接请求，也不能入队。
            for fmt, reason in (("tensorrt-engine", "精度验收"), ("openvino-ir", "不支持精度")):
                denied = client.post(
                    "/api/v1/models/anomaly/conversion-tasks", headers=headers,
                    json={"project_id": project_id, "source_model_version_id": model_version_id,
                          "target_format": fmt, "precision": "int8"},
                )
                assert denied.status_code in (400, 422) and reason in denied.text

            # 工作流动态参数即使指定低精度，也必须经过同一个服务校验。
            from types import SimpleNamespace

            from backend.nodes.core_nodes.support.service.anomaly import convert
            from backend.service.application.errors import InvalidRequestError

            with pytest.raises(InvalidRequestError, match="精度验收"):
                convert(
                    ctx,
                    SimpleNamespace(
                        node_id="conversion",
                        runtime_context=None,
                        execution_metadata={"project_id": project_id, "created_by": "operator"},
                        parameters={
                            "project_id": project_id,
                            "model_type": "patchcore",
                            "source_model_version_id": model_version_id,
                            "extra_options": {"precision": "int8"},
                        },
                    ),
                    ("tensorrt-engine",),
                )

            # 2. 提交 ONNX 与 OpenVINO 转换任务，通过 AnomalyConversionQueueWorker 执行
            onnx_build_id: str | None = None
            for fmt, precision in (("onnx-optimized", "fp32"), ("openvino-ir", "fp32"), ("openvino-ir", "fp16")):
                conv_resp = client.post(
                    "/api/v1/models/anomaly/conversion-tasks",
                    headers=headers,
                    json={
                        "project_id": project_id,
                        "source_model_version_id": model_version_id,
                        "target_format": fmt,
                        "precision": precision,
                    },
                )
                assert conv_resp.status_code == 202, conv_resp.text
                conv_task_id = conv_resp.json()["task_id"]
                dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
                conv_worker = AnomalyConversionQueueWorker(
                    session_factory=factory,
                    dataset_storage=storage,
                    queue_backend=claiming_queue,
                )
                assert conv_worker.run_once() is True
                detail = client.get(
                    f"/api/v1/models/anomaly/conversion-tasks/{conv_task_id}",
                    headers=headers,
                )
                assert detail.status_code == 200
                body = detail.json()
                assert body["state"] == "succeeded", body
                assert body["result"]["build_format"] == fmt
                assert body["result"]["model_build_id"]
                if fmt == "onnx-optimized":
                    onnx_build_id = str(body["result"]["model_build_id"])

            # 3. 使用 ONNX ModelBuild 创建 DeploymentInstance（显式部署阈值覆写）
            assert onnx_build_id is not None

            dep_resp = client.post(
                "/api/v1/models/anomaly/deployment-instances",
                headers=headers,
                json={
                    "project_id": project_id,
                    "model_type": "patchcore",
                    "model_build_id": onnx_build_id,
                    "device_name": "cpu",
                    "display_name": "patchcore-onnx-deploy",
                    "anomaly_thresholds_override": {
                        "image_threshold": 0.68,
                        "pixel_threshold": 0.55,
                    },
                },
            )
            assert dep_resp.status_code == 201, dep_resp.text
            dep_body = dep_resp.json()
            dep_id = dep_body["deployment_instance_id"]
            assert dep_body["decision_threshold"] == pytest.approx(0.68)
            assert dep_body["pixel_threshold"] == pytest.approx(0.55)
            assert dep_body["threshold_override_active"] is True

            # 4. 严格验证同步与异步推理请求禁止临时阈值覆盖（422）
            for bad_payload in (
                {"input_uri": "dummy.png", "image_threshold": 0.2},
                {"input_uri": "dummy.png", "threshold": 0.2},
                {"input_uri": "dummy.png", "pixel_threshold": 0.2},
                {"input_uri": "dummy.png", "extra_options": {"decision_threshold": 0.2}},
            ):
                resp = client.post(
                    f"/api/v1/models/anomaly/deployment-instances/{dep_id}/infer",
                    headers=headers,
                    json=bad_payload,
                )
                assert resp.status_code == 422, (
                    f"Expected 422 for {bad_payload}, got {resp.status_code}: {resp.text}"
                )

            # 5. 验证推理产物下载端点正常服务 PNG 并拦截跨项目/路径穿越
            valid_key = f"projects/{project_id}/anomaly-inference/req-demo/heatmap.png"
            png_data = _png_bytes(np.zeros((16, 16), dtype=np.uint8))
            storage.write_bytes(valid_key, png_data)
            art_ok = client.get(
                "/api/v1/models/anomaly/inference-artifacts",
                headers=headers,
                params={"project_id": project_id, "object_key": valid_key},
            )
            assert art_ok.status_code == 200
            assert art_ok.headers["content-type"] == "image/png"
            assert art_ok.content == png_data

            art_bad = client.get(
                "/api/v1/models/anomaly/inference-artifacts",
                headers=headers,
                params={
                    "project_id": project_id,
                    "object_key": "projects/other/anomaly-inference/a/heatmap.png",
                },
            )
            assert art_bad.status_code == 400

            # 模拟排队期间权重读取校验失败，不改写源文件，也不能发布新构建。
            from unittest.mock import patch

            pending = client.post(
                "/api/v1/models/anomaly/conversion-tasks",
                headers=headers,
                json={"project_id": project_id, "source_model_version_id": model_version_id,
                      "target_format": "onnx", "precision": "fp32"},
            )
            assert pending.status_code == 202, pending.text
            task_id = pending.json()["task_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            with patch("backend.service.application.models.anomaly.trainer.compute_file_sha256", return_value="0" * 64):
                assert conv_worker.run_once() is True
            rejected = client.get(f"/api/v1/models/anomaly/conversion-tasks/{task_id}", headers=headers)
            assert rejected.json()["state"] == "failed" and "SHA-256" in rejected.text
    finally:
        factory.engine.dispose()


@pytest.mark.parametrize(
    ("model_type", "model_scale", "spatial_size", "extra_params"),
    [
        ("inp-former", "small", 224, {"inp_num": 4}),
        ("fre", "default", 128, {"pooling_kernel_size": 2}),
        ("foundad", "dinov2-small", 224, {"pred_emb_dim": 192}),
        ("foundad", "dinov3-base", 224, {"pred_emb_dim": 384}),
        ("glass", "default", 288, {"use_dtd_dataset": False}),
    ],
)
def test_batch2_four_backend_export_and_numerical_parity(
    tmp_path: Path,
    model_type: str,
    model_scale: str,
    spatial_size: int,
    extra_params: dict[str, object],
) -> None:
    """验证第二批 4 个可导出模型（含 FoundAD DINOv3-Base RoPE）四后端数值一致性 ≤ 1e-3。"""

    bundle, probe_ok, probe_ng = _build_bundle(tmp_path / "data", size=spatial_size)
    input_spec = build_anomaly_model_input_spec(
        model_type=model_type,
        spatial_size=SpatialSize(width=spatial_size, height=spatial_size),
    )
    train_device = "cuda:0" if torch.cuda.is_available() and model_type != "fre" else "cpu"
    train_res = run_anomaly_training(
        dataset_bundle=bundle,
        config=AnomalyTrainingConfig(
            model_type=model_type,  # type: ignore[arg-type]
            model_scale=model_scale,
            input_width=spatial_size,
            input_height=spatial_size,
            device=train_device,
            max_epochs=1,
            batch_size=2,
            learning_rate=1e-4,
            seed=42,
            **extra_params,  # type: ignore[arg-type]
        ),
        output_dir=tmp_path / "train_out",
        pretrained_root=PRETRAINED_ROOT,
    )
    ckpt_path = train_res.checkpoint_path
    meta_path = train_res.metadata_path
    metadata = read_anomaly_artifact_metadata(meta_path)
    postprocessor = AnomalyPostProcessor(metadata)

    # 1. ONNX（优化后）
    onnx_path = tmp_path / "export_onnx" / "model.optimized.onnx"
    onnx_res = export_anomaly_to_onnx(
        checkpoint_path=ckpt_path,
        metadata_path=meta_path,
        output_onnx_path=onnx_path,
        optimize=True,
    )
    assert Path(onnx_res["output_path"]).is_file()
    assert onnx_res["build_format"] == "onnx-optimized"

    # 2. OpenVINO IR (fp32)
    ov_xml = tmp_path / "export_ov" / "model.xml"
    ov_res = export_anomaly_to_openvino_ir(
        checkpoint_path=ckpt_path,
        metadata_path=meta_path,
        output_xml_path=ov_xml,
        precision="fp32",
    )
    assert ov_xml.is_file()
    assert ov_xml.with_suffix(".bin").is_file()
    assert ov_res["build_format"] == "openvino-ir"

    backend_specs: list[tuple[str, Path, str, str, float]] = [
        ("pytorch", ckpt_path, "cpu", "fp32", 0.0),
        ("onnxruntime", onnx_path, "cpu", "fp32", 1e-3),
        ("openvino", ov_xml, "cpu", "fp32", 1e-3),
    ]

    # 3. CUDA + TensorRT 可用时，实测 TensorRT FP32（重点覆盖 FoundAD DINOv3-Base RoPE）
    if _tensorrt_cuda_ready():
        trt_engine = tmp_path / "export_trt" / "model.engine"
        trt_res = export_anomaly_to_tensorrt_engine(
            checkpoint_path=ckpt_path,
            metadata_path=meta_path,
            output_engine_path=trt_engine,
            precision="fp32",
        )
        assert trt_engine.is_file()
        assert trt_res["build_format"] == "tensorrt-engine"
        backend_specs.append(("tensorrt", trt_engine, "cuda:0", "fp32", 1e-3))

    probe_images = {
        "normal": np.asarray(Image.open(probe_ok).convert("RGB"), dtype=np.uint8),
        "defect": np.asarray(Image.open(probe_ng).convert("RGB"), dtype=np.uint8),
    }

    baseline_outputs: dict[str, tuple[float, np.ndarray, bool]] = {}
    for backend_name, artifact_path, device_name, precision, atol in backend_specs:
        predictor = create_anomaly_predictor(
            runtime_backend=backend_name,
            artifact_path=artifact_path,
            device_name=device_name,
            runtime_precision=precision,
        )
        for label, rgb in probe_images.items():
            tensor = preprocess_image_rgb(rgb, input_spec, metadata.center_crop)
            raw_scores, raw_maps = predictor.predict_batch(tensor[None, ...])
            assert raw_scores.shape == (1,)
            assert raw_maps.ndim == 4 and raw_maps.shape[0] == 1 and raw_maps.shape[1] == 1
            post = postprocessor.postprocess(
                raw_score=float(raw_scores[0]),
                raw_map=raw_maps[0, 0],
                original_height=rgb.shape[0],
                original_width=rgb.shape[1],
            )
            if backend_name == "pytorch":
                baseline_outputs[label] = (post.anomaly_score, post.pixel_norm_orig, post.is_anomalous)
            else:
                ref_score, ref_map, ref_flag = baseline_outputs[label]
                assert abs(post.anomaly_score - ref_score) <= atol, (
                    f"{model_type}({model_scale}) {backend_name} ({label}) score diff="
                    f"{abs(post.anomaly_score - ref_score):.6f} > {atol}"
                )
                max_pixel_diff = float(np.max(np.abs(post.pixel_norm_orig - ref_map)))
                assert max_pixel_diff <= atol, (
                    f"{model_type}({model_scale}) {backend_name} ({label}) pixel diff="
                    f"{max_pixel_diff:.6f} > {atol}"
                )
                if abs(ref_score - postprocessor.effective_image_threshold) > atol:
                    assert post.is_anomalous == ref_flag, (
                        f"{model_type}({model_scale}) {backend_name} ({label}) verdict mismatch: "
                        f"{post.is_anomalous} vs {ref_flag}"
                    )


def test_anomalyvfm_conversion_rejected_in_exporter_and_service(tmp_path: Path) -> None:
    """验证 AnomalyVFM 在导出器、转换服务预览与提交接口均被明确拒绝。"""

    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.models.anomaly.conversion_task_service import (
        AnomalyConversionTaskRequest,
        SqlAlchemyAnomalyConversionTaskService,
    )

    bundle, _, _ = _build_bundle(tmp_path / "vfm_data", size=128)
    train_res = run_anomaly_training(
        dataset_bundle=bundle,
        config=AnomalyTrainingConfig(
            model_type="anomalyvfm",
            model_scale="default",
            input_width=128,
            input_height=128,
            max_epochs=1,
            batch_size=1,
            calibration_mode="sigmoid_default",
            device="cuda:0" if torch.cuda.is_available() else "cpu",
        ),
        output_dir=tmp_path / "vfm_out",
        pretrained_root=PRETRAINED_ROOT,
    )

    # 1. 导出器直接拒绝
    with pytest.raises(InvalidRequestError, match="anomalyvfm"):
        export_anomaly_to_onnx(
            checkpoint_path=train_res.checkpoint_path,
            metadata_path=train_res.metadata_path,
            output_onnx_path=tmp_path / "vfm.onnx",
        )
    with pytest.raises(InvalidRequestError, match="anomalyvfm"):
        export_anomaly_to_openvino_ir(
            checkpoint_path=train_res.checkpoint_path,
            metadata_path=train_res.metadata_path,
            output_xml_path=tmp_path / "vfm.xml",
        )
    with pytest.raises(InvalidRequestError, match="anomalyvfm"):
        export_anomaly_to_tensorrt_engine(
            checkpoint_path=train_res.checkpoint_path,
            metadata_path=train_res.metadata_path,
            output_engine_path=tmp_path / "vfm.engine",
        )

    # 2. 转换任务服务 preview 与 submit 均拒绝
    ctx = create_api_test_context(
        tmp_path / "api_ctx",
        database_name="vfm_conv_reject.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    factory, storage = ctx.session_factory, ctx.dataset_storage
    headers = build_test_headers(
        scopes="models:read,models:write,datasets:read,datasets:write,tasks:read,tasks:write"
    )
    project_id = "project-1"
    try:
        zip_path = tmp_path / "vfm_mvtec.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("train/good/ok_0.png", _png_bytes(_make_rgb_array(1, size=128)))
            zf.writestr("test/good/ok_0.png", _png_bytes(_make_rgb_array(2, size=128)))

        imp = SqlAlchemyDatasetImportService(
            session_factory=factory,
            dataset_storage=storage,
        ).import_dataset(
            DatasetImportRequest(
                project_id=project_id,
                dataset_id="ds-vfm-conv-reject",
                package_file_name=zip_path.name,
                task_type="anomaly",
                format_type=None,
            ),
            package_file=BytesIO(zip_path.read_bytes()),
        )
        claiming_queue = TaskAttemptClaimingQueueBackend(
            queue_backend=ctx.queue_backend,
            session_factory=factory,
        )
        with ctx.client as client:
            train_resp = client.post(
                "/api/v1/models/anomaly/training-tasks",
                headers=headers,
                json={
                    "project_id": project_id,
                    "dataset_version_id": imp.dataset_version.dataset_version_id,
                    "model_type": "anomalyvfm",
                    "model_scale": "default",
                    "output_model_name": "vfm-no-export",
                    "execution": {
                        "max_epochs": 1,
                        "input_size": {"width": 128, "height": 128},
                        "batch": {"mode": "fixed", "size": 1},
                    },
                    "parameters": {
                        "runtime": {"device": "cpu", "seed": 42},
                        "model": {"calibration_mode": "sigmoid_default"},
                    },
                },
            )
            assert train_resp.status_code == 202, train_resp.text
            train_task_id = train_resp.json()["task_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            assert (
                AnomalyTrainingQueueWorker(
                    session_factory=factory,
                    dataset_storage=storage,
                    queue_backend=claiming_queue,
                ).run_once()
                is True
            )
            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                model_version_id = str(uow.tasks.get_task(train_task_id).result["model_version_id"])
            finally:
                uow.close()

            conv_service = SqlAlchemyAnomalyConversionTaskService(
                session_factory=factory,
                dataset_storage=storage,
            )
            req = AnomalyConversionTaskRequest(
                project_id=project_id,
                source_model_version_id=model_version_id,
                target_format="onnx",
                precision="fp32",
            )
            with pytest.raises(InvalidRequestError, match="anomalyvfm"):
                conv_service.preview_conversion_task(req)
            with pytest.raises(InvalidRequestError, match="anomalyvfm"):
                conv_service.submit_conversion_task(req, created_by="test-user")

            conv_resp = client.post(
                "/api/v1/models/anomaly/conversion-tasks",
                headers=headers,
                json={
                    "project_id": project_id,
                    "source_model_version_id": model_version_id,
                    "target_format": "onnx",
                    "precision": "fp32",
                },
            )
            assert conv_resp.status_code == 400
    finally:
        factory.engine.dispose()


@pytest.mark.parametrize("k", [3840, 3841, 4900, 7900])
def test_tensorrt_topk_keeps_all_scores_and_ties(tmp_path, k):
    """动态批量下每张图独立取值，跨段同分、负数和末段不足上限时保持原均值。"""
    import onnx
    import onnxruntime as ort
    from onnx import TensorProto, helper

    from backend.service.application.runtime.support.onnx_session import create_session

    n = 8192
    graph = helper.make_graph(
        [
            helper.make_node("Constant", [], ["k"], value=helper.make_tensor("k", TensorProto.INT64, [1], [k])),
            helper.make_node("TopK", ["heat", "k"], ["values", "indices"], axis=1, sorted=0),
            helper.make_node("ReduceMean", ["values"], ["score"], axes=[1], keepdims=0),
        ],
        "score",
        [helper.make_tensor_value_info("heat", TensorProto.FLOAT, ["batch", n])],
        [helper.make_tensor_value_info("score", TensorProto.FLOAT, ["batch"])],
    )
    path = tmp_path / "score.onnx"
    onnx.save(helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=9), path)
    lowered = onnx.load_from_string(_tensorrt_onnx_bytes(path))
    onnx.checker.check_model(lowered)
    assert sum(n.op_type == "TopK" for n in lowered.graph.node) == (k + 3839) // 3840
    dest = tmp_path / "lowered.onnx"
    onnx.save(lowered, dest)
    runtime = create_session(ort, str(dest), providers=["CPUExecutionProvider"])
    batch = np.random.default_rng(42).integers(-16, 16, size=(3, n)).astype(np.float32)
    batch[0] = -7
    batch[1, :4000] = 30
    result = runtime.run(None, {"heat": batch})[0]
    np.testing.assert_allclose(result, np.sort(batch)[:, -k:].mean(1), atol=1e-6)


@pytest.mark.parametrize("operation", ["multiply", "divide"])
def test_openvino_uniform_reduction_scale(operation):
    """等值缩放可改用标量，逐通道缩放或扩维必须保持原样。"""
    ov = pytest.importorskip("openvino")
    from openvino import opset13 as ops

    from backend.service.application.models.anomaly.exporter import (
        _fold_uniform_reduction_scales,
    )

    data = ops.parameter([4, 1024, 6], np.float32)
    sums = ops.reduce_sum(data, ops.constant([2]), False)
    uniform = np.full((1, 1024), 5.0, dtype=np.float32)
    scale = getattr(ops, operation)
    output = scale(sums, ops.constant(uniform))
    other = scale(sums, ops.constant(np.arange(1, 1025, dtype=np.float32)))
    expanded = scale(sums, ops.constant(uniform[None]))
    model = ov.Model([output, other, expanded], [data])
    _fold_uniform_reduction_scales(model)
    assert list(output.input_value(1).shape) == []
    assert list(other.input_value(1).shape) == [1024]
    assert list(expanded.input_value(1).shape) == [1, 1, 1024]
    compiled = ov.Core().compile_model(model, "CPU")
    x = np.ones((4, 1024, 6), dtype=np.float32)
    np.testing.assert_allclose(compiled([x])[0], getattr(np, operation)(x.sum(axis=2), uniform))


def test_fp16_comparison_rejects_degenerate_and_shifted_results():
    """整图一致时仍需验证两类样本、分数排序和掩膜重叠。"""
    from tests.integration.anomaly_checkpoint_deployment import check_fp16_parity

    rows = [
        {"label": y, "pred": y, "changed": 0, "raw": y, "fp32_raw": y,
         "tp": y, "fp": 0, "fn": 0, "fp32_tp": y, "fp32_fp": 0, "fp32_fn": 0}
        for y in (0, 1)
    ]
    check_fp16_parity(rows)
    for change in ({"pred": 0}, {"changed": 1}, {"tp": 0}, {"fp": 20}, {"raw": -1}):
        with pytest.raises(AssertionError):
            check_fp16_parity([rows[0], rows[1] | change])


def test_anomaly_precision_catalog_and_admission():
    """转换和部署直接请求执行与工作台精度表相同的限制。"""
    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.models.anomaly.precision import (
        require_anomaly_precision,
    )
    from backend.service.domain.models.anomaly_model_spec import (
        build_anomaly_precision_catalog,
    )

    catalog = build_anomaly_precision_catalog()
    assert catalog["anomalyvfm"]["default"] == {"pytorch": ["fp32"]}
    assert catalog["inp-former"]["base"]["tensorrt"] == ["fp32", "fp16"]
    assert catalog["inp-former"]["large"]["openvino"] == ["fp32", "fp16"]
    assert catalog["inp-former"]["large"]["tensorrt"] == ["fp32", "fp16"]
    assert catalog["foundad"]["dinov3-base"]["tensorrt"] == ["fp32", "fp16"]
    assert catalog["foundad"]["dinov3-base"]["openvino"] == ["fp32", "fp16"]
    assert catalog["fre"]["default"]["openvino"] == ["fp32", "fp16"]
    for name, scales in catalog.items():
        for scale, backends in scales.items():
            for backend in ("pytorch", "onnxruntime", "openvino", "tensorrt"):
                assert "int8" not in backends.get(backend, [])
                for precision in ("fp32", "fp16", "int8"):
                    if precision in backends.get(backend, []):
                        require_anomaly_precision(name, scale, backend, precision)
                    else:
                        with pytest.raises(InvalidRequestError, match="精度验收"):
                            require_anomaly_precision(name, scale, backend, precision)


def test_anomaly_existing_build_checked_before_device_probe():
    """已有部署快照不得绕过精度策略，拒绝时也不能启动设备。"""
    from types import SimpleNamespace

    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.runtime.device_capabilities import (
        validate_runtime_target_available,
    )

    target = SimpleNamespace(task_type="anomaly", model_type="fre", model_scale="default",
                             runtime_backend="openvino", runtime_precision="fp16", device_name="cpu")
    validate_runtime_target_available(target)
    target.runtime_precision = "int8"
    with pytest.raises(InvalidRequestError, match="精度验收"):
        validate_runtime_target_available(target)


@pytest.mark.parametrize("protect_softmax", [False, True])
def test_anomaly_tensorrt_preserves_float_reductions(protect_softmax):
    """基础 ILayer 不暴露 op，不能依赖派生类才能保护大范围求和。"""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from backend.service.application.models.anomaly.exporter import (
        _protect_anomaly_reductions,
    )

    trt = SimpleNamespace(
        LayerType=SimpleNamespace(REDUCE="reduce", MATRIX_MULTIPLY="mm", UNARY="unary", ELEMENTWISE="mul",
                                  SOFTMAX="softmax"),
        float32="float32",
        BuilderFlag=SimpleNamespace(OBEY_PRECISION_CONSTRAINTS="obey"),
    )
    layers = []
    for kind, dtype, source in (
        ("reduce", "float32", "input"), ("reduce", "int32", "shape"), ("conv", "float32", "input"),
        ("mm", "float32", "input"), ("mm", "float32", "3"), ("mul", "float32", "4"),
        ("unary", "float32", "0"),
        ("softmax", "float32", "input"), ("mul", "float32", "7"),
    ):
        layers.append(SimpleNamespace(type=kind, set_output_type=Mock(), num_inputs=1,
            get_input=Mock(return_value=SimpleNamespace(name=source)),
            get_output=Mock(return_value=SimpleNamespace(name=str(len(layers)), dtype=dtype))))
    config = Mock()
    _protect_anomaly_reductions(SimpleNamespace(num_layers=len(layers), get_layer=layers.__getitem__), config, trt,
                                protect_softmax=protect_softmax)
    config.set_flag.assert_called_with("obey")
    assert hasattr(layers[7], "precision") == protect_softmax
    assert not hasattr(layers[8], "precision")
    for layer in (layers[0], *layers[4:7]):
        assert layer.precision == "float32"
        layer.set_output_type.assert_called_once_with(0, "float32")
    for layer in layers[1:4]:
        assert not hasattr(layer, "precision")
        layer.set_output_type.assert_not_called()


def test_int8_calibrator_does_not_reuse_interrupted_conversion():
    """旧构建即使留下校准数据也不能复用，未消费完样本时禁止登记。"""
    from types import SimpleNamespace

    from backend.service.application.models.anomaly.exporter import (
        _make_int8_calibrator_class,
    )

    cls = _make_int8_calibrator_class(SimpleNamespace(IInt8EntropyCalibrator2=object))
    calibrator = cls(batches=[np.zeros((1, 3, 8, 8), dtype=np.float32)])
    calibrator.write_calibration_cache(b"old")
    assert calibrator.read_calibration_cache() is None
    assert not calibrator.complete


def test_anomaly_precision_restores_settings_on_error() -> None:
    """CUDA 前向异常也必须恢复其他推理任务原有的计算精度。"""
    from backend.service.application.models.anomalib_core.models.image.patchcore_precision import (
        patchcore_precision,
    )
    from backend.service.application.models.anomaly.precision import (
        anomaly_inference_precision,
    )

    conv = torch.backends.cudnn.conv
    matmul = torch.backends.cuda.matmul
    original = conv.fp32_precision, matmul.fp32_precision
    with anomaly_inference_precision("cpu"):
        assert (conv.fp32_precision, matmul.fp32_precision) == original
    with pytest.raises(RuntimeError, match="模拟前向异常"), anomaly_inference_precision("cuda"):
        with patchcore_precision():
            assert (conv.fp32_precision, matmul.fp32_precision) == ("ieee", "ieee")
        assert (conv.fp32_precision, matmul.fp32_precision) == ("ieee", "ieee")
        raise RuntimeError("模拟前向异常")
    assert (conv.fp32_precision, matmul.fp32_precision) == original


@pytest.mark.skipif(not torch.cuda.is_available(), reason="需要 CUDA 验证真实前向精度")
def test_cuda_anomaly_validation_and_runtime_use_ieee(monkeypatch, tmp_path: Path):
    """在验证和部署的模型调用点检查精度，避免只测上下文而遗漏调用路径。"""
    from types import SimpleNamespace

    from backend.service.application.models.anomaly import trainer

    conv = torch.backends.cudnn.conv
    matmul = torch.backends.cuda.matmul
    original = conv.fp32_precision, matmul.fp32_precision
    model = torch.nn.Identity()

    def check_precision(module, inputs, output):
        """读取真正进入算子时的计算策略。"""
        assert (conv.fp32_precision, matmul.fp32_precision) == ("ieee", "ieee")
        return SimpleNamespace(pred_score=output.mean((1, 2, 3)), anomaly_map=output[:, :1])

    model.register_forward_hook(check_precision)
    monkeypatch.setattr(trainer, "load_anomaly_torch_checkpoint", lambda *a, **kw: (model, {}))
    monkeypatch.setattr(trainer, "DataLoader", lambda *a, **kw: [{"image": torch.ones(1, 3, 8, 8)}])
    dataset = SimpleNamespace(samples=[SimpleNamespace(is_anomaly=False, mask_path=None)])
    try:
        conv.fp32_precision = "tf32"
        trainer._predict_dataset_raw(model, dataset, device=torch.device("cuda:0"))
        assert conv.fp32_precision == "tf32"
        predictor = create_anomaly_predictor(
            runtime_backend="pytorch", artifact_path=tmp_path / "test.pt", device_name="cuda:0",
        )
        predictor.predict_batch(np.ones((1, 3, 8, 8), dtype=np.float32))
        assert conv.fp32_precision == "tf32"
    finally:
        conv.fp32_precision, matmul.fp32_precision = original


@pytest.mark.skipif(not torch.cuda.is_available(), reason="需要 CUDA 验证跨设备核心集采样")
def test_patchcore_chunked_projection_matches_resident_bank() -> None:
    """对相同特征和随机种子，分块投影与整库驻留应选中相同原始行。"""
    from backend.service.application.models.anomalib_core.models.components import (
        KCenterGreedy,
    )
    from backend.service.application.models.anomalib_core.models.image.patchcore_precision import (
        patchcore_precision,
    )

    embedding = torch.randn(8301, 32, generator=torch.Generator().manual_seed(7))
    state = np.random.get_state()
    try:
        with torch.random.fork_rng(), patchcore_precision():
            def sample(source: torch.Tensor) -> torch.Tensor:
                """固定投影与首中心的随机种子。"""
                torch.manual_seed(42)
                np.random.seed(42)
                sampler = KCenterGreedy(source, sampling_ratio=0.002, projection_device=torch.device("cuda:0"))
                selected = sampler.sample_coreset()
                assert selected.device == source.device
                return selected.cpu()

            assert torch.equal(sample(embedding), sample(embedding.to("cuda:0")))
    finally:
        np.random.set_state(state)
