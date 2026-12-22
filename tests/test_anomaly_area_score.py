"""PatchCore 区域评分和按整图判定定位的回归验证。"""

import numpy as np
import pytest

from backend.service.application.models.anomaly.postprocessor import (
    _local_contrast,
    calibrate_anomaly_outputs,
)


def test_contrast_does_not_amplify_flat_images():
    """常量图和数值噪声不生成伪缺陷。"""
    response = np.full((12, 12), 32, dtype=np.float32)
    response[0, 0] += 1e-5
    assert not _local_contrast(response).any()


def test_conditional_calibration_keeps_normal_quantile_without_masks():
    """不带缺陷标注时不凭空推断相对定位参数。"""
    result = calibrate_anomaly_outputs(
        raw_scores=[1, 2], raw_maps=[np.ones((8, 8)), np.full((8, 8), 2)],
        labels=[0, 0], conditional_localization=True,
    )
    assert result.threshold_source == "normal_quantile_fallback"
    assert result.contrast_threshold is None
    assert result.localization == "conditional"


def test_relative_location_uses_validation_masks():
    """弱响应与强响应都在同一位置时，图内对比度应优于统一绝对阈值。"""
    mask = np.eye(8, dtype=np.uint8)
    result = calibrate_anomaly_outputs(
        raw_scores=[0, 5, 10], raw_maps=[mask * 0, mask * 2, mask * 10 + 3],
        pixel_masks=[None, mask, mask], labels=[0, 1, 1], conditional_localization=True,
    )
    assert result.localization == "conditional-contrast"
    assert result.raw_pixel_threshold == pytest.approx(0.5)


def test_patchcore_area_score_is_per_image():
    """固定峰值时，连续响应应高于孤立响应，且批次之间互不干扰。"""
    from types import SimpleNamespace

    import torch

    from backend.service.application.models.anomalib_core.models.image.patchcore.torch_model import (
        PatchcoreModel,
    )

    patches = torch.zeros((2, 100))
    patches[:, 0] = 8
    patches[1, 1] = 6
    options = SimpleNamespace(num_neighbors=1, score_fraction=0.02)
    scores = PatchcoreModel.compute_anomaly_score(options, patches, None, None)
    assert scores.tolist() == [4, 7]
    options.score_fraction = 0
    assert PatchcoreModel.compute_anomaly_score(options, patches, None, None).tolist() == [8, 8]



@pytest.mark.parametrize("area, expected", [(0, 0), (40, 0), (50, .0025), (200, .01), (900, .02)])
def test_area_calibration_uses_mask_scale(tmp_path, area, expected):
    """微小目标保留峰值，大目标按面积分档，空掩膜不参与拟合。"""
    from types import SimpleNamespace

    from PIL import Image

    from backend.service.application.models.anomaly.trainer import (
        _patchcore_score_fraction,
    )

    data = np.zeros((100, 100), dtype=np.uint8)
    data.ravel()[:area] = 255
    path = tmp_path / "mask.png"
    Image.fromarray(data).save(path)
    sample = SimpleNamespace(mask_path=path, is_anomaly=True)
    assert _patchcore_score_fraction((sample,)) == expected
    sample.is_anomaly = False
    assert _patchcore_score_fraction((sample,)) == 0


def test_conditional_location_preserves_explicit_pixel_threshold():
    """仅整图阳性且默认绝对定位为空时采用验证集支持的弱响应定位。"""
    from types import SimpleNamespace

    from backend.service.application.models.anomaly.postprocessor import (
        AnomalyPostProcessor,
    )

    calibration = SimpleNamespace(
        image_min=0, image_max=10, raw_image_threshold=5,
        pixel_min=0, pixel_max=10, raw_pixel_threshold=8,
        localization="conditional", contrast_threshold=0.5,
    )
    metadata = SimpleNamespace(
        raw_calibration=calibration,
        to_model_input_spec=lambda: SimpleNamespace(preprocess="resize"),
        active_thresholds=SimpleNamespace(image_threshold=0.5, pixel_threshold=0.5),
        postprocess_defaults=SimpleNamespace(min_region_area_pixels=1, max_regions=10),
    )
    weak = np.zeros((10, 10), dtype=np.float32)
    weak[2:7, 2:7] = 6
    def predict(score, image, threshold=None):
        return AnomalyPostProcessor(metadata, pixel_threshold_override=threshold).postprocess(
            raw_score=score, raw_map=image, original_height=10, original_width=10
        )

    assert np.count_nonzero(predict(6, weak).binary_mask_orig) == 25
    assert not predict(6, weak, 0.7).defect_regions
    assert not predict(6, weak * 0).defect_regions
    normal = predict(4, weak * 2)
    assert not normal.binary_mask_orig.any()
    assert normal.pixel_norm_orig.max() > .5


def test_spatial_calibration_uses_typical_normal_peaks_without_test_masks():
    """正常图各自只有一个高响应时，不能把高响应和所有背景像素混合后直接截断。"""
    maps = np.zeros((3, 32, 32), dtype=np.float32)
    maps[:, 1, 1] = [2., 3., 40.]
    cal = calibrate_anomaly_outputs(
        raw_scores=[1., 2., 3.], raw_maps=list(maps), labels=[0, 0, 0],
        conditional_localization=True, spatial_support=True,
    )
    assert cal.raw_pixel_threshold == pytest.approx(3.0)
