"""Batch A P0 回归测试：覆盖运行时零拷贝解码、单边阈值覆写、center_crop、PatchCore 探测、动态批导出、下载路由、保存记录与批量推理。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
import torch
from fastapi.testclient import TestClient
from PIL import Image

from backend.service.api.app import create_app
from backend.service.application.conversions.task_kinds import (
    ANOMALY_CONVERSION_TASK_KIND,
)
from backend.service.application.images.image_matrix import (
    IMAGE_DTYPE_UINT8,
    IMAGE_LAYOUT_HWC,
    IMAGE_MEDIA_TYPE_RAW,
    IMAGE_PIXEL_FORMAT_BGR24,
)
from backend.service.application.models.anomalib_core.data import InferenceBatch
from backend.service.application.models.anomalib_core.models.image.glass.torch_model import (
    GlassModel,
)
from backend.service.application.models.anomalib_core.models.image.mh_patchcore.torch_model import (
    MHPatchcoreModel,
)
from backend.service.application.models.anomalib_core.models.image.patchcore.torch_model import (
    PatchcoreModel,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyActiveThresholds,
    AnomalyArtifactMetadata,
    AnomalyRawCalibration,
    CenterCropConfig,
    SpatialSizeSchema,
    write_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.batch_probe import (
    _profile_no_grad_cuda_batch,
)
from backend.service.application.models.anomaly.conversion_task_service import (
    SqlAlchemyAnomalyConversionTaskService,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalyDatasetBundle,
    AnomalySampleItem,
    AnomalyTorchDataset,
)
from backend.service.application.models.anomaly.exporter import (
    export_anomaly_to_onnx,
)
from backend.service.application.models.anomaly.trainer import _predict_dataset_raw
from backend.service.application.models.anomaly.training_task_service import (
    SqlAlchemyAnomalyTrainingService,
)
from backend.service.application.models.inference.batch_inference_task_service import (
    CreateBatchInferenceTaskCommand,
    SqlAlchemyBatchInferenceTaskService,
    UploadedBatchImageInput,
)
from backend.service.application.models.training.task_catalog import (
    ANOMALY_TRAINING_TASK_KIND,
)
from backend.service.application.runtime.anomaly.runtime import (
    AnomalyModelRuntimeSession,
    AnomalyPredictionExecutionResult,
    AnomalyPredictionRequest,
    AnomalyRuntimeSessionInfo,
    DefaultAnomalyModelRuntime,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetSnapshot,
)
from backend.service.application.tasks.task_service import (
    AppendTaskEventRequest,
    CreateTaskRequest,
    SqlAlchemyTaskService,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
)
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import (
    LocalFileQueueBackend,
)
from backend.service.settings import (
    BackendServiceProjectCatalogItemConfig,
    BackendServiceProjectsConfig,
    BackendServiceSettings,
)


def _write_rgb_png(path: Path, rgb: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb.astype(np.uint8), mode="RGB").save(path, format="PNG")
    return path


def _write_mask_png(path: Path, mask: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray((mask > 0).astype(np.uint8) * 255, mode="L").save(path, format="PNG")
    return path


def _build_isolated_settings(tmp_path: Path) -> BackendServiceSettings:
    base = BackendServiceSettings()
    return base.model_copy(
        update={
            "projects": BackendServiceProjectsConfig(
                items=[
                    BackendServiceProjectCatalogItemConfig(
                        project_id="proj-batch-a",
                        display_name="Batch A 测试项目",
                    )
                ]
            ),
            "database": base.database.model_copy(
                update={"url": f"sqlite:///{(tmp_path / 'batch_a.db').as_posix()}"}
            ),
            "dataset_storage": base.dataset_storage.model_copy(
                update={"root_dir": str(tmp_path / "files")}
            ),
            "queue": base.queue.model_copy(
                update={"root_dir": str(tmp_path / "queue")}
            ),
            "local_memory": base.local_memory.model_copy(
                update={"root_dir": str(tmp_path / "local_memory")}
            ),
            "local_buffer_broker": base.local_buffer_broker.model_copy(update={"enabled": False}),
            "deployment_runtime_reconciler": base.deployment_runtime_reconciler.model_copy(
                update={"enabled": False}
            ),
            "training_telemetry": base.training_telemetry.model_copy(update={"enabled": False}),
            "inference_daemon": base.inference_daemon.model_copy(update={"runtime_owner": "embedded"}),
        }
    )


def test_anomaly_predictor_rejects_invalid_scores_and_maps() -> None:
    """四后端共享的输出校验拒绝非有限值、批次数量错误和多通道热图。"""

    from backend.service.application.errors import ServiceConfigurationError
    from backend.service.application.runtime.anomaly.predictors import (
        _normalize_raw_outputs,
    )

    scores = np.array([0.25, 0.75])
    maps = np.zeros((2, 3, 4), dtype=np.float32)
    normalized_scores, normalized_maps = _normalize_raw_outputs(scores, maps, 2)
    assert normalized_scores.dtype == normalized_maps.dtype == np.float32
    assert normalized_maps.shape == (2, 1, 3, 4)
    for invalid_scores, invalid_maps in (
        (scores[:1], maps),
        (scores, maps[:1]),
        (scores, np.zeros((2, 2, 3, 4))),
        (np.array([0.0, np.inf]), maps),
        (scores, np.full_like(maps, np.nan)),
        (np.array([0.0, np.finfo(np.float32).max]), maps),
        (scores, np.full_like(maps, np.finfo(np.float32).min)),
    ):
        with pytest.raises(ServiceConfigurationError, match="异常检测模型输出"):
            _normalize_raw_outputs(invalid_scores, invalid_maps, 2)


def test_anomaly_runtime_decodes_zero_copy_frame_and_preserves_locked_threshold_on_partial_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 IMAGE_TRANSPORT_FRAME 原始帧解码与单边阈值覆写不穿透可变 metadata.json。"""

    # 1. Zero-copy BGR raw frame decode
    bgr = np.zeros((16, 20, 3), dtype=np.uint8)
    bgr[:, :, 0] = 10  # B
    bgr[:, :, 1] = 20  # G
    bgr[:, :, 2] = 200  # R
    raw_bytes = bgr.tobytes()

    dummy_session = AnomalyModelRuntimeSession.__new__(AnomalyModelRuntimeSession)
    dummy_session.dataset_storage = None
    decoded_rgb = dummy_session._decode_input_rgb(
        AnomalyPredictionRequest(
            input_image_bytes=raw_bytes,
            input_image_payload={
                "media_type": IMAGE_MEDIA_TYPE_RAW,
                "shape": [16, 20, 3],
                "dtype": IMAGE_DTYPE_UINT8,
                "layout": IMAGE_LAYOUT_HWC,
                "pixel_format": IMAGE_PIXEL_FORMAT_BGR24,
                "width": 20,
                "height": 16,
            },
        )
    )
    assert decoded_rgb.shape == (16, 20, 3)
    assert decoded_rgb.dtype == np.uint8
    assert tuple(int(v) for v in decoded_rgb[0, 0]) == (200, 20, 10)

    # 2. Partial threshold override preserves frozen pixel_threshold instead of reading metadata.json
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path / "files")))
    meta_uri = "projects/p1/models/v1/metadata.json"
    meta_path = storage.resolve(meta_uri)
    meta = AnomalyArtifactMetadata(
        model_type="patchcore",
        model_scale="default",
        input_spec=build_anomaly_model_input_spec(
            model_type="patchcore",
            spatial_size=SpatialSize(width=256, height=256),
        ).to_payload(),
        raw_calibration=AnomalyRawCalibration(
            image_min=0.0,
            image_max=10.0,
            pixel_min=0.0,
            pixel_max=10.0,
            raw_image_threshold=5.0,
            raw_pixel_threshold=5.0,
            threshold_source="f1_adaptive",
        ),
        active_thresholds=AnomalyActiveThresholds(image_threshold=0.50, pixel_threshold=0.50),
    )
    write_anomaly_artifact_metadata(meta_path, meta)

    class _DummyPredictor:
        backend_name = "pytorch"
        device_name = "cpu"
        runtime_precision = "fp32"

        def predict_batch(self, batch_nchw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
            """验证输入张量，并给出刚好命中整图阈值的分数和两档像素响应。"""

            assert batch_nchw.shape == (1, 3, 256, 256)
            assert batch_nchw.dtype == np.float32
            raw_map = np.full((1, 1, 16, 20), 6.0, dtype=np.float32)
            raw_map[0, 0, 3:11, 5:15] = 8.0
            return np.array([7.5], dtype=np.float32), raw_map

    monkeypatch.setattr(
        "backend.service.application.runtime.anomaly.runtime.create_anomaly_predictor",
        lambda **kwargs: _DummyPredictor(),
    )

    target = RuntimeTargetSnapshot(
        project_id="p1",
        model_id="m1",
        model_type="patchcore",
        model_version_id="v1",
        model_build_id="b1",
        model_name="patchcore-test",
        model_scale="default",
        task_type="anomaly",
        source_kind="trained",
        runtime_profile_id="pytorch-cpu",
        runtime_backend="pytorch",
        device_name="cpu",
        runtime_precision="fp32",
        input_size=(256, 256),
        labels=(),
        runtime_artifact_file_id="file-pt-1",
        runtime_artifact_storage_uri="projects/p1/models/v1/best.pt",
        runtime_artifact_path=storage.resolve("projects/p1/models/v1/best.pt"),
        runtime_artifact_file_type="pytorch-checkpoint",
        model_config={
            "anomaly_metadata_storage_uri": meta_uri,
            "anomaly_thresholds": {"image_threshold": 0.42, "pixel_threshold": 0.68},
            "anomaly_thresholds_override": {"image_threshold": 0.75},
        },
    )
    session = DefaultAnomalyModelRuntime().load_session(
        dataset_storage=storage,
        runtime_target=target,
    )
    assert session.session_info.decision_threshold == pytest.approx(0.75)
    assert session.session_info.pixel_threshold == pytest.approx(0.68)
    assert session.session_info.threshold_override_active is True

    _write_rgb_png(storage.resolve("input.png"), decoded_rgb)
    result = session.predict(
        AnomalyPredictionRequest(
            input_uri="input.png",
            gray_zone_margin=0.05,
            save_result_image=True,
            extra_options={"artifact_object_prefix": "outputs"},
        )
    )
    assert result.verdict == "anomaly" and result.gray_zone
    assert result.anomaly_score == result.decision_threshold == 0.75
    assert result.defect_regions[0]["bbox_xyxy"] == [5.0, 3.0, 15.0, 11.0]
    assert result.defect_regions[0]["area_pixels"] == 80
    with Image.open(storage.resolve("outputs/mask.png")) as mask:
        expected = np.zeros((16, 20), dtype=np.uint8)
        expected[3:11, 5:15] = 255
        np.testing.assert_array_equal(np.asarray(mask), expected)
    with Image.open(storage.resolve("outputs/heatmap.png")) as heatmap:
        assert heatmap.mode == "L" and heatmap.getextrema() == (153, 204)
    with Image.open(storage.resolve("outputs/preview.png")) as preview:
        assert preview.size == (20, 16)


def test_center_crop_resize_preserved_and_calibration_mask_aligned(tmp_path: Path) -> None:
    """验证 center_crop 的 resize_size 还原与校准阶段裁剪掩膜空间对齐。"""

    # 1. Verify _build_training_config receives resize_size (320x320) & crop_size (256x256)
    center_crop_payload = {
        "resize_size": {"width": 320, "height": 320},
        "crop_size": {"width": 256, "height": 256},
    }
    config = SqlAlchemyAnomalyTrainingService._build_training_config(
        model_type="patchcore",
        model_scale="default",
        max_epochs=1,
        batch_size=4,
        input_size=(
            center_crop_payload["resize_size"]["width"],
            center_crop_payload["resize_size"]["height"],
        ),
        extra_options={
            "center_crop_width": center_crop_payload["crop_size"]["width"],
            "center_crop_height": center_crop_payload["crop_size"]["height"],
        },
    )
    assert config.input_width == 320
    assert config.input_height == 320
    assert config.center_crop_width == 256
    assert config.center_crop_height == 256

    # 2. Verify _predict_dataset_raw uses center-cropped mask (corner defect outside crop becomes 0)
    img_path = _write_rgb_png(tmp_path / "ng.png", np.full((320, 320, 3), 120, dtype=np.uint8))
    mask = np.zeros((320, 320), dtype=np.uint8)
    mask[0:20, 0:20] = 1  # Strictly outside 256x256 center crop (32..288)
    mask_path = _write_mask_png(tmp_path / "ng_mask.png", mask)

    sample = AnomalySampleItem(
        sample_id="s1",
        split="val",
        image_path=img_path,
        label="anomaly",
        category="metal",
        defect="scratch",
        mask_path=mask_path,
    )
    input_spec = build_anomaly_model_input_spec(
        model_type="patchcore",
        spatial_size=SpatialSize(width=256, height=256),
        center_crop=True,
    )
    crop_cfg = CenterCropConfig(
        resize_size=SpatialSizeSchema(width=320, height=320),
        crop_size=SpatialSizeSchema(width=256, height=256),
    )
    dataset = AnomalyTorchDataset((sample,), input_spec=input_spec, center_crop=crop_cfg)

    class _FakeModel(torch.nn.Module):
        def forward(self, x: torch.Tensor) -> InferenceBatch:
            b, _, h, w = x.shape
            return InferenceBatch(
                pred_score=torch.ones((b,), dtype=torch.float32),
                anomaly_map=torch.zeros((b, 1, h, w), dtype=torch.float32),
            )

    _, _, _, masks = _predict_dataset_raw(
        _FakeModel(),
        dataset,
        device=torch.device("cpu"),
        batch_size=1,
    )
    assert len(masks) == 1
    assert masks[0] is not None
    assert masks[0].shape == (256, 256)
    # Corner defect (0:20, 0:20) was cropped out, so calibrated mask must be all zeros!
    assert int(masks[0].sum()) == 0


def test_patchcore_batch_probe_clears_embedding_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 PatchCore AutoBatch 探测结束后必定清空 embedding_store。"""

    class _FakePatchCore(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.embedding_store: list[torch.Tensor] = []

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            if self.training:
                self.embedding_store.append(x)
            return x

    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda _dev: None)
    monkeypatch.setattr(torch.cuda, "synchronize", lambda _dev: None)
    monkeypatch.setattr(torch.cuda, "max_memory_allocated", lambda _dev: 1024)

    model = _FakePatchCore()
    peak = _profile_no_grad_cuda_batch(
        model=model,
        device=torch.device("cpu"),
        input_size_hw=(32, 32),
        batch_size=2,
        eval_mode=False,
    )
    assert peak == 1024
    assert model.embedding_store == []


def test_dynamic_batch_onnx_export_and_b2_inference_for_mh_patchcore_patchcore_and_glass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 mh-patchcore、大分辨率 patchcore（>1024 patches）与 glass 的 dynamic_batch=True ONNX B=1/B=2 推理。"""

    import onnxruntime as ort

    def _verify_export(
        name: str,
        model: torch.nn.Module,
        model_type: str,
        size: int,
    ) -> None:
        ckpt_path = tmp_path / f"{name}.pt"
        ckpt_path.write_bytes(b"stub")
        meta_path = tmp_path / f"{name}.metadata.json"
        onnx_path = tmp_path / f"{name}.onnx"
        monkeypatch.setattr(
            "backend.service.application.models.anomaly.exporter.load_anomaly_torch_checkpoint",
            lambda _path, device="cpu": (model, {"model_type": model_type}),
        )
        write_anomaly_artifact_metadata(
            meta_path,
            AnomalyArtifactMetadata(
                model_type=model_type,  # type: ignore[arg-type]
                model_scale="default",
                input_spec=build_anomaly_model_input_spec(
                    model_type=model_type,
                    spatial_size=SpatialSize(width=size, height=size),
                ).to_payload(),
                raw_calibration=AnomalyRawCalibration(
                    image_min=0.0,
                    image_max=1.0,
                    pixel_min=0.0,
                    pixel_max=1.0,
                    raw_image_threshold=0.5,
                    raw_pixel_threshold=0.5,
                    threshold_source="f1_adaptive",
                ),
            ),
        )
        export_anomaly_to_onnx(
            checkpoint_path=ckpt_path,
            metadata_path=meta_path,
            output_onnx_path=onnx_path,
            opset_version=17,
            dynamic_batch=True,
            optimize=False,
        )
        sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
        for batch in (1, 2):
            inp = np.random.randn(batch, 3, size, size).astype(np.float32)
            pred_score, anomaly_map = sess.run(None, {"input": inp})
            assert pred_score.shape[0] == batch
            assert anomaly_map.shape[0] == batch
            assert anomaly_map.shape[-2:] == (size, size)

    # 1. MH-PatchCore (256x256, dynamic_batch=True)
    mh = MHPatchcoreModel(
        backbone="resnet18",
        layers=("layer2", "layer3"),
        pre_trained=False,
        memory_bank_size=32,
        local_coreset_size=16,
        num_neighbors=3,
    ).eval()
    with torch.no_grad():
        mh.train()
        emb = mh(torch.randn(2, 3, 256, 256))
        mh.pca.update(emb)
        mh.pca.finalize()
        proj = mh.pca(emb)
        mh.covariance.update(proj)
        mh.covariance.finalize()
        white = mh.covariance(proj)
        mh.memory_bank.update(white)
        mh.memory_bank.finalize()
        mh.eval()
    _verify_export("mh_patchcore", mh, "mh-patchcore", 256)

    # 2. PatchCore at 384x384 (layer2 feature grid = 48x48 = 2304 > 1024 chunk threshold!)
    pc = PatchcoreModel(
        backbone="resnet18",
        layers=("layer2", "layer3"),
        pre_trained=False,
        num_neighbors=3,
    ).eval()
    with torch.no_grad():
        pc.train()
        _ = pc(torch.randn(1, 3, 384, 384))
        pc.subsample_embedding(sampling_ratio=0.05)
        pc.eval()
    _verify_export("patchcore_384", pc, "patchcore", 384)

    # 3. GLASS (256x256, dynamic_batch=True)
    glass = GlassModel(
        input_shape=(256, 256),
        backbone="resnet18",
        layers=["layer2", "layer3"],
        pre_trained=False,
        pretrain_embed_dim=64,
        target_embed_dim=64,
        discriminator_layers=2,
        discriminator_hidden=32,
    ).eval()
    _verify_export("glass", glass, "glass", 256)


def test_int8_calibration_loader_reads_real_normal_training_samples(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 TensorRT INT8 校准集加载器从来源数据集读取真实正常样本而非回退全零张量。"""

    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path / "files")))
    session_factory = SessionFactory(
        DatabaseSettings(url=f"sqlite:///{(tmp_path / 'calib.db').as_posix()}")
    )
    meta_path = tmp_path / "metadata.json"
    write_anomaly_artifact_metadata(
        meta_path,
        AnomalyArtifactMetadata(
            model_type="patchcore",
            model_scale="default",
            input_spec=build_anomaly_model_input_spec(
                model_type="patchcore",
                spatial_size=SpatialSize(width=64, height=64),
            ).to_payload(),
            raw_calibration=AnomalyRawCalibration(
                image_min=0.0,
                image_max=1.0,
                pixel_min=0.0,
                pixel_max=1.0,
                raw_image_threshold=0.5,
                raw_pixel_threshold=0.5,
                threshold_source="f1_adaptive",
            ),
        ),
    )
    img1 = _write_rgb_png(tmp_path / "ok1.png", np.full((64, 64, 3), 180, dtype=np.uint8))
    img2 = _write_rgb_png(tmp_path / "ng1.png", np.full((64, 64, 3), 40, dtype=np.uint8))

    fake_bundle = AnomalyDatasetBundle(
        train=(
            AnomalySampleItem(sample_id="ok1", split="train", image_path=img1, label="normal"),
            AnomalySampleItem(sample_id="ng1", split="train", image_path=img2, label="anomaly"),
        ),
        val=(),
        test=(),
    )

    class _FakeUoW:
        def __init__(self, *_a: object, **_kw: object) -> None:
            self.models = SimpleNamespace(
                get_model_version=lambda _vid: SimpleNamespace(
                    dataset_version_id="dsv-1",
                    metadata={},
                )
            )
            self.datasets = SimpleNamespace(
                get_dataset_version=lambda _dsv: SimpleNamespace(
                    project_id="proj-1",
                    dataset_version_id="dsv-1",
                )
            )

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        "backend.service.application.models.anomaly.conversion_task_service.SqlAlchemyUnitOfWork",
        _FakeUoW,
    )
    monkeypatch.setattr(
        "backend.service.application.models.anomaly.dataset_loader.load_anomaly_samples_from_dataset_version",
        lambda _ver, _storage: fake_bundle,
    )

    conv_service = SqlAlchemyAnomalyConversionTaskService(
        session_factory=session_factory,
        dataset_storage=storage,
    )
    batches = conv_service._load_int8_calibration_batches(
        project_id="proj-1",
        source_model_version_id="mv-1",
        metadata_path=meta_path,
        max_samples=8,
    )
    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.models.anomaly.exporter import (
        export_anomaly_to_tensorrt_engine,
    )

    # 输入 shape 与 opt profile 不一致时不能让 TensorRT 读取错误大小的显存。
    for invalid in (
        np.zeros((1, 3, 32, 32), np.float32),
        np.zeros((1, 3, 64, 64), np.float16),
        np.full((1, 3, 64, 64), np.nan, np.float32),
    ):
        with pytest.raises(InvalidRequestError, match="有限的 FP32"):
            export_anomaly_to_tensorrt_engine(
                checkpoint_path=tmp_path / "model.pt",
                metadata_path=meta_path,
                output_engine_path=tmp_path / "model.engine",
                precision="int8", calibration_batches=[invalid],
            )
    from backend.service.application.models.anomaly.conversion_task_service import (
        int8_training_images,
    )

    with pytest.raises(InvalidRequestError, match="重复"):
        int8_training_images(AnomalyDatasetBundle(train=fake_bundle.train, val=fake_bundle.train[:1], test=()))

    # 低精度转换实际登记前应检查整图响应，不修改原始判断阈值。
    from unittest.mock import Mock

    from backend.service.application.models.anomaly.conversion_task_service import (
        check_low_precision_engine,
    )
    from backend.service.application.runtime.anomaly import predictors

    predictor = Mock()
    monkeypatch.setattr(predictors, "TensorRtAnomalyPredictor", lambda **kwargs: predictor)
    predictor.predict_batch.return_value = (np.array([0.8]), None)
    with pytest.raises(InvalidRequestError, match="全部判为异常"):
        check_low_precision_engine(tmp_path / "check.engine", meta_path, batches)
    predictor.predict_batch.return_value = (np.array([0.2]), None)
    report = check_low_precision_engine(tmp_path / "check.engine", meta_path, batches)
    assert report == {"warmup": True, "calibration_batches": 1, "normal_predicted_anomalous": 0}
    assert check_low_precision_engine(tmp_path / "check.engine", meta_path, None) == {"warmup": True}

    # 训练图不可用时不能改用测试样本，也不能生成全零校准输入。
    fake_bundle = AnomalyDatasetBundle(train=fake_bundle.train[1:], val=(), test=fake_bundle.train[:1])
    with pytest.raises(InvalidRequestError, match="正常训练样本"):
        conv_service._load_int8_calibration_batches(
            project_id="proj-1", source_model_version_id="mv-1", metadata_path=meta_path
        )
    with pytest.raises(InvalidRequestError, match="原训练数据集"):
        conv_service._load_int8_calibration_batches(
            project_id="another-project", source_model_version_id="mv-1", metadata_path=meta_path
        )
    with pytest.raises(InvalidRequestError, match="正常训练样本"):
        export_anomaly_to_tensorrt_engine(
            checkpoint_path=tmp_path / "model.pt",
            metadata_path=meta_path,
            output_engine_path=tmp_path / "model.engine",
            precision="int8",
            calibration_batches=[],
        )
    session_factory.engine.dispose()

    assert batches is not None
    assert len(batches) == 1  # Only the normal train sample is included
    assert batches[0].shape == (1, 3, 64, 64)
    assert batches[0].dtype == np.float32
    assert float(np.abs(batches[0]).sum()) > 0.0


@pytest.mark.parametrize("label", [None, "invalid", ""])
def test_invalid_anomaly_training_labels_are_rejected(tmp_path: Path, label: str | None) -> None:
    """平台数据和导出清单中的缺失及非法标签均不可当作正常训练图片。"""
    import json

    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.models.anomaly.dataset_loader import (
        load_anomaly_samples_from_dataset_version,
        load_anomaly_samples_from_export_manifest,
    )

    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path)))
    sample = SimpleNamespace(sample_id="s1", split="train", metadata={"sample_media": {"label": label}})
    dataset = SimpleNamespace(task_type="anomaly", categories=(), samples=[sample])
    with pytest.raises(InvalidRequestError, match="label"):
        load_anomaly_samples_from_dataset_version(dataset, storage)

    _write_rgb_png(tmp_path / "sample.png", np.ones((8, 8, 3), dtype=np.uint8))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"samples": [{"image": "sample.png", "label": label}]}))
    with pytest.raises(InvalidRequestError, match="label"):
        load_anomaly_samples_from_export_manifest(manifest)


def test_anomaly_downloads_direct_records_and_batch_inference_api(tmp_path: Path) -> None:
    """验证训练/转换下载路由（含历史 output_object_key 兼容）、单图保存记录与异常批量推理端到端流程。"""

    settings = _build_isolated_settings(tmp_path)
    app = create_app(settings)
    headers = {"Authorization": "Bearer amvision-default-user-token"}

    with TestClient(app) as client:
        storage: LocalDatasetStorage = app.state.dataset_storage
        session_factory: SessionFactory = app.state.session_factory
        queue_backend: LocalFileQueueBackend = app.state.queue_backend
        task_service = SqlAlchemyTaskService(session_factory)

        # 1. Training output file download returns 200 for anomaly task
        train_task_id = f"task-{uuid4().hex[:12]}"
        metrics_key = f"projects/proj-batch-a/model-trainings/{train_task_id}/attempt-1/training_metrics.json"
        storage.write_json(metrics_key, {"image_auroc": 0.99})
        created_train = task_service.create_task(
            CreateTaskRequest(
                task_id=train_task_id,
                project_id="proj-batch-a",
                task_kind=ANOMALY_TRAINING_TASK_KIND,
                display_name="anomaly-dl-test",
                worker_pool="anomaly-training",
                task_spec={"task_type": "anomaly", "model_type": "patchcore"},
                metadata={"task_type": "anomaly"},
                created_by="tester",
            )
        )
        task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=created_train.task_id,
                event_type="state",
                message="running",
                payload={"state": "running"},
            )
        )
        task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=created_train.task_id,
                event_type="result",
                message="done",
                payload={
                    "state": "succeeded",
                    "result": {"metrics_object_key": metrics_key},
                },
            )
        )
        dl_train = client.get(
            f"/api/v1/models/anomaly/training-tasks/{train_task_id}/output-files/train-metrics/download",
            headers=headers,
        )
        assert dl_train.status_code == 200, dl_train.text
        assert b"image_auroc" in dl_train.content

        # 2. Conversion build download (legacy output_object_key fallback) + GET detail + DELETE record
        conv_task_id = f"task-{uuid4().hex[:12]}"
        onnx_key = f"projects/proj-batch-a/model-conversions/{conv_task_id}/attempt-1/model.onnx"
        storage.write_bytes(onnx_key, b"fake-onnx-binary")
        created_conv = task_service.create_task(
            CreateTaskRequest(
                task_id=conv_task_id,
                project_id="proj-batch-a",
                task_kind=ANOMALY_CONVERSION_TASK_KIND,
                display_name="anomaly-conv-dl",
                worker_pool="anomaly-conversion",
                task_spec={"task_type": "anomaly", "model_type": "patchcore", "target_format": "onnx"},
                metadata={"task_type": "anomaly"},
                created_by="tester",
            )
        )
        task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=created_conv.task_id,
                event_type="state",
                message="running",
                payload={"state": "running"},
            )
        )
        task_service.execute_task_state_event_command(
            AppendTaskEventRequest(
                task_id=created_conv.task_id,
                event_type="result",
                message="done",
                payload={
                    "state": "succeeded",
                    "result": {
                        "model_build_id": "build-legacy-1",
                        "build_format": "onnx",
                        "runtime_backend": "onnxruntime",
                        "runtime_precision": "fp32",
                        "output_object_key": onnx_key,
                    },
                },
            )
        )
        conv_detail = client.get(
            f"/api/v1/models/anomaly/conversion-tasks/{conv_task_id}",
            headers=headers,
        )
        assert conv_detail.status_code == 200, conv_detail.text
        assert conv_detail.json()["builds"][0]["build_file_uri"] == onnx_key

        dl_conv = client.get(
            f"/api/v1/models/anomaly/conversion-tasks/{conv_task_id}/builds/build-legacy-1/primary/download",
            headers=headers,
        )
        assert dl_conv.status_code == 200, dl_conv.text
        assert dl_conv.content == b"fake-onnx-binary"

        del_conv = client.delete(
            f"/api/v1/models/anomaly/conversion-tasks/{conv_task_id}/record",
            headers=headers,
        )
        assert del_conv.status_code == 204, del_conv.text

        # 3. Direct inference record save (POST /api/v1/inference-records) for anomaly
        rec_resp = client.post(
            "/api/v1/inference-records",
            json={
                "project_id": "proj-batch-a",
                "request_id": f"req-{uuid4().hex[:8]}",
                "task_type": "anomaly",
                "deployment_instance_id": "dep-anom-1",
                "input_label": "bottle_ng.png",
                "result_payload": {
                    "verdict": "anomaly",
                    "is_anomalous": True,
                    "anomaly_score": 0.87,
                    "decision_threshold": 0.5,
                    "pixel_threshold": 0.5,
                    "gray_zone": False,
                    "defect_regions": [{"bbox": [10, 10, 20, 20], "area": 400}],
                    "defect_region_count": 1,
                    "image_width": 256,
                    "image_height": 256,
                    "latency_ms": 12.3,
                },
                "parameters": {"decision_threshold": 0.5},
            },
            headers=headers,
        )
        assert rec_resp.status_code == 201, rec_resp.text
        rec_body = rec_resp.json()
        assert rec_body["task_type"] == "anomaly"
        assert rec_body["item_count"] == 1
        assert rec_body["result_summary"]["verdict"] == "anomaly"
        assert rec_body["result_summary"]["anomaly_score"] == pytest.approx(0.87)

        # 4. Batch inference service end-to-end execution + heatmap/mask serving for anomaly
        class _FakeSyncSupervisor:
            def ensure_deployment(self, _cfg: object) -> None:
                return None

            def get_status(self, _cfg: object) -> SimpleNamespace:
                return SimpleNamespace(process_state="running")

            def run_inference(self, *, config: object, request: object) -> SimpleNamespace:
                heatmap_buf = np.full((16, 16), 200, dtype=np.uint8)
                mask_buf = np.zeros((16, 16), dtype=np.uint8)
                mask_buf[4:12, 4:12] = 255
                from io import BytesIO

                hm_io, mk_io = BytesIO(), BytesIO()
                Image.fromarray(heatmap_buf, mode="L").save(hm_io, format="PNG")
                Image.fromarray(mask_buf, mode="L").save(mk_io, format="PNG")
                from backend.service.application.runtime.tasks.task_prediction_runtime import (
                    deserialize_prediction_execution_result,
                    serialize_prediction_execution_result,
                )

                # 模拟真实 worker 落盘，并经过生产 IPC 编解码，禁止靠进程内的图片字节通过测试。
                prefix = request.extra_options["artifact_object_prefix"]
                assert prefix.startswith("projects/proj-batch-a/results/batch-inference/")
                storage.write_bytes(f"{prefix}/heatmap.png", hm_io.getvalue())
                storage.write_bytes(f"{prefix}/mask.png", mk_io.getvalue())
                result = AnomalyPredictionExecutionResult(
                    verdict="anomaly",
                    is_anomalous=True,
                    anomaly_score=0.81,
                    raw_score=4.2,
                    decision_threshold=0.5,
                    pixel_threshold=0.5,
                    gray_zone=False,
                    defect_regions=({"bbox": [4, 4, 8, 8], "area": 64},),
                    image_width=16,
                    image_height=16,
                    latency_ms=5.5,
                    heatmap_object_key=f"{prefix}/heatmap.png",
                    mask_object_key=f"{prefix}/mask.png",
                    runtime_session_info=AnomalyRuntimeSessionInfo(
                        model_type="patchcore",
                        model_scale="default",
                        runtime_backend="onnxruntime",
                        device_name="cpu",
                        runtime_precision="fp32",
                        decision_threshold=0.5,
                        pixel_threshold=0.5,
                        threshold_source="deployment_snapshot",
                    ),
                )
                payload = serialize_prediction_execution_result(task_type="anomaly", execution_result=result)
                return SimpleNamespace(
                    instance_id="inst-sync-1",
                    execution_result=deserialize_prediction_execution_result(
                        task_type="anomaly", payload=payload,
                    ),
                )

        batch_svc = SqlAlchemyBatchInferenceTaskService(
            session_factory=session_factory,
            dataset_storage=storage,
            queue_backend=queue_backend,
            sync_supervisor=_FakeSyncSupervisor(),  # type: ignore[arg-type]
            spawn_background=False,
        )
        fake_dep_view = SimpleNamespace(
            task_type="anomaly",
            display_name="PatchCore 批推部署",
            model_version_id="mv-1",
            model_build_id="mb-1",
        )
        fake_process_cfg = SimpleNamespace(
            deployment_instance_id="dep-anom-batch-1",
            runtime_target=RuntimeTargetSnapshot(
                project_id="proj-batch-a",
                model_id="m-1",
                model_type="patchcore",
                model_version_id="mv-1",
                model_build_id="mb-1",
                model_name="patchcore-batch",
                model_scale="default",
                task_type="anomaly",
                source_kind="trained",
                runtime_profile_id="onnxruntime-cpu",
                runtime_backend="onnxruntime",
                device_name="cpu",
                runtime_precision="fp32",
                input_size=(256, 256),
                labels=(),
                runtime_artifact_file_id="file-onnx-1",
                runtime_artifact_storage_uri="projects/proj-batch-a/model.onnx",
                runtime_artifact_path=storage.resolve("projects/proj-batch-a/model.onnx"),
                runtime_artifact_file_type="onnx",
                model_config={"anomaly_thresholds": {"image_threshold": 0.5, "pixel_threshold": 0.5}},
            ),
        )
        def resolve_batch_target(deployment_id, *, visible_project_ids, expected_task_type):
            assert deployment_id == "dep-anom-batch-1"
            assert visible_project_ids == ("proj-batch-a",) and expected_task_type == "anomaly"
            return fake_dep_view, fake_process_cfg

        batch_svc.deployments.resolve_visible_process_context = resolve_batch_target

        from io import BytesIO

        img_io = BytesIO()
        Image.new("RGB", (16, 16), (80, 90, 100)).save(img_io, format="PNG")
        batch_rec = batch_svc.create_batch_task(
            CreateBatchInferenceTaskCommand(
                project_id="proj-batch-a",
                task_type="anomaly",
                deployment_instance_id="dep-anom-batch-1",
                display_name="异常批量推理验证",
                source_kind="upload",
                runtime_mode="sync",
                uploaded_images=(UploadedBatchImageInput(filename="ng_01.png", content=img_io.getvalue()),),
                created_by="tester",
            ),
            sync_supervisor=_FakeSyncSupervisor(),  # type: ignore[arg-type]
        )
        assert batch_rec.parameters_json["decision_threshold"] == 0.5
        assert batch_rec.parameters_json["pixel_threshold"] == 0.5
        assert "score_threshold" not in batch_rec.parameters_json
        done_batch = batch_svc.process_batch_task(batch_rec.batch_task_id)
        assert done_batch.state == "succeeded"
        assert done_batch.succeeded_items == 1

        items = batch_svc.list_batch_items(batch_rec.batch_task_id, visible_project_ids=("proj-batch-a",))
        assert len(items) == 1
        assert items[0].result_summary_json["verdict"] == "anomaly"
        assert items[0].result_summary_json["anomaly_score"] == pytest.approx(0.81)

        # 已入队的任务不能随部署切版而改用另一构建。
        stale = batch_svc.create_batch_task(
            CreateBatchInferenceTaskCommand(
                project_id="proj-batch-a", task_type="anomaly", deployment_instance_id="dep-anom-batch-1",
                display_name="切版校验", source_kind="upload", runtime_mode="sync",
                uploaded_images=(UploadedBatchImageInput(filename="test.png", content=img_io.getvalue()),),
            ),
            sync_supervisor=_FakeSyncSupervisor(),
        )
        fake_dep_view.model_build_id = "mb-2"
        rejected = batch_svc.process_batch_task(stale.batch_task_id)
        assert rejected.state == "failed" and rejected.skipped_items == 1
        assert "构建已变化" in rejected.error_message

        hm_resp = client.get(
            f"/api/v1/inference-batches/{batch_rec.batch_task_id}/items/{items[0].item_id}/image",
            params={"kind": "heatmap"},
            headers=headers,
        )
        mk_resp = client.get(
            f"/api/v1/inference-batches/{batch_rec.batch_task_id}/items/{items[0].item_id}/image",
            params={"kind": "mask"},
            headers=headers,
        )
        assert hm_resp.status_code == 200, hm_resp.text
        assert mk_resp.status_code == 200, mk_resp.text
        assert hm_resp.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert mk_resp.content[:8] == b"\x89PNG\r\n\x1a\n"
