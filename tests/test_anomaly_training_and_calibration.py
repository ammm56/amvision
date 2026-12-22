"""Phase 1 异常检测五模型离线训练、智能预检、纯正常标定与后处理测试。"""

from __future__ import annotations

import socket
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image

from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyActiveThresholds,
    AnomalyArtifactMetadata,
    AnomalyPostprocessDefaults,
    AnomalyRawCalibration,
    CenterCropConfig,
    SpatialSizeSchema,
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalyDatasetBundle,
    AnomalySampleItem,
    inspect_anomaly_training_dataset,
    load_anomaly_samples_from_mvtec_directory,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
    encode_binary_mask_png,
    encode_grayscale_heatmap_png,
    encode_heatmap_preview_png,
    preprocess_image_rgb,
)
from backend.service.application.models.anomaly.trainer import (
    AnomalyTrainingConfig,
    load_anomaly_torch_checkpoint,
    run_anomaly_training,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
)

PRETRAINED_ROOT = Path("data/files/models/pretrained/anomaly").resolve()


def _write_synthetic_image(
    path: Path,
    *,
    width: int = 128,
    height: int = 128,
    seed: int = 0,
    with_defect: bool = False,
) -> Path:
    """生成带轻微纹理噪声的合成正常/异常工业图像。"""

    rng = np.random.default_rng(seed)
    base = np.full((height, width, 3), 120, dtype=np.int16)
    noise = rng.integers(-8, 9, size=(height, width, 3), dtype=np.int16)
    img = np.clip(base + noise, 0, 255).astype(np.uint8)
    if with_defect:
        y0, y1 = height // 3, height // 3 + max(12, height // 6)
        x0, x1 = width // 3, width // 3 + max(12, width // 6)
        img[y0:y1, x0:x1] = np.array([245, 25, 25], dtype=np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img, mode="RGB").save(path, format="PNG")
    return path


def _write_synthetic_mask(
    path: Path,
    *,
    width: int = 128,
    height: int = 128,
    non_empty: bool = True,
) -> Path:
    """生成对应的二值缺陷掩膜 PNG。"""

    mask = np.zeros((height, width), dtype=np.uint8)
    if non_empty:
        y0, y1 = height // 3, height // 3 + max(12, height // 6)
        x0, x1 = width // 3, width // 3 + max(12, width // 6)
        mask[y0:y1, x0:x1] = 255
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(mask, mode="L").save(path, format="PNG")
    return path


def _build_synthetic_mvtec_bundle(
    root: Path,
    *,
    train_normal: int = 6,
    train_anomaly: int = 0,
    val_normal: int = 2,
    val_anomaly: int = 2,
    include_masks: bool = True,
    width: int = 128,
    height: int = 128,
) -> AnomalyDatasetBundle:
    """构造本地 MVTec 目录结构并加载为 ``AnomalyDatasetBundle``。"""

    for i in range(train_normal):
        _write_synthetic_image(root / "train" / "good" / f"ok_{i:02d}.png", width=width, height=height, seed=10 + i)
    for i in range(train_anomaly):
        _write_synthetic_image(
            root / "train" / "scratch" / f"ng_{i:02d}.png",
            width=width,
            height=height,
            seed=100 + i,
            with_defect=True,
        )
        if include_masks:
            _write_synthetic_mask(
                root / "ground_truth" / "scratch" / f"ng_{i:02d}_mask.png",
                width=width,
                height=height,
                non_empty=True,
            )

    for i in range(val_normal):
        _write_synthetic_image(root / "val" / "good" / f"val_ok_{i:02d}.png", width=width, height=height, seed=200 + i)
    for i in range(val_anomaly):
        _write_synthetic_image(
            root / "val" / "scratch" / f"val_ng_{i:02d}.png",
            width=width,
            height=height,
            seed=300 + i,
            with_defect=True,
        )
        if include_masks:
            _write_synthetic_mask(
                root / "ground_truth" / "scratch" / f"val_ng_{i:02d}_mask.png",
                width=width,
                height=height,
                non_empty=True,
            )
    return load_anomaly_samples_from_mvtec_directory(root)


def test_smart_preflight_unsupervised_filter_supervised_masks_and_val_fallback(tmp_path: Path) -> None:
    """验证无监督自动过滤异常图、监督缺掩膜拒绝与 val 缺失回退规则。"""

    # 1. 无监督自动过滤 train 中的异常样本并给出告警
    mixed_bundle = _build_synthetic_mvtec_bundle(
        tmp_path / "mixed",
        train_normal=4,
        train_anomaly=2,
        val_normal=0,
        val_anomaly=0,
        include_masks=True,
    )
    preflight = inspect_anomaly_training_dataset(
        mixed_bundle,
        model_type="patchcore",
        training_mode="unsupervised",
    )
    assert preflight.filtered_train_anomaly_count == 2
    assert all(sample.label == "normal" for sample in preflight.train_samples)
    assert preflight.validation_split_used == "train_split"
    assert len(preflight.val_samples) >= 1
    assert any("自动过滤" in msg for msg in preflight.warnings)

    # 2. supersimplenet 监督模式在缺少掩膜时必须拒绝启动
    no_mask_bundle = _build_synthetic_mvtec_bundle(
        tmp_path / "no_mask",
        train_normal=3,
        train_anomaly=2,
        val_normal=1,
        val_anomaly=1,
        include_masks=False,
    )
    with pytest.raises(InvalidRequestError, match="有效非空像素掩膜"):
        inspect_anomaly_training_dataset(
            no_mask_bundle,
            model_type="supersimplenet",
            training_mode="supervised",
        )

    # 3. supersimplenet 监督模式存在全零空掩膜也必须拒绝启动
    empty_mask_root = tmp_path / "empty_mask"
    _write_synthetic_image(empty_mask_root / "train" / "good" / "ok_0.png", seed=1)
    _write_synthetic_image(empty_mask_root / "train" / "dent" / "ng_0.png", seed=2, with_defect=True)
    _write_synthetic_mask(empty_mask_root / "ground_truth" / "dent" / "ng_0_mask.png", non_empty=False)
    empty_bundle = load_anomaly_samples_from_mvtec_directory(empty_mask_root)
    with pytest.raises(InvalidRequestError, match="有效非空像素掩膜"):
        inspect_anomaly_training_dataset(
            empty_bundle,
            model_type="supersimplenet",
            training_mode="supervised",
        )

    # 4. 非 supersimplenet 拒绝 supervised 模式
    with pytest.raises(InvalidRequestError, match="仅 supersimplenet"):
        inspect_anomaly_training_dataset(
            mixed_bundle,
            model_type="patchcore",
            training_mode="supervised",
        )

    # 5. val 为空但 test 存在时优先回退至 test
    sample_ok = AnomalySampleItem(sample_id="s1", split="train", image_path=tmp_path / "mixed/train/good/ok_00.png", label="normal")
    sample_test = AnomalySampleItem(sample_id="t1", split="test", image_path=tmp_path / "mixed/train/good/ok_01.png", label="normal")
    fallback_bundle = AnomalyDatasetBundle(train=(sample_ok,), val=(), test=(sample_test,))
    test_preflight = inspect_anomaly_training_dataset(
        fallback_bundle,
        model_type="patchcore",
        training_mode="unsupervised",
    )
    assert test_preflight.validation_split_used == "test"
    assert len(test_preflight.val_samples) == 1


def test_postprocessor_normalization_unmap_regions_and_encoders() -> None:
    """验证固定锚点归一化、resize-center-crop 坐标还原、连通域提取与 PNG 编码。"""

    input_spec = build_anomaly_model_input_spec(
        model_type="patchcore",
        spatial_size=SpatialSize(width=64, height=64),
        center_crop=True,
    )
    metadata = AnomalyArtifactMetadata(
        model_type="patchcore",
        model_scale="default",
        training_mode="unsupervised",
        input_spec=input_spec.to_payload(),
        center_crop=CenterCropConfig(
            resize_size=SpatialSizeSchema(width=80, height=80),
            crop_size=SpatialSizeSchema(width=64, height=64),
        ),
        raw_calibration=AnomalyRawCalibration(
            image_min=0.0,
            image_max=2.0,
            pixel_min=0.0,
            pixel_max=2.0,
            raw_image_threshold=1.0,
            raw_pixel_threshold=1.0,
            threshold_source="f1_adaptive",
            normal_quantile=None,
            validation_split_used="val",
        ),
        active_thresholds=AnomalyActiveThresholds(image_threshold=0.5, pixel_threshold=0.5),
        postprocess_defaults=AnomalyPostprocessDefaults(min_region_area_pixels=16, max_regions=8),
    )

    processor = AnomalyPostProcessor(metadata)
    # 原始阈值处精确映射到 0.5
    assert processor.normalize_score(1.0) == pytest.approx(0.5, abs=1e-6)
    assert processor.normalize_score(2.0) == pytest.approx(1.0, abs=1e-6)
    assert processor.normalize_score(0.0) == pytest.approx(0.0, abs=1e-6)

    raw_map = np.zeros((64, 64), dtype=np.float32)
    raw_map[20:40, 20:40] = 1.8
    result = processor.postprocess(
        raw_score=1.4,
        raw_map=raw_map,
        original_height=160,
        original_width=160,
        gray_zone_margin=0.25,
    )
    assert result.is_anomalous is True
    assert result.verdict == "anomaly"
    assert result.gray_zone is True
    assert result.pixel_norm_orig.shape == (160, 160)
    assert result.binary_mask_orig.shape == (160, 160)
    # 中心裁剪外围区域应保持 0（贴回周边补零）
    assert float(result.pixel_norm_orig[0, 0]) == 0.0
    assert len(result.defect_regions) == 1
    region = result.defect_regions[0]
    assert region.region_id == 1
    assert region.area_pixels >= 16
    assert len(region.polygon) >= 3

    gray_png = encode_grayscale_heatmap_png(result.pixel_norm_orig)
    mask_png = encode_binary_mask_png(result.binary_mask_orig)
    rgb = np.full((160, 160, 3), 128, dtype=np.uint8)
    preview_png = encode_heatmap_preview_png(rgb, result.pixel_norm_orig)
    assert gray_png.startswith(b"\x89PNG")
    assert mask_png.startswith(b"\x89PNG")
    assert preview_png.startswith(b"\x89PNG")


@pytest.mark.parametrize(
    ("model_type", "model_scale", "training_mode", "input_hw", "extra_cfg"),
    [
        ("patchcore", "default", "unsupervised", (128, 128), {"coreset_sampling_ratio": 0.2}),
        (
            "mh-patchcore",
            "default",
            "unsupervised",
            (128, 128),
            {"memory_bank_size": 64, "local_coreset_size": 32},
        ),
        (
            "efficient-ad",
            "small",
            "unsupervised",
            (256, 256),
            {"use_penalty_dataset": False, "max_epochs": 1, "batch_size": 1},
        ),
        ("supersimplenet", "default", "unsupervised", (128, 128), {"max_epochs": 1, "batch_size": 2}),
        ("supersimplenet", "default", "supervised", (128, 128), {"max_epochs": 1, "batch_size": 2}),
        (
            "dinomaly",
            "small",
            "unsupervised",
            (224, 224),
            {"max_epochs": 1, "batch_size": 2, "decoder_depth": 2, "use_context_recentering": True},
        ),
    ],
)
def test_all_five_models_offline_training_and_checkpoint_reload_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model_type: str,
    model_scale: str,
    training_mode: str,
    input_hw: tuple[int, int],
    extra_cfg: dict[str, object],
) -> None:
    """断网条件下验证全部第一批 5 模型离线训练、metadata 落盘与 checkpoint 重载数值一致。"""

    def _forbid_network(*args: object, **kwargs: object) -> None:
        raise OSError("禁止在离线训练中访问外网")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    dataset_root = tmp_path / f"ds_{model_type}_{training_mode}"
    bundle = _build_synthetic_mvtec_bundle(
        dataset_root,
        train_normal=6 if model_type == "mh-patchcore" else 3,
        train_anomaly=2 if training_mode == "supervised" else 0,
        val_normal=2,
        val_anomaly=2,
        include_masks=True,
        width=input_hw[1],
        height=input_hw[0],
    )

    config = AnomalyTrainingConfig(
        model_type=model_type,  # type: ignore[arg-type]
        model_scale=model_scale,
        training_mode=training_mode,  # type: ignore[arg-type]
        input_width=input_hw[1],
        input_height=input_hw[0],
        device=device,
        **extra_cfg,  # type: ignore[arg-type]
    )
    out_dir = tmp_path / f"out_{model_type}_{training_mode}"
    outcome = run_anomaly_training(
        dataset_bundle=bundle,
        config=config,
        output_dir=out_dir,
        pretrained_root=PRETRAINED_ROOT,
    )

    assert outcome.checkpoint_path.is_file()
    assert outcome.metadata_path.is_file()
    assert outcome.metrics_path.is_file()

    loaded_meta = read_anomaly_artifact_metadata(outcome.metadata_path)
    assert loaded_meta.schema_version == "amvar.anomaly-artifact.v1"
    assert loaded_meta.model_type == model_type
    assert loaded_meta.training_mode == training_mode
    assert loaded_meta.raw_calibration.threshold_source == "f1_adaptive"
    assert loaded_meta.active_thresholds.image_threshold == 0.5
    assert loaded_meta.tiling is None

    # 重载 checkpoint 验证前向输出有限且两次加载完全一致
    reloaded_a, _ = load_anomaly_torch_checkpoint(outcome.checkpoint_path, device=device)
    reloaded_b, _ = load_anomaly_torch_checkpoint(outcome.checkpoint_path, device=device)
    sample_rgb = np.asarray(Image.open(bundle.val[0].image_path).convert("RGB"), dtype=np.uint8)
    tensor = preprocess_image_rgb(sample_rgb, loaded_meta.to_model_input_spec(), loaded_meta.center_crop)
    batch = torch.from_numpy(tensor).unsqueeze(0).to(device=device, dtype=torch.float32)

    with torch.no_grad():
        out_a = reloaded_a(batch)
        out_b = reloaded_b(batch)

    score_a = float(out_a.pred_score.detach().float().cpu().reshape(-1)[0].item())
    score_b = float(out_b.pred_score.detach().float().cpu().reshape(-1)[0].item())
    map_a = out_a.anomaly_map.detach().float().cpu().numpy()
    map_b = out_b.anomaly_map.detach().float().cpu().numpy()
    assert np.isfinite(score_a)
    assert np.all(np.isfinite(map_a))
    assert abs(score_a - score_b) <= 1e-5
    assert float(np.max(np.abs(map_a - map_b))) <= 1e-5


def test_pure_normal_validation_triggers_q99_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证验证集仅含正常样本时自动启用 ``normal_quantile_fallback``（q=0.99）。"""

    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: (_ for _ in ()).throw(OSError("offline")))

    bundle = _build_synthetic_mvtec_bundle(
        tmp_path / "pure_normal_ds",
        train_normal=4,
        train_anomaly=0,
        val_normal=3,
        val_anomaly=0,
        include_masks=False,
        width=128,
        height=128,
    )
    config = AnomalyTrainingConfig(
        model_type="patchcore",
        model_scale="default",
        resize_mode="antialias",
        input_width=128,
        input_height=128,
        coreset_sampling_ratio=0.25,
        device="cuda:0" if torch.cuda.is_available() else "cpu",
    )
    outcome = run_anomaly_training(
        dataset_bundle=bundle,
        config=config,
        output_dir=tmp_path / "pure_normal_out",
        pretrained_root=PRETRAINED_ROOT,
    )
    cal = outcome.metadata.raw_calibration
    summary = outcome.metrics["fit_metrics"]["calibration_summary"]
    assert outcome.metadata.to_model_input_spec().preprocess_contract_version == 2
    assert summary["resize_mode"] == "antialias"
    assert summary["normal_upper_bound"] is True
    assert summary["normal_max"] >= summary["normal_second_max"]
    assert summary["normal_max"] < cal.raw_image_threshold
    assert (summary["normal_max_sample_id"], summary["normal_max_file"]) in {
        (item.sample_id, item.image_path.name) for item in bundle.val
    }
    assert cal.threshold_source == "normal_quantile_fallback"
    assert cal.localization == "conditional"
    assert cal.contrast_threshold is None
    assert cal.normal_quantile == pytest.approx(0.99)
    assert cal.image_max > cal.raw_image_threshold
    assert cal.pixel_max > cal.raw_pixel_threshold


def test_anomaly_auto_batch_memory_fraction_and_efficientad_constraint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证异常训练 AutoBatch 显存比例解析（CPU 回退 + CUDA 实测探测）与 EfficientAD 单图约束。"""

    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: (_ for _ in ()).throw(OSError("offline")))

    bundle = _build_synthetic_mvtec_bundle(
        tmp_path / "autobatch_ds",
        train_normal=6,
        train_anomaly=0,
        val_normal=2,
        val_anomaly=2,
        include_masks=True,
        width=128,
        height=128,
    )

    # 1. CPU AutoBatch 回退
    cpu_outcome = run_anomaly_training(
        dataset_bundle=bundle,
        config=AnomalyTrainingConfig(
            model_type="patchcore",
            model_scale="default",
            input_width=128,
            input_height=128,
            batch_mode="auto",
            batch_size=None,
            batch_target_memory_fraction=0.5,
            coreset_sampling_ratio=0.25,
            device="cpu",
        ),
        output_dir=tmp_path / "out_cpu_auto",
        pretrained_root=PRETRAINED_ROOT,
    )
    cpu_res = cpu_outcome.metrics["batch_resolution"]
    assert cpu_res["mode"] == "auto-cpu-fallback"
    assert cpu_res["batch_size"] == 6
    assert cpu_res["target_memory_fraction"] == pytest.approx(0.5)

    # 2. EfficientAD 在 auto 模式下自动锁定为 batch_size=1（不报错阻断）
    ead_bundle = _build_synthetic_mvtec_bundle(
        tmp_path / "autobatch_ead_ds",
        train_normal=3,
        train_anomaly=0,
        val_normal=2,
        val_anomaly=2,
        include_masks=True,
        width=256,
        height=256,
    )
    ead_outcome = run_anomaly_training(
        dataset_bundle=ead_bundle,
        config=AnomalyTrainingConfig(
            model_type="efficient-ad",
            model_scale="small",
            input_width=256,
            input_height=256,
            max_epochs=1,
            batch_mode="auto",
            batch_size=None,
            batch_target_memory_fraction=0.6,
            use_penalty_dataset=False,
            device="cpu",
        ),
        output_dir=tmp_path / "out_ead_auto",
        pretrained_root=PRETRAINED_ROOT,
    )
    ead_res = ead_outcome.metrics["batch_resolution"]
    assert ead_res["mode"] == "fixed-model-constraint"
    assert ead_res["batch_size"] == 1

    # 3. 当 CUDA 可用时，实测 SuperSimpleNet 按显存百分比自动探测真实 batch_size
    if torch.cuda.is_available():
        cuda_outcome = run_anomaly_training(
            dataset_bundle=bundle,
            config=AnomalyTrainingConfig(
                model_type="supersimplenet",
                model_scale="default",
                input_width=128,
                input_height=128,
                max_epochs=1,
                batch_mode="auto",
                batch_size=None,
                batch_target_memory_fraction=0.45,
                device="cuda:0",
            ),
            output_dir=tmp_path / "out_ssn_cuda_auto",
            pretrained_root=PRETRAINED_ROOT,
        )
        cuda_res = cuda_outcome.metrics["batch_resolution"]
        assert cuda_res["mode"] in {"auto-cuda-profile", "auto-memory-fallback"}
        assert 1 <= int(cuda_res["batch_size"]) <= 6
        assert cuda_res["target_memory_fraction"] == pytest.approx(0.45)


def test_anomaly_pretrained_seeder_and_platform_base_fallback_for_isolated_storage(
    tmp_path: Path,
) -> None:
    """隔离存储目录未复制预置权重时，seeder 与 platform-base 均应回退识别默认离线权重目录。"""

    if not PRETRAINED_ROOT.is_dir():
        pytest.skip("本地离线预训练权重目录不存在")

    from types import SimpleNamespace

    from backend.service.api.rest.v1.routes.models.services import (
        list_platform_base_model_responses,
    )
    from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
        AnomalyPretrainedModelCatalogSeeder,
    )
    from backend.service.domain.models.anomaly_model_spec import (
        ANOMALY_PRETRAINED_ASSET_SPECS,
    )
    from backend.service.infrastructure.db.schema import initialize_database_schema
    from backend.service.infrastructure.db.session import (
        DatabaseSettings,
        SessionFactory,
    )
    from backend.service.infrastructure.object_store.local_dataset_storage import (
        DatasetStorageSettings,
        LocalDatasetStorage,
    )

    isolated_root = tmp_path / "isolated_storage"
    isolated_root.mkdir(parents=True, exist_ok=True)
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=isolated_root))
    session_factory = SessionFactory(
        DatabaseSettings(url=f"sqlite:///{(tmp_path / 'isolated.db').as_posix()}")
    )
    initialize_database_schema(session_factory)
    try:
        runtime = SimpleNamespace(
            session_factory=session_factory,
            dataset_storage=storage,
        )
        AnomalyPretrainedModelCatalogSeeder().seed(runtime)  # type: ignore[arg-type]

        models = list_platform_base_model_responses(
            session_factory=session_factory,
            model_name=None,
            model_scale=None,
            task_type="anomaly",
            limit=100,
            storage=storage,
        )
        assert len(models) == len(ANOMALY_PRETRAINED_ASSET_SPECS)
        assert all(
            version.checkpoint_state == "present"
            for model in models
            for version in model.available_versions
        )
    finally:
        session_factory.engine.dispose()


@pytest.mark.parametrize(
    ("model_type", "model_scale", "input_hw", "force_cpu", "extra_cfg"),
    [
        (
            "inp-former",
            "small",
            (224, 224),
            False,
            {"max_epochs": 1, "batch_size": 2, "inp_num": 4},
        ),
        (
            "fre",
            "default",
            (128, 128),
            True,
            {"max_epochs": 1, "batch_size": 2, "pooling_kernel_size": 2},
        ),
        (
            "foundad",
            "dinov2-small",
            (224, 224),
            False,
            {"max_epochs": 1, "batch_size": 2, "pred_emb_dim": 192},
        ),
        (
            "foundad",
            "dinov3-base",
            (224, 224),
            False,
            {"max_epochs": 1, "batch_size": 2, "pred_emb_dim": 384},
        ),
        (
            "glass",
            "default",
            (288, 288),
            False,
            {"max_epochs": 1, "batch_size": 2, "use_dtd_dataset": True},
        ),
        (
            "glass",
            "default",
            (288, 288),
            False,
            {"max_epochs": 1, "batch_size": 2, "use_dtd_dataset": False},
        ),
    ],
)
def test_batch2_models_offline_training_and_checkpoint_reload_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model_type: str,
    model_scale: str,
    input_hw: tuple[int, int],
    force_cpu: bool,
    extra_cfg: dict[str, object],
) -> None:
    """断网条件下验证第二批可训练模型（INP-Former/FRE/FoundAD/GLASS）训练、标定与重载一致性。"""

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("禁止在离线训练中访问外网")),
    )

    device = "cpu" if force_cpu else ("cuda:0" if torch.cuda.is_available() else "cpu")
    tag = f"{model_type}_{model_scale}_{extra_cfg.get('use_dtd_dataset', 'std')}"
    bundle = _build_synthetic_mvtec_bundle(
        tmp_path / f"ds_{tag}",
        train_normal=3,
        train_anomaly=0,
        val_normal=2,
        val_anomaly=2,
        include_masks=True,
        width=input_hw[1],
        height=input_hw[0],
    )
    config = AnomalyTrainingConfig(
        model_type=model_type,  # type: ignore[arg-type]
        model_scale=model_scale,
        training_mode="unsupervised",
        input_width=input_hw[1],
        input_height=input_hw[0],
        device=device,
        **extra_cfg,  # type: ignore[arg-type]
    )
    outcome = run_anomaly_training(
        dataset_bundle=bundle,
        config=config,
        output_dir=tmp_path / f"out_{tag}",
        pretrained_root=PRETRAINED_ROOT,
    )

    assert outcome.checkpoint_path.is_file()
    assert outcome.metadata_path.is_file()
    assert outcome.metrics_path.is_file()

    loaded_meta = read_anomaly_artifact_metadata(outcome.metadata_path)
    assert loaded_meta.schema_version == "amvar.anomaly-artifact.v1"
    assert loaded_meta.model_type == model_type
    assert loaded_meta.model_scale == model_scale
    assert loaded_meta.raw_calibration.threshold_source == "f1_adaptive"
    assert loaded_meta.active_thresholds.image_threshold == pytest.approx(0.5)

    reloaded_a, _ = load_anomaly_torch_checkpoint(outcome.checkpoint_path, device=device)
    reloaded_b, _ = load_anomaly_torch_checkpoint(outcome.checkpoint_path, device=device)
    sample_rgb = np.asarray(Image.open(bundle.val[0].image_path).convert("RGB"), dtype=np.uint8)
    tensor = preprocess_image_rgb(sample_rgb, loaded_meta.to_model_input_spec(), loaded_meta.center_crop)
    batch = torch.from_numpy(tensor).unsqueeze(0).to(device=device, dtype=torch.float32)

    with torch.no_grad():
        out_a = reloaded_a(batch)
        out_b = reloaded_b(batch)

    score_a = float(out_a.pred_score.detach().float().cpu().reshape(-1)[0].item())
    score_b = float(out_b.pred_score.detach().float().cpu().reshape(-1)[0].item())
    map_a = out_a.anomaly_map.detach().float().cpu().numpy()
    map_b = out_b.anomaly_map.detach().float().cpu().numpy()
    assert np.isfinite(score_a)
    assert np.all(np.isfinite(map_a))
    assert abs(score_a - score_b) <= 1e-5
    assert float(np.max(np.abs(map_a - map_b))) <= 1e-5


def test_foundad_few_shot_train_self_protection_and_param_validations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 FoundAD 2-shot 无 val/test 时触发 train_self 保护以及尺寸/投影维度强校验。"""

    from backend.service.domain.models.anomaly_model_spec import (
        validate_anomaly_spatial_size,
        validate_foundad_projector_embed_dim,
    )

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("offline")),
    )

    # 1. 仅 2 张正常样本且无 val/test 时，不应抽干训练集，而是复用 train_self 标定
    few_shot_bundle = _build_synthetic_mvtec_bundle(
        tmp_path / "foundad_2shot",
        train_normal=2,
        train_anomaly=0,
        val_normal=0,
        val_anomaly=0,
        include_masks=False,
        width=224,
        height=224,
    )
    preflight = inspect_anomaly_training_dataset(
        few_shot_bundle,
        model_type="foundad",
        training_mode="unsupervised",
    )
    assert preflight.validation_split_used == "train_self"
    assert len(preflight.train_samples) == 2
    assert len(preflight.val_samples) == 2

    outcome = run_anomaly_training(
        dataset_bundle=few_shot_bundle,
        config=AnomalyTrainingConfig(
            model_type="foundad",
            model_scale="dinov2-small",
            input_width=224,
            input_height=224,
            max_epochs=1,
            batch_size=2,
            pred_emb_dim=192,
            device="cuda:0" if torch.cuda.is_available() else "cpu",
        ),
        output_dir=tmp_path / "out_foundad_2shot",
        pretrained_root=PRETRAINED_ROOT,
    )
    assert outcome.metadata.raw_calibration.validation_split_used == "train_self"
    assert outcome.metadata.raw_calibration.threshold_source == "normal_quantile_fallback"

    # 2. 第二批尺寸整除/最小边约束校验
    with pytest.raises(ValueError, match="14"):
        validate_anomaly_spatial_size(
            model_type="inp-former",
            model_scale="small",
            spatial_size=SpatialSize(width=256, height=256),
        )
    with pytest.raises(ValueError, match="16"):
        validate_anomaly_spatial_size(
            model_type="foundad",
            model_scale="dinov3-base",
            spatial_size=SpatialSize(width=222, height=222),
        )
    with pytest.raises(ValueError, match="16"):
        validate_anomaly_spatial_size(
            model_type="glass",
            model_scale="default",
            spatial_size=SpatialSize(width=250, height=250),
        )
    with pytest.raises(ValueError, match="16"):
        validate_anomaly_spatial_size(
            model_type="anomalyvfm",
            model_scale="default",
            spatial_size=SpatialSize(width=250, height=250),
        )
    with pytest.raises(ValueError, match="64"):
        validate_anomaly_spatial_size(
            model_type="fre",
            model_scale="default",
            spatial_size=SpatialSize(width=32, height=32),
        )
    with pytest.raises(ValueError, match="16"):
        validate_foundad_projector_embed_dim(
            model_scale="dinov2-large",
            pred_emb_dim=380,
        )


def test_anomalyvfm_zero_shot_dataset_and_sigmoid_default_calibration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """验证 AnomalyVFM 零样本双标定模式、轻量引用 checkpoint (<64KB) 与 CPU 加载告警。"""

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("offline")),
    )

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    bundle = _build_synthetic_mvtec_bundle(
        tmp_path / "vfm_ds",
        train_normal=1,
        train_anomaly=0,
        val_normal=2,
        val_anomaly=2,
        include_masks=True,
        width=128,
        height=128,
    )

    # 1. dataset 标定模式（val 含正常+异常 → f1_adaptive）
    ds_outcome = run_anomaly_training(
        dataset_bundle=bundle,
        config=AnomalyTrainingConfig(
            model_type="anomalyvfm",
            model_scale="default",
            input_width=128,
            input_height=128,
            max_epochs=1,
            batch_size=2,
            calibration_mode="dataset",
            device=device,
        ),
        output_dir=tmp_path / "out_vfm_dataset",
        pretrained_root=PRETRAINED_ROOT,
    )
    assert ds_outcome.checkpoint_path.stat().st_size < 64 * 1024
    assert ds_outcome.metadata.raw_calibration.threshold_source == "f1_adaptive"
    assert ds_outcome.metadata.input_spec["normalization"] == "zero-to-one"

    # 2. sigmoid_default 零样本默认标定（无需验证前向即可直接落盘）
    sig_outcome = run_anomaly_training(
        dataset_bundle=AnomalyDatasetBundle(train=bundle.train, val=(), test=()),
        config=AnomalyTrainingConfig(
            model_type="anomalyvfm",
            model_scale="default",
            input_width=128,
            input_height=128,
            max_epochs=1,
            batch_size=1,
            calibration_mode="sigmoid_default",
            device=device,
        ),
        output_dir=tmp_path / "out_vfm_sigmoid",
        pretrained_root=PRETRAINED_ROOT,
    )
    assert sig_outcome.checkpoint_path.stat().st_size < 64 * 1024
    assert sig_outcome.metadata.raw_calibration.threshold_source == "zero_shot_sigmoid_default"
    assert sig_outcome.metadata.raw_calibration.validation_split_used == "zero_shot_default"

    # 3. 重载轻量引用 checkpoint（CPU 触发慢速告警，前向输出有限）
    with caplog.at_level("WARNING"):
        reloaded, payload = load_anomaly_torch_checkpoint(
            sig_outcome.checkpoint_path,
            device="cpu",
            storage_root=PRETRAINED_ROOT.parents[2],
        )
    assert payload.get("zero_shot_reference") is True
    assert payload.get("state_dict") == {}
    assert any("AnomalyVFM" in rec.message and "CPU" in rec.message for rec in caplog.records)

    sample_rgb = np.asarray(Image.open(bundle.val[0].image_path).convert("RGB"), dtype=np.uint8)
    tensor = preprocess_image_rgb(sample_rgb, sig_outcome.metadata.to_model_input_spec(), None)
    with torch.no_grad():
        out = reloaded(torch.from_numpy(tensor).unsqueeze(0))
    assert np.isfinite(float(out.pred_score.reshape(-1)[0].item()))
    assert out.anomaly_map.shape == (1, 1, 128, 128)


def test_batch2_auto_batch_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证第二批 5 个模型均已接入显存占比 AutoBatch 探测与 CPU 回退。"""

    from backend.service.application.models.anomaly.batch_probe import (
        resolve_anomaly_training_batch_size,
    )
    from backend.service.application.models.anomaly.trainer import (
        build_anomaly_torch_model,
    )
    from backend.service.domain.models.anomaly_model_spec import (
        resolve_anomaly_pretrained_asset,
    )

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("offline")),
    )

    device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
    specs: list[tuple[str, str, int, dict[str, object]]] = [
        ("inp-former", "small", 224, {"inp_num": 4}),
        ("fre", "default", 128, {"pooling_kernel_size": 2}),
        ("foundad", "dinov2-small", 224, {"pred_emb_dim": 192}),
        ("anomalyvfm", "default", 128, {}),
        ("glass", "default", 288, {}),
    ]
    for model_type, model_scale, side, extra in specs:
        asset = resolve_anomaly_pretrained_asset(
            model_type=model_type,
            model_scale=model_scale,
        )
        asset_path = PRETRAINED_ROOT / asset.weight_relative_path
        model_kwargs: dict[str, object] = {"input_size": (side, side), **extra}
        model, _ = build_anomaly_torch_model(
            model_type=model_type,
            model_scale=model_scale,
            pretrained_weights_path=asset_path,
            pre_trained=True,
            model_kwargs=model_kwargs,
        )
        model = model.to(device)
        res = resolve_anomaly_training_batch_size(
            model_type=model_type,
            training_mode="unsupervised",
            model=model,
            device=device,
            input_size_hw=(side, side),
            dataset_size=6,
            batch_mode="auto",
            requested_batch_size=None,
            target_memory_fraction=0.35,
        )
        assert 1 <= res.batch_size <= 6
        if device.type == "cuda":
            assert res.mode in {"auto-cuda-profile", "auto-memory-fallback"}
        else:
            assert res.mode == "auto-cpu-fallback"
        del model
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
