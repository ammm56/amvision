"""验证高分辨率 PatchCore 的特征选择、微小缺陷保护和独立排名。"""

import warnings
from itertools import pairwise
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image


def test_score_gap_requires_both_classes_and_is_scale_invariant():
    """距离单位不能影响评分方式选择，小标定集不做选择。"""
    from backend.service.application.models.anomaly.trainer import _relative_score_gap

    labels = [0, 0, 0, 1, 1, 1]
    scores = [1, 2, 3, 4, 5, 6]
    assert _relative_score_gap(scores, labels) == pytest.approx(_relative_score_gap(
        [v / 100 for v in scores], labels,
    ))
    assert _relative_score_gap(scores[:-1], labels[:-1]) == -np.inf
    assert _relative_score_gap(scores[::-1], labels) < 0


def test_deprecated_parameter_warns_only_when_supplied():
    """建库时省略旧的 embeddings 不应告警，显式传入时仍提示。"""
    from backend.service.application.models.anomalib_core.utils import deprecate

    @deprecate(args={"embeddings": None}, since="2.1.0")
    def subsample(ratio, embeddings=None):
        return ratio, embeddings

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        assert subsample(0.1) == (0.1, None)
    with pytest.warns(DeprecationWarning, match="embeddings"):
        subsample(0.1, embeddings=None)


@pytest.mark.parametrize("metric", ["detail", "unit", "local_detail"])
def test_patchcore_image_metric_uses_matching_bank_and_full_heatmap(metric):
    """浅层检索和单位向量检索使用同空间特征，定位仍用多层特征。"""
    import torch
    from torch import nn

    from backend.service.application.models.anomalib_core.models.image.patchcore.torch_model import (
        PatchcoreModel,
    )

    class Features(nn.Module):
        """两路特征便于独立核对检索距离。"""

        out_dims = (2, 1)

        def forward(self, tensor):
            return {"layer2": tensor[:, :2], "layer3": tensor[:, 2:]}

    model = PatchcoreModel.__new__(PatchcoreModel)
    nn.Module.__init__(model)
    model.feature_extractor = Features()
    model.feature_pooler = nn.Identity()
    model.anomaly_map_generator = lambda scores, size: scores
    model.layers = ("layer2", "layer3")
    model.tiler = None
    model.num_neighbors = 1
    model.score_fraction = 0
    model.image_metric = metric
    model.memory_bank = torch.tensor([[3., 0., 4.], [0., 4., 3.]])
    model.eval()
    x = torch.tensor([[3., 0., 1.]])
    result = model(x.reshape(1, 3, 1, 1))
    transform = (lambda a: a[:, :2]) if metric != "unit" else nn.functional.normalize
    expected = torch.cdist(transform(x), transform(model.memory_bank)).min()
    assert result.pred_score.item() == pytest.approx(expected.item(), abs=1e-6)
    assert result.anomaly_map.item() == pytest.approx(3.)
    if metric == "local_detail":
        # 单点干扰和连续异常分别位于两张图片，平滑只作用于整图分。
        model.score_fraction = 0.0025
        batch = torch.tensor([3., 0., 4.]).view(1, 3, 1, 1).repeat(2, 1, 5, 5)
        batch[0, 0, 2, 2] += 3
        batch[1, 0] += 2
        result = model(batch)
        assert result.pred_score.tolist() == pytest.approx([1 / 3, 2.0])
        assert result.anomaly_map[0, 0, 2, 2].item() == pytest.approx(3.0)


def test_patchcore_fixed_scoring_contract():
    """确认固定整图评分经参数分组传递，拒绝未实现的类型。"""
    from pydantic import ValidationError

    from backend.service.api.rest.v1.routes.training_parameter_schemas import (
        PatchcoreModelParameters,
    )

    assert PatchcoreModelParameters().image_scoring == "auto"
    assert PatchcoreModelParameters().resize_mode == "linear"
    with pytest.raises(ValidationError):
        PatchcoreModelParameters(resize_mode="unknown")
    assert PatchcoreModelParameters(image_scoring="local_detail").model_dump()["image_scoring"] == "local_detail"
    with pytest.raises(ValidationError):
        PatchcoreModelParameters(image_scoring="invalid")


@pytest.mark.parametrize("neighbors", [1, 3])
def test_chunked_nearest_neighbors_keep_euclidean_scores(neighbors):
    """跨越分块边界时，延后开方仍应得到相同的欧氏距离与近邻编号。"""
    import torch
    from torch import nn

    from backend.service.application.models.anomalib_core.models.image.patchcore.torch_model import (
        DEFAULT_CHUNK_SIZE,
        PatchcoreModel,
    )

    model = PatchcoreModel.__new__(PatchcoreModel)
    nn.Module.__init__(model)
    generator = torch.Generator().manual_seed(72)
    model.memory_bank = torch.randn(8, 16, generator=generator)
    query = torch.randn(DEFAULT_CHUNK_SIZE + 5, 16, generator=generator)
    actual, indices = model.nearest_neighbors(query, neighbors)
    distances = model.euclidean_dist(query, model.memory_bank)
    expected, positions = distances.topk(neighbors, dim=1, largest=False)
    torch.testing.assert_close(actual, expected.squeeze(1))
    torch.testing.assert_close(indices, positions.squeeze(1))


def test_mixed_defect_sizes_keep_peak(tmp_path):
    """多数大面积缺陷不能淹没独立标定集中的小缺陷。"""
    from backend.service.application.models.anomaly.trainer import (
        _patchcore_score_fraction,
    )

    samples = []
    for i, count in enumerate((40, 1200, 1400, 5000)):
        mask = np.zeros((100, 100), dtype=np.uint8)
        mask.flat[:count] = 255
        path = tmp_path / f"{i}.png"
        Image.fromarray(mask).save(path)
        samples.append(SimpleNamespace(mask_path=path, is_anomaly=True))
    assert _patchcore_score_fraction(tuple(samples)) == 0
    assert _patchcore_score_fraction(tuple(samples[1:])) == 0.02


def test_projected_coreset_matches_direct_distances():
    """相同随机起点下，用直接欧氏距离核对大矩阵选点顺序。"""
    import torch

    from backend.service.application.models.anomalib_core.models.components import (
        KCenterGreedy,
    )

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(32)
        sampler = KCenterGreedy(torch.randn(8192, 12), sampling_ratio=8 / 8192)
        updates = []
        selected = sampler.select_coreset_idxs(progress=lambda n, total: updates.append((n, total)))
        assert updates == [(count, 8) for count in range(2, 9)]
        features = sampler.features
        distance = torch.full((len(features),), torch.inf)
        for current, following in pairwise(selected):
            distance = torch.minimum(distance, torch.linalg.vector_norm(features - features[current], dim=1))
            distance[current] = -torch.inf
            assert int(distance.argmax()) == following


def test_patchcore_resize_contract_preserves_old_models_and_matches_float_resize():
    """同一 RGB 图按模型契约走原始或浮点缩放，转换后反序列化不改变结果。"""
    import cv2
    import torch
    from torchvision.transforms import v2

    from backend.service.application.models.anomaly.postprocessor import (
        preprocess_image_rgb,
    )
    from backend.service.domain.models.model_input_spec import (
        ModelInputSpec,
        SpatialSize,
        build_anomaly_model_input_spec,
    )

    rgb = np.random.default_rng(9).integers(0, 256, size=(298, 519, 3), dtype=np.uint8)
    size = SpatialSize(width=256, height=128)
    legacy = build_anomaly_model_input_spec(model_type="patchcore", spatial_size=size)
    current = build_anomaly_model_input_spec(model_type="patchcore", spatial_size=size, resize_mode="antialias")
    assert legacy.preprocess_contract_version == 1 and current.preprocess_contract_version == 2
    mean, std = [0.485, 0.456, 0.406], [0.229, 0.224, 0.225]
    transform = v2.Compose([
        v2.ToImage(), v2.ToDtype(torch.float32, scale=True),
        v2.Resize((128, 256), antialias=True), v2.Normalize(mean, std),
    ])
    actual = preprocess_image_rgb(rgb, ModelInputSpec.from_payload(current.to_payload()))
    np.testing.assert_allclose(actual, transform(rgb).numpy(), atol=1e-6, rtol=0)
    cropped = build_anomaly_model_input_spec(
        model_type="patchcore", spatial_size=SpatialSize(width=128, height=64),
        center_crop=True, resize_mode="antialias",
    )
    crop = SimpleNamespace(resize_size=size, crop_size=cropped.spatial_size)
    np.testing.assert_array_equal(preprocess_image_rgb(rgb, cropped, crop), actual[:, 32:96, 64:192])
    expected = (cv2.resize(rgb, (256, 128)) / 255.0 - mean) / std
    np.testing.assert_allclose(preprocess_image_rgb(rgb, legacy), expected.transpose(2, 0, 1), atol=1e-6)
    with pytest.raises(ValueError):
        ModelInputSpec.from_payload({**current.to_payload(), "postprocess_contract": "other"})


def test_efficient_ad_resize_contract_preserves_intensity_and_old_checkpoints():
    """可选浮点抗锯齿或原始字节缩放，均不重复执行 ImageNet 归一化。"""
    import cv2
    import torch
    from torchvision.transforms import v2

    from backend.service.api.rest.v1.routes.training_parameter_schemas import (
        EfficientAdTrainingParameters,
    )
    from backend.service.application.models.anomaly.postprocessor import (
        preprocess_image_rgb,
    )
    from backend.service.application.models.anomaly.trainer import (
        AnomalyTrainingConfig,
        resolve_anomaly_input_contract,
    )
    from backend.service.domain.models.model_input_spec import ModelInputSpec

    rgb = np.random.default_rng(29).integers(0, 256, size=(533, 677, 3), dtype=np.uint8)
    args = {"model_type": "efficient-ad", "model_scale": "small", "input_width": 512, "input_height": 512}
    for mode in ("antialias", "linear"):
        params = EfficientAdTrainingParameters.model_validate({"model": {"resize_mode": mode}})
        assert params.to_execution_options()["resize_mode"] == mode
        spec, _ = resolve_anomaly_input_contract(AnomalyTrainingConfig(**args, resize_mode=mode))
        assert spec.normalization == "zero-to-one"
        actual = preprocess_image_rgb(rgb, ModelInputSpec.from_payload(spec.to_payload()))
        if mode == "antialias":
            expected = v2.Compose([v2.ToImage(), v2.ToDtype(torch.float32, scale=True),
                                   v2.Resize((512, 512), antialias=True)])(rgb).numpy()
        else:
            assert EfficientAdTrainingParameters().to_execution_options()["resize_mode"] == mode
            assert resolve_anomaly_input_contract(AnomalyTrainingConfig(**args))[0] == spec
            expected = cv2.resize(rgb, (512, 512)).transpose(2, 0, 1) / 255
        np.testing.assert_allclose(actual, expected, atol=1e-6, rtol=0)


def test_response_diagnostics_do_not_publish_suppressed_regions(tmp_path):
    """正常留出上界可追溯。整图漏检时仍能单独核查过阈区域和峰值。"""
    from backend.service.application.models.anomaly.dataset_loader import (
        AnomalySampleItem,
    )
    from backend.service.application.models.anomaly.evaluator import (
        evaluate_anomaly_samples,
    )
    from backend.service.application.models.anomaly.postprocessor import (
        calibrate_anomaly_outputs,
        summarize_calibration,
    )

    scores = [1.0, 2.0]
    labels = [0, 0]
    calibration = calibrate_anomaly_outputs(
        raw_scores=scores, raw_maps=[np.zeros((8, 8)), np.ones((8, 8))], labels=labels,
        conditional_localization=True,
    )
    assert summarize_calibration(scores, labels, calibration)["normal_upper_bound"]
    metadata = SimpleNamespace(
        raw_calibration=calibration, model_type="patchcore", model_scale="default",
        training_mode="unsupervised", to_model_input_spec=lambda: SimpleNamespace(preprocess="resize"),
        active_thresholds=SimpleNamespace(image_threshold=.5, pixel_threshold=.5, model_dump=lambda **_: {}),
        postprocess_defaults=SimpleNamespace(min_region_area_pixels=1, max_regions=10),
    )
    image, mask = tmp_path / "part.png", tmp_path / "mask.png"
    Image.new("RGB", (8, 8)).save(image)
    response = np.zeros((8, 8), dtype=np.float32)
    response[2:6, 2:6] = 3
    Image.fromarray((response > 0).astype(np.uint8) * 255).save(mask)
    report, rows = evaluate_anomaly_samples(
        samples=(AnomalySampleItem("1", "test", image, "anomaly", mask_path=mask),
                 AnomalySampleItem("2", "test", image, "normal")),
        metadata=metadata, predictor=lambda _: (1.5, response),
    )
    assert rows[0]["error_type"] == "FN" and rows[0]["response_suppressed"]
    assert rows[0]["response_pixels"] == 16 and rows[0]["response_iou"] == 1
    assert rows[0]["peak_in_truth"] and rows[0]["region_count"] == 0
    assert rows[1]["response_iou"] is None and rows[1]["peak_in_truth"] is None
    assert rows[0]["pixel_counts"] == {"tp": 0, "fp": 0, "fn": 16}
    assert report["pixel_counts"] == rows[0]["pixel_counts"]
    assert report["mask_overlap"] == {"hits": 0, "total": 1}
    assert report["pixel_recall"] == report["per_defect_metrics"][0]["pixel_f1"] == 0
    assert report["pixel_precision"] is None

    # 缺失或空白的异常标注不能把全部预测区域记成误报。正常图仍统计误报。
    blank = tmp_path / "empty.png"
    Image.new("L", (8, 8)).save(blank)
    report, rows = evaluate_anomaly_samples(
        samples=(AnomalySampleItem("1", "test", image, "anomaly", mask_path=mask),
                 AnomalySampleItem("2", "test", image, "normal"),
                 AnomalySampleItem("3", "test", image, "anomaly", mask_path=blank),
                 AnomalySampleItem("4", "test", image, "anomaly")),
        metadata=metadata, predictor=lambda _: (3.0, response),
    )
    assert rows[2]["pixel_counts"] is rows[3]["pixel_counts"] is None
    assert report["pixel_counts"] == {"tp": 16, "fp": 16, "fn": 0}
    assert report["mask_overlap"] == {"hits": 1, "total": 1}
    assert report["per_defect_metrics"][0]["mask_overlap"] == report["mask_overlap"]
    assert report["pixel_precision"] == 0.5 and report["pixel_recall"] == 1
    assert report["pixel_f1"] == pytest.approx(2 / 3)
    assert report["per_defect_metrics"][0]["pixel_f1"] == 1


def test_image_ranking_preserves_raw_tails(tmp_path):
    """归一化均饱和为 1 时仍能区分原始排序，工作点继续报告误报。"""
    from backend.service.application.models.anomaly.dataset_loader import (
        AnomalySampleItem,
    )
    from backend.service.application.models.anomaly.evaluator import (
        evaluate_anomaly_samples,
    )
    from backend.service.application.models.anomaly.postprocessor import (
        calibrate_anomaly_outputs,
    )

    calibration = calibrate_anomaly_outputs(
        raw_scores=[1, 2], raw_maps=[np.zeros((8, 8)), np.ones((8, 8))], labels=[0, 1],
    )
    metadata = SimpleNamespace(
        raw_calibration=calibration, model_type="patchcore", model_scale="default",
        training_mode="unsupervised", to_model_input_spec=lambda: SimpleNamespace(preprocess="resize"),
        active_thresholds=SimpleNamespace(image_threshold=.5, pixel_threshold=.5, model_dump=lambda **_: {}),
        postprocess_defaults=SimpleNamespace(min_region_area_pixels=1, max_regions=10),
    )
    samples = []
    for index, label in enumerate(("normal", "anomaly")):
        path = tmp_path / f"{index}.png"
        Image.new("RGB", (8, 8), (index, 0, 0)).save(path)
        samples.append(AnomalySampleItem(str(index), "test", path, label))
    report, rows = evaluate_anomaly_samples(
        samples=tuple(samples), metadata=metadata,
        predictor=lambda image: (4 + int(image[0, 0, 0]), np.zeros((8, 8), dtype=np.float32)),
    )
    assert [row["score"] for row in rows] == [1, 1]
    assert report["image_auroc"] == report["image_aupr"] == 1
    assert report["per_defect_metrics"][0]["image_auroc"] == 1
    assert report["per_category_metrics"][0]["image_auroc"] == 1
    assert report["confusion_matrix"]["fp"] == 1


def test_background_support_requires_stable_connected_exterior():
    """内部平坦区域、全幅空白、移动工件和不足三张图都不能当成固定背景。"""
    import torch

    from backend.service.application.models.anomaly.trainer import (
        _background_votes,
        _spatial_weight,
    )

    images = torch.zeros(3, 3, 160, 160)
    images[:, :, 40:120, 40:120] = 1
    images[:, :, 64:96, 64:96] = 0
    votes = _background_votes(images)
    assert votes[0, 0] == 3 and votes[10, 10] == 0
    weight = _spatial_weight(votes, 3)
    assert weight.min() == 0.5 and weight[0, 0, 10, 10] == 1
    assert _spatial_weight(votes, 2).min() == 1
    images[0, :, :48, :48] = 1
    assert _spatial_weight(_background_votes(images), 3)[0, 0, 0, 0] == 1
    assert not _background_votes(torch.zeros_like(images)).any()


def test_spatial_patchcore_uses_training_reference_for_each_batch_item():
    """固定正常响应与背景权重同时影响局部细节分和多层定位，批次内互不影响。"""
    import torch
    from torch import nn

    from backend.service.application.models.anomalib_core.models.image.patchcore.torch_model import (
        PatchcoreModel,
    )

    class Features(nn.Module):
        """单层恒等特征使近邻距离可以直接手算。"""

        out_dims = (1,)

        def forward(self, x):
            return {"layer2": x}

    model = PatchcoreModel.__new__(PatchcoreModel)
    nn.Module.__init__(model)
    model.feature_extractor = Features()
    model.feature_pooler = nn.Identity()
    model.anomaly_map_generator = lambda scores, size: scores
    model.layers = ("layer2",)
    model.tiler = None
    model.num_neighbors = 1
    model.score_fraction = 0
    model.image_metric = "local_detail"
    model.memory_bank = torch.zeros(2, 1)
    model.area_gain = 0.0
    model.relative_detail = False
    model.spatial_weight = torch.tensor([[[[0.5, 1.]], [[2., 3.]]]])
    model.eval()
    result = model(torch.tensor([[[[6., 4.]]], [[[2., 1.]]]]))
    assert result.anomaly_map.flatten().tolist() == pytest.approx([2., 1., 0., 0.])
    assert result.pred_score.tolist() == pytest.approx([5., 1.])


def test_patchcore_area_channel_separates_continuous_response_from_spike():
    """同峰值的孤立亮点和大片连续响应在不同批次中独立计算。"""
    import torch

    from backend.service.application.models.anomalib_core.models.image.patchcore.torch_model import (
        PatchcoreModel,
    )

    maps = torch.zeros(3, 1, 128, 160)
    maps[0, 0, 16, 16] = 1
    maps[1, 0, 16:48, 16:48] = 1
    assert PatchcoreModel.area_response(maps).tolist() == pytest.approx([1 / 1024, 1, 0])
