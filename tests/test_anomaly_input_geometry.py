"""异常模型输入、切片及转换校准一致性回归。"""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image

from backend.service.application.models.anomaly import (
    artifact_metadata,
    conversion_task_service,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyTilingConfig,
    SpatialSizeSchema,
)
from backend.service.application.models.anomaly.postprocessor import (
    preprocess_image_rgb,
)
from backend.service.application.runtime.anomaly.tiling import predict_tiled_image_raw
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_MODEL_TYPES,
    get_anomaly_model_spec,
    resolve_anomaly_pretrained_asset,
    validate_anomaly_spatial_size,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
)


@pytest.mark.parametrize("model_type", ANOMALY_MODEL_TYPES)
def test_training_presets(model_type):
    """所有模型规格的默认值、预设与提交校验一致。"""
    spec = get_anomaly_model_spec(model_type)
    for scale in spec.supported_scales:
        asset = resolve_anomaly_pretrained_asset(model_type=model_type, model_scale=scale)
        uses_14 = model_type in ("dinomaly", "inp-former") or (
            model_type == "foundad" and scale != "dinov3-base"
        )
        default = 518 if uses_14 else 768 if model_type == "anomalyvfm" else 512
        assert asset.default_spatial_size.hw == (default, default)
        for size in ((392, 518, 784, 1036) if uses_14 else (256, 512, 768, 1024)):
            validate_anomaly_spatial_size(
                model_type=model_type, model_scale=scale,
                spatial_size=SpatialSize(width=size, height=size),
            )


def test_int8_tile_geometry(tmp_path, monkeypatch):
    """校准与训练采用同样的原图窗口、边界复制、单片缩放和归一化。"""
    rgb = np.random.default_rng(1).integers(0, 256, (48, 144, 3), dtype=np.uint8)
    path = tmp_path / "normal.png"
    Image.fromarray(rgb).save(path)
    spec = build_anomaly_model_input_spec(
        model_type="patchcore", spatial_size=SpatialSize(width=128, height=96), center_crop=False,
    )
    metadata = SimpleNamespace(
        center_crop=None, to_model_input_spec=lambda: spec,
        tiling=AnomalyTilingConfig(
            tile_size=SpatialSizeSchema(width=96, height=64),
            stride=SpatialSizeSchema(width=48, height=48),
        ),
    )
    monkeypatch.setattr(artifact_metadata, "read_anomaly_artifact_metadata", lambda _: metadata)
    monkeypatch.setattr(conversion_task_service, "SqlAlchemyUnitOfWork", Mock())
    service = Mock()
    service._int8_training_images.return_value = [path]
    load = conversion_task_service.SqlAlchemyAnomalyConversionTaskService._load_int8_calibration_batches
    batches = load(service, project_id="p", source_model_version_id="m", metadata_path=path, max_samples=2)
    assert len(batches) == 2
    for x, batch in zip((0, 48), batches, strict=True):
        tile = np.pad(rgb[:, x:x + 96], ((0, 16), (0, 0), (0, 0)), mode="edge")
        np.testing.assert_array_equal(batch[0], preprocess_image_rgb(tile, spec, None))


@pytest.mark.parametrize(("size", "peak"), [(256, 8), (512, 2), (768, 1)])
def test_tile_batch_budget(size, peak):
    """大尺寸自动收紧切片批量，融合热图保留原图尺寸。"""
    calls = []

    def predict(batch):
        calls.append(len(batch))
        return np.ones(len(batch)), np.ones((len(batch), 1, 8, 8), dtype=np.float32)

    spec = build_anomaly_model_input_spec(
        model_type="patchcore", spatial_size=SpatialSize(width=size, height=size), center_crop=False,
    )
    _, heatmap = predict_tiled_image_raw(
        np.zeros((80, 210, 3), dtype=np.uint8), predictor_fn=predict, input_spec=spec,
        tiling=AnomalyTilingConfig(
            tile_size=SpatialSizeSchema(width=64, height=64),
            stride=SpatialSizeSchema(width=48, height=48),
        ),
    )
    assert max(calls) == peak
    assert heatmap.shape == (80, 210)
    np.testing.assert_allclose(heatmap, 1.0)
