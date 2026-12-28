"""Phase 5 异常检测外部滑窗切片集成（Tiled Ensemble）、分辨率上限边界与 4K 微瑕四后端一致性测试。"""

from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path

import numpy as np
import onnx
import pytest
import torch
from PIL import Image
from pydantic import ValidationError

from backend.service.api.rest.v1.routes.training_parameter_schemas import (
    PatchcoreTrainingParameters,
)
from backend.service.application.annotation_anomaly import require_anomaly_size
from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyTilingConfig,
    SpatialSizeSchema,
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalyDatasetBundle,
    AnomalySampleItem,
    AnomalyTorchDataset,
)
from backend.service.application.models.anomaly.evaluator import (
    evaluate_anomaly_checkpoint,
)
from backend.service.application.models.anomaly.exporter import (
    export_anomaly_to_onnx,
    export_anomaly_to_openvino_ir,
    export_anomaly_to_tensorrt_engine,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
)
from backend.service.application.models.anomaly.trainer import (
    AnomalyTrainingConfig,
    run_anomaly_training,
)
from backend.service.application.runtime.anomaly.predictors import (
    create_anomaly_predictor,
)
from backend.service.application.runtime.anomaly.runtime import (
    AnomalyModelRuntimeSession,
    AnomalyPredictionRequest,
    AnomalyRuntimeSessionInfo,
)
from backend.service.application.runtime.anomaly.tiling import (
    AnomalyTiledProcessor,
    build_feather_weight_2d,
    validate_anomaly_image_bounds,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
)

PRETRAINED_ROOT = Path("data/files/models/pretrained/anomaly").resolve()


@pytest.mark.parametrize("limit", [1, 2, 3, 5, 9])
def test_limited_training_tiles_cover_all_positions(tmp_path: Path, limit: int) -> None:
    """逐图限制训练片数时，各网格位置都要有机会学习正常外观。"""
    from collections import Counter

    path = tmp_path / "normal.png"
    Image.new("RGB", (256, 256)).save(path)
    samples = [AnomalySampleItem(str(i), "train", path, "normal") for i in range(9)]
    spec = build_anomaly_model_input_spec(
        model_type="patchcore", spatial_size=SpatialSize(width=128, height=128)
    )
    tiling = AnomalyTilingConfig(
        tile_size=SpatialSizeSchema(width=128, height=128),
        stride=SpatialSizeSchema(width=64, height=64),
    )
    dataset = AnomalyTorchDataset(samples, input_spec=spec, tiling=tiling, max_tiles_per_image=limit)
    entries = dataset._tile_entries
    assert entries is not None and len(entries) == len(set(entries)) == 9 * limit
    counts = Counter((y, x) for _, y, x, _, _ in entries)
    assert len(counts) == 9 and set(counts.values()) == {limit}


def _make_4k_industrial_surface(
    seed: int,
    *,
    width: int = 3840,
    height: int = 2160,
    defect_box: tuple[int, int, int, int] | None = None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """生成 4K（3840×2160）均匀纹理工业金属表面图与可选 28×28 级微瑕区域。"""

    rng = np.random.default_rng(seed)
    # 使用轻量级周期纹理 + 微小像素噪声，保证 4K 合成速度极快且局部特征一致
    tile_noise = rng.integers(-4, 5, size=(256, 256, 3), dtype=np.int16)
    reps_y = (height + 255) // 256
    reps_x = (width + 255) // 256
    noise = np.tile(tile_noise, (reps_y, reps_x, 1))[:height, :width, :]
    arr = np.clip(np.int16(132) + noise, 0, 255).astype(np.uint8)

    mask: np.ndarray | None = None
    if defect_box is not None:
        x0, y0, x1, y1 = defect_box
        arr[y0:y1, x0:x1] = np.array([250, 15, 15], dtype=np.uint8)
        mask = np.zeros((height, width), dtype=np.uint8)
        mask[y0:y1, x0:x1] = 255
    return arr, mask


def _save_png(path: Path, arr: np.ndarray) -> Path:
    """将 RGB 或灰度数组保存为 PNG 文件。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "RGB" if arr.ndim == 3 else "L"
    Image.fromarray(arr, mode=mode).save(path, format="PNG")
    return path


def _make_session(
    *,
    backend: str,
    artifact_path: Path,
    metadata,
    device_name: str,
) -> AnomalyModelRuntimeSession:
    """构造指定后端的异常检测统一运行时会话。"""

    predictor = create_anomaly_predictor(
        runtime_backend=backend,
        artifact_path=artifact_path,
        device_name=device_name,
    )
    postprocessor = AnomalyPostProcessor(metadata)
    return AnomalyModelRuntimeSession(
        predictor=predictor,
        metadata=metadata,
        postprocessor=postprocessor,
        session_info=AnomalyRuntimeSessionInfo(
            model_type=metadata.model_type,
            model_scale=metadata.model_scale,
            runtime_backend=backend,
            device_name=device_name,
            runtime_precision="fp32",
            decision_threshold=postprocessor.effective_image_threshold,
            pixel_threshold=postprocessor.effective_pixel_threshold,
            threshold_source=metadata.raw_calibration.threshold_source,
        ),
    )


def test_tiler_feather_blend_and_controlled_bounds() -> None:
    """验证羽化融合恒等恢复、接缝平滑过渡以及 16MP / 100MP 受控像素与切片上限策略。"""

    tiling = AnomalyTilingConfig(
        tile_size=SpatialSizeSchema(width=256, height=256),
        stride=SpatialSizeSchema(width=128, height=128),
        blend_mode="feather",
        image_score_aggregation="max",
    )
    processor = AnomalyTiledProcessor(tiling)
    input_spec = build_anomaly_model_input_spec(
        model_type="patchcore",
        spatial_size=SpatialSize(width=256, height=256),
    )

    # 1. 恒定响应图经羽化拼接应严格恒等（包括外边界与所有重叠区）
    dummy_img = np.full((380, 490, 3), 120, dtype=np.uint8)

    def _const_predictor(batch: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        b = batch.shape[0]
        return (
            np.full((b,), 2.5, dtype=np.float32),
            np.full((b, 1, 256, 256), 3.75, dtype=np.float32),
        )

    score, stitched = processor.predict_raw(
        dummy_img,
        predictor_fn=_const_predictor,
        input_spec=input_spec,
        tile_batch_size=4,
    )
    assert abs(score - 2.5) < 1e-6
    assert stitched.shape == (380, 490)
    assert float(np.max(np.abs(stitched - 3.75))) < 1e-5

    # 2. 验证羽化权重对称且无零权
    weight = build_feather_weight_2d(256, 256, 128, 128)
    assert weight.shape == (256, 256)
    assert float(np.min(weight)) >= 1e-3
    assert float(np.max(weight)) == pytest.approx(1.0)
    assert np.allclose(weight, weight[::-1, :], atol=1e-6)
    assert np.allclose(weight, weight[:, ::-1], atol=1e-6)

    # 3. 验证分辨率与总切片数边界：未启用 tiling 保持 16MP；启用 tiling 放开至受控 100MP 且总切片 <= 2048
    with pytest.raises(InvalidRequestError, match="16,777,216"):
        validate_anomaly_image_bounds(4096, 4097, tiling=None)
    with pytest.raises(InvalidRequestError, match="16,777,216"):
        require_anomaly_size(7680, 4320)

    # 8K（33.2MP）在启用 512x512 切片时允许通过
    tiling_8k = AnomalyTilingConfig(
        tile_size=SpatialSizeSchema(width=512, height=512),
        stride=SpatialSizeSchema(width=512, height=512),
    )
    plan_8k = validate_anomaly_image_bounds(7680, 4320, tiling=tiling_8k)
    assert plan_8k is not None
    assert plan_8k.total_tiles == 15 * 9
    require_anomaly_size(7680, 4320, allow_tiled_high_res=True)

    # 超过 100MP 被拒绝
    with pytest.raises(InvalidRequestError, match="100,000,000"):
        validate_anomaly_image_bounds(12000, 10000, tiling=tiling_8k)

    # 超过 2,048 个切片被拒绝
    tiny_tiling = AnomalyTilingConfig(
        tile_size=SpatialSizeSchema(width=128, height=128),
        stride=SpatialSizeSchema(width=64, height=64),
    )
    with pytest.raises(InvalidRequestError, match="2048|2,048"):
        validate_anomaly_image_bounds(7680, 4320, tiling=tiny_tiling)


def test_tiled_4k_micro_defect_beats_downsampling_and_4_backend_parity(
    tmp_path: Path,
) -> None:
    """在 4K（3840×2160）微瑕合成图上验证外部滑窗切片优于整图降采样，且多后端分数误差 <= 1e-3、灰度热图误差 <= 1e-2。"""

    data_root = tmp_path / "data_4k"
    tr0, _ = _make_4k_industrial_surface(10)
    tr1, _ = _make_4k_industrial_surface(11)
    val_ok0_arr, _ = _make_4k_industrial_surface(20)
    val_ok1_arr, _ = _make_4k_industrial_surface(22)
    val_defect0 = (2100, 1040, 2128, 1068)
    val_defect1 = (1520, 760, 1548, 788)
    val_ng0_arr, val_ng0_mask = _make_4k_industrial_surface(21, defect_box=val_defect0)
    val_ng1_arr, val_ng1_mask = _make_4k_industrial_surface(23, defect_box=val_defect1)
    test_ok_arr, _ = _make_4k_industrial_surface(30)
    test_defect = (1400, 900, 1428, 928)
    test_ng_arr, test_ng_mask = _make_4k_industrial_surface(31, defect_box=test_defect)

    tr0_p = _save_png(data_root / "train/ok_0.png", tr0)
    tr1_p = _save_png(data_root / "train/ok_1.png", tr1)
    val_ok0_p = _save_png(data_root / "val/ok_0.png", val_ok0_arr)
    val_ok1_p = _save_png(data_root / "val/ok_1.png", val_ok1_arr)
    val_ng0_p = _save_png(data_root / "val/ng_0.png", val_ng0_arr)
    val_mask0_p = _save_png(data_root / "val/ng_0_mask.png", val_ng0_mask)  # type: ignore[arg-type]
    val_ng1_p = _save_png(data_root / "val/ng_1.png", val_ng1_arr)
    val_mask1_p = _save_png(data_root / "val/ng_1_mask.png", val_ng1_mask)  # type: ignore[arg-type]
    test_ok_p = _save_png(data_root / "test/ok_0.png", test_ok_arr)
    test_ng_p = _save_png(data_root / "test/ng_0.png", test_ng_arr)
    test_mask_p = _save_png(data_root / "test/ng_0_mask.png", test_ng_mask)  # type: ignore[arg-type]

    bundle = AnomalyDatasetBundle(
        train=(
            AnomalySampleItem(sample_id="tr-0", split="train", image_path=tr0_p, label="normal"),
            AnomalySampleItem(sample_id="tr-1", split="train", image_path=tr1_p, label="normal"),
        ),
        val=(
            AnomalySampleItem(sample_id="val-ok-0", split="val", image_path=val_ok0_p, label="normal"),
            AnomalySampleItem(sample_id="val-ok-1", split="val", image_path=val_ok1_p, label="normal"),
            AnomalySampleItem(
                sample_id="val-ng-0",
                split="val",
                image_path=val_ng0_p,
                label="anomaly",
                defect="micro_scratch",
                mask_path=val_mask0_p,
            ),
            AnomalySampleItem(
                sample_id="val-ng-1",
                split="val",
                image_path=val_ng1_p,
                label="anomaly",
                defect="micro_scratch",
                mask_path=val_mask1_p,
            ),
        ),
        test=(
            AnomalySampleItem(sample_id="test-ok", split="test", image_path=test_ok_p, label="normal"),
            AnomalySampleItem(
                sample_id="test-ng",
                split="test",
                image_path=test_ng_p,
                label="anomaly",
                defect="micro_scratch",
                mask_path=test_mask_p,
            ),
        ),
    )

    tiling_cfg = AnomalyTilingConfig(
        tile_size=SpatialSizeSchema(width=512, height=512),
        stride=SpatialSizeSchema(width=384, height=384),
        blend_mode="feather",
        image_score_aggregation="max",
    )
    train_device = "cuda:0" if torch.cuda.is_available() else "cpu"

    # 1. 训练启用外部滑窗切片的 PatchCore（静态图仍为单切片 256×256）
    tiled_outcome = run_anomaly_training(
        dataset_bundle=bundle,
        config=AnomalyTrainingConfig(
            model_type="patchcore",
            model_scale="default",
            input_width=256,
            input_height=256,
            device=train_device,
            max_epochs=1,
            batch_size=8,
            seed=42,
            coreset_sampling_ratio=0.1,
            num_neighbors=3,
            tiling=tiling_cfg,
            max_tiles_per_train_image=20,
        ),
        output_dir=tmp_path / "tiled_out",
        pretrained_root=PRETRAINED_ROOT,
    )
    tiled_meta = read_anomaly_artifact_metadata(tiled_outcome.metadata_path)
    assert tiled_meta.tiling == tiling_cfg

    # 2. 训练对照整图降采样 PatchCore（tiling=None）
    whole_outcome = run_anomaly_training(
        dataset_bundle=bundle,
        config=AnomalyTrainingConfig(
            model_type="patchcore",
            model_scale="default",
            input_width=256,
            input_height=256,
            device=train_device,
            max_epochs=1,
            batch_size=2,
            seed=42,
            coreset_sampling_ratio=0.5,
            num_neighbors=3,
            tiling=None,
        ),
        output_dir=tmp_path / "whole_out",
        pretrained_root=PRETRAINED_ROOT,
    )
    whole_meta = read_anomaly_artifact_metadata(whole_outcome.metadata_path)
    assert whole_meta.tiling is None

    # 3. 导出 ONNX 校验：静态导出图输入固定为单切片 [1, 3, 256, 256]，不含任何滑窗算子
    onnx_path = tmp_path / "export/tiled_patchcore.onnx"
    export_anomaly_to_onnx(
        checkpoint_path=tiled_outcome.checkpoint_path,
        metadata_path=tiled_outcome.metadata_path,
        output_onnx_path=onnx_path,
        dynamic_batch=False,
    )
    onnx_model = onnx.load(str(onnx_path))
    in_dims = [dim.dim_value for dim in onnx_model.graph.input[0].type.tensor_type.shape.dim]
    assert in_dims == [1, 3, 256, 256]

    # 4. 校验 4K 微瑕检测能力：滑窗检出微瑕且像素定位与正负分数区分优于整图降采样
    pt_tiled = _make_session(
        backend="pytorch",
        artifact_path=tiled_outcome.checkpoint_path,
        metadata=tiled_meta,
        device_name="cpu",
    )
    pt_whole = _make_session(
        backend="pytorch",
        artifact_path=whole_outcome.checkpoint_path,
        metadata=whole_meta,
        device_name="cpu",
    )
    tiled_ok_res = pt_tiled.predict(AnomalyPredictionRequest(input_uri=str(test_ok_p)))
    tiled_ng_res = pt_tiled.predict(AnomalyPredictionRequest(input_uri=str(test_ng_p)))
    whole_ok_res = pt_whole.predict(AnomalyPredictionRequest(input_uri=str(test_ok_p)))
    whole_ng_res = pt_whole.predict(AnomalyPredictionRequest(input_uri=str(test_ng_p)))

    assert tiled_ng_res.is_anomalous is True
    assert tiled_ok_res.is_anomalous is False
    assert tiled_ng_res.image_width == 3840 and tiled_ng_res.image_height == 2160
    assert len(tiled_ng_res.defect_regions) >= 1

    # 验证检出缺陷框精确覆盖 4K 图中的 28×28 微瑕坐标
    x0, y0, x1, y1 = test_defect
    assert any(
        region["bbox_xyxy"][0] <= x1
        and region["bbox_xyxy"][2] >= x0
        and region["bbox_xyxy"][1] <= y1
        and region["bbox_xyxy"][3] >= y0
        for region in tiled_ng_res.defect_regions
    )
    # 对比微瑕正负分离度（或整图降采样漏检/低区分度）
    tiled_gap = tiled_ng_res.anomaly_score - tiled_ok_res.anomaly_score
    whole_gap = whole_ng_res.anomaly_score - whole_ok_res.anomaly_score
    assert tiled_gap > 0.3
    assert tiled_gap >= whole_gap

    # 5. 四后端（PyTorch / ONNX Runtime / OpenVINO / 可用时含 TensorRT FP32）分数误差 <= 1e-3，灰度热图误差 <= 1e-2
    def _decode_gray_norm(png_bytes: bytes | None) -> np.ndarray:
        assert png_bytes is not None
        from io import BytesIO

        with Image.open(BytesIO(png_bytes)) as img:
            return np.asarray(img, dtype=np.float32) / 255.0

    pt_map = _decode_gray_norm(tiled_ng_res.heatmap_png_bytes)

    ort_session = _make_session(
        backend="onnxruntime",
        artifact_path=onnx_path,
        metadata=tiled_meta,
        device_name="cpu",
    )
    ort_res = ort_session.predict(AnomalyPredictionRequest(input_uri=str(test_ng_p)))
    assert abs(ort_res.anomaly_score - tiled_ng_res.anomaly_score) <= 1e-3
    assert float(np.max(np.abs(_decode_gray_norm(ort_res.heatmap_png_bytes) - pt_map))) <= 1e-2

    if find_spec("openvino") is not None:
        ov_xml = tmp_path / "export/ov/tiled_patchcore.xml"
        export_anomaly_to_openvino_ir(
            checkpoint_path=tiled_outcome.checkpoint_path,
            metadata_path=tiled_outcome.metadata_path,
            output_xml_path=ov_xml,
            precision="fp32",
            dynamic_batch=False,
        )
        ov_session = _make_session(
            backend="openvino",
            artifact_path=ov_xml,
            metadata=tiled_meta,
            device_name="cpu",
        )
        ov_res = ov_session.predict(AnomalyPredictionRequest(input_uri=str(test_ng_p)))
        assert abs(ov_res.anomaly_score - tiled_ng_res.anomaly_score) <= 1e-3
        assert float(np.max(np.abs(_decode_gray_norm(ov_res.heatmap_png_bytes) - pt_map))) <= 1e-2

    # 只在缺少可选运行环境时省略 TRT，已安装环境的转换和推理错误必须暴露。
    if torch.cuda.is_available() and find_spec("tensorrt") is not None:
        trt_engine = tmp_path / "export/trt/tiled_patchcore.engine"
        export_anomaly_to_tensorrt_engine(
            checkpoint_path=tiled_outcome.checkpoint_path,
            metadata_path=tiled_outcome.metadata_path,
            output_engine_path=trt_engine,
            precision="fp32",
            dynamic_batch=False,
            workspace_gib=1,
        )
        trt_session = _make_session(
            backend="tensorrt",
            artifact_path=trt_engine,
            metadata=tiled_meta,
            device_name="cuda:0",
        )
        trt_res = trt_session.predict(AnomalyPredictionRequest(input_uri=str(test_ng_p)))
        assert abs(trt_res.anomaly_score - tiled_ng_res.anomaly_score) <= 1e-3
        assert float(np.max(np.abs(_decode_gray_norm(trt_res.heatmap_png_bytes) - pt_map))) <= 1e-2

    # 6. 验证评估器无缝兼容滑窗 checkpoint 与 metadata.json
    report, rows = evaluate_anomaly_checkpoint(
        checkpoint_path=tiled_outcome.checkpoint_path,
        metadata_path=tiled_outcome.metadata_path,
        samples=bundle.test,
        device="cpu",
    )
    assert report["sample_count"] == 2
    assert report["image_auroc"] == pytest.approx(1.0)
    assert rows[0]["is_anomalous"] is False
    assert rows[1]["is_anomalous"] is True


def test_tiled_training_parameter_schema_and_validation() -> None:
    """验证公开训练参数 schema 接受合法 tiling 配置并拒绝非法步长或与 center_crop 混用。"""

    valid = PatchcoreTrainingParameters.model_validate(
        {
            "tiling": {
                "enabled": True,
                "tile_width": 512,
                "tile_height": 512,
                "stride_width": 384,
                "stride_height": 384,
                "image_score_aggregation": "max",
            }
        }
    )
    exec_opts = valid.to_execution_options()
    assert exec_opts["tiling_enabled"] is True
    assert exec_opts["tiling_tile_width"] == 512
    assert exec_opts["tiling_stride_width"] == 384

    # 步长大于切片宽应被拒绝
    with pytest.raises(ValidationError):
        PatchcoreTrainingParameters.model_validate(
            {
                "tiling": {
                    "enabled": True,
                    "tile_width": 256,
                    "tile_height": 256,
                    "stride_width": 320,
                    "stride_height": 128,
                }
            }
        )

    # tiling 与 center_crop 同时启用应被拒绝
    with pytest.raises(ValidationError):
        PatchcoreTrainingParameters.model_validate(
            {
                "center_crop": {"width": 224, "height": 224},
                "tiling": {"enabled": True, "tile_width": 512, "tile_height": 512},
            }
        )
