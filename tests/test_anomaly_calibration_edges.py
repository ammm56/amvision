"""异常检测标定、评估与导出边界回归，不依赖预训练权重。"""

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly import (
    evaluator,
    exporter,
    postprocessor,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyArtifactMetadata,
    AnomalyRawCalibration,
    write_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.dataset_loader import (
    AnomalyDatasetBundle,
    AnomalySampleItem,
    inspect_anomaly_training_dataset,
    load_anomaly_samples_from_export_manifest,
)
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
    calibrate_anomaly_outputs,
    summarize_calibration,
)
from backend.service.domain.models.model_input_spec import (
    SpatialSize,
    build_anomaly_model_input_spec,
)


def test_shared_calibration_diagnostics(tmp_path: Path) -> None:
    """训练与重新标定保留正常样本追溯、缩放方式和全部误报提示。"""
    from backend.service.application.models.anomaly.trainer import (
        calibration_diagnostics,
    )

    spec = build_anomaly_model_input_spec(
        model_type="efficient-ad", spatial_size=SpatialSize(width=512, height=512), resize_mode="antialias",
    )
    samples = tuple(AnomalySampleItem(str(i), "val", tmp_path / f"{i}.png", "normal") for i in range(3))
    scores = [1.0, 3.0, 2.0]
    calibration = calibrate_anomaly_outputs(
        raw_scores=scores, raw_maps=[np.ones((2, 2)) for _ in scores], labels=[0, 0, 0],
    )
    summary, _ = calibration_diagnostics(scores, [0, 0, 0], calibration, samples, "efficient-ad", spec)
    assert summary["resize_mode"] == "antialias"
    assert (summary["normal_max_sample_id"], summary["normal_max_file"], summary["normal_second_max"]) == (
        "1", "1.png", 2.0,
    )
    calibration = calibrate_anomaly_outputs(
        raw_scores=scores, raw_maps=[np.ones((2, 2)) for _ in scores], labels=[1, 0, 0],
    )
    _, warnings = calibration_diagnostics(scores, [1, 0, 0], calibration, samples, "efficient-ad", spec)
    assert any("正常图全部判为异常" in warning for warning in warnings)


def _metadata(calibration: AnomalyRawCalibration) -> AnomalyArtifactMetadata:
    """将测试标定参数封装为默认阈值的模型制品。"""

    spec = build_anomaly_model_input_spec(model_type="patchcore", spatial_size=SpatialSize(width=64, height=64))
    return AnomalyArtifactMetadata(
        model_type="patchcore",
        model_scale="default",
        training_mode="unsupervised",
        input_spec=spec.to_payload(),
        raw_calibration=calibration,
    )


@pytest.mark.parametrize("value", [0.0, 1.0, 123.0])
def test_constant_normal_calibration_does_not_flag_its_own_sample(value: float) -> None:
    """单样本和恒定热图在默认阈值下应仍判为正常。"""

    raw_map = np.full((4, 4), value, dtype=np.float32)
    calibration = calibrate_anomaly_outputs(raw_scores=[value], raw_maps=[raw_map], labels=[0])
    processor = AnomalyPostProcessor(_metadata(calibration))
    prediction = processor.postprocess(raw_score=value, raw_map=raw_map, original_height=4, original_width=4)
    assert not prediction.is_anomalous
    assert not prediction.binary_mask_orig.any()
    assert processor.normalize_score(value + 0.01) > 0.5


def test_unmasked_defect_does_not_round_normal_pixels_up_to_threshold() -> None:
    """未标注缺陷可扩展归一化范围，正常背景在 float32 下仍应低于判定阈值。"""

    background = np.zeros((4, 4), dtype=np.float32)
    defect = np.full((4, 4), 100, dtype=np.float32)
    calibration = calibrate_anomaly_outputs(raw_scores=[0, 1], raw_maps=[background, defect], labels=[0, 1])
    processor = AnomalyPostProcessor(_metadata(calibration))
    assert np.all(processor.normalize_map(background) < 0.5)
    assert np.all(processor.normalize_map(defect) >= 0.5)


def test_train_split_preserves_the_official_test_set(tmp_path: Path) -> None:
    """即使提供 test，显式切分仍只能在正常训练图上标定。"""
    from backend.service.application.models.anomaly.dataset_loader import (
        load_anomaly_samples_from_mvtec_directory,
    )

    for split, count in (("train", 6), ("test", 2)):
        folder = tmp_path / split / "good"
        folder.mkdir(parents=True)
        for i in range(count):
            Image.new("RGB", (16, 16), (i, 0, 0)).save(folder / f"{i}.png")
    bundle = load_anomaly_samples_from_mvtec_directory(tmp_path)
    preflight = inspect_anomaly_training_dataset(
        bundle, model_type="patchcore", val_fallback_strategy="train_split",
    )
    assert preflight.validation_split_used == "train_split"
    assert len(preflight.train_samples) + len(preflight.val_samples) == 6
    assert all(sample.split == "train" for sample in preflight.val_samples)
    assert any("未使用 test" in message for message in preflight.warnings)


def test_small_normal_sample_does_not_force_a_false_alarm() -> None:
    """九张独立正常图的 99% 分位数不应固定误报其中一张。"""
    scores = np.arange(1, 10, dtype=np.float32)
    calibration = calibrate_anomaly_outputs(
        raw_scores=scores, raw_maps=[np.zeros((16, 16))] * 9, labels=[0] * 9,
    )
    assert 9 < calibration.raw_image_threshold < 9.001
    assert summarize_calibration(scores, [0] * 9, calibration)["false_positives"] == 0


def test_patchcore_benchmark_keeps_artifact_scoring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """复核制品应沿用训练时的近邻数和标定，固定评分对照不输出业务判定。"""
    from types import SimpleNamespace

    import torch

    from scripts import benchmark_patchcore_mvtec as bench

    class Model(torch.nn.Module):
        """用不同分数验证实际判定与固定评分分支相互独立。"""

        num_neighbors = 9
        memory_bank = torch.zeros(10, 1)
        area_gain = 0.5
        relative_detail = False

        def forward(self, batch):
            """模拟同一特征库在不同评分模式下的输出。"""
            value = float(self.num_neighbors)
            return SimpleNamespace(pred_score=torch.tensor([value]), anomaly_map=torch.full((1, 1, 64, 64), value))

    for folder in ("test/good", "test/crack", "ground_truth/crack"):
        path = tmp_path / folder
        path.mkdir(parents=True)
        Image.new("RGB", (64, 64), "white").save(path / ("0_mask.png" if folder.startswith("ground") else "0.png"))
    calibration = calibrate_anomaly_outputs(raw_scores=[3.0], raw_maps=[np.ones((64, 64))], labels=[0])
    write_anomaly_artifact_metadata(tmp_path / "metadata.json", _metadata(calibration))
    monkeypatch.setattr(bench, "load_anomaly_torch_checkpoint", lambda *args, **kwargs: (Model(), None))
    report = bench.benchmark(tmp_path, tmp_path, "cpu", "artifact")
    assert report["num_neighbors"] == 9 and report["area_gain"] == 0.5
    assert report["confusion"] == {"TP": 1, "TN": 0, "FP": 1, "FN": 0}
    assert {row["outcome"] for row in report["samples"]} == {"TP", "FP"}
    json.dumps(report, allow_nan=False)
    fixed = bench.benchmark(tmp_path, tmp_path, "cpu", "peak")
    assert fixed["num_neighbors"] == 1 and fixed["area_gain"] == 0
    assert "confusion" not in fixed


def test_anomaly_only_split_cannot_define_normal_quantiles(tmp_path: Path) -> None:
    """缺少正常标定样本时训练预检和直接标定都应拒绝，零样本默认模式除外。"""

    bundle = AnomalyDatasetBundle(
        train=(AnomalySampleItem("ok", "train", tmp_path / "ok.png", "normal"),),
        val=(AnomalySampleItem("ng", "val", tmp_path / "ng.png", "anomaly"),),
        test=(),
    )
    with pytest.raises(InvalidRequestError, match="正常样本"):
        inspect_anomaly_training_dataset(bundle, model_type="patchcore", training_mode="unsupervised")
    with pytest.raises(ValueError, match="正常样本"):
        calibrate_anomaly_outputs(raw_scores=[1.0], raw_maps=[np.ones((2, 2))], labels=[1])
    preflight = inspect_anomaly_training_dataset(
        bundle, model_type="anomalyvfm", training_mode="unsupervised", calibration_mode="sigmoid_default"
    )
    assert preflight.validation_split_used == "zero_shot_default"


def test_pixel_calibration_preserves_single_defect(monkeypatch: pytest.MonkeyPatch) -> None:
    """放在固定采样步长之外的单个正像素仍参与 F1 标定。"""

    monkeypatch.setattr(postprocessor, "_MAX_PIXEL_CALIBRATION_SAMPLES", 8)
    mask = np.zeros((4, 4), dtype=np.uint8)
    mask[1, 1] = 1
    calibration = calibrate_anomaly_outputs(
        raw_scores=[0.0, 1.0],
        raw_maps=[np.zeros_like(mask), mask],
        labels=[0, 1],
        pixel_masks=[None, mask],
    )
    assert calibration.raw_pixel_threshold == 0.5
    processor = AnomalyPostProcessor(_metadata(calibration))
    np.testing.assert_array_equal(processor.normalize_map(mask) >= 0.5, mask > 0)


def test_empty_anomaly_mask_does_not_supervise_background() -> None:
    """缩放后消失的细小缺陷与缺少掩膜等价，整图仍参与标定。"""
    normal = np.zeros((2, 2), np.float32)
    defect = np.array([[1, 3], [0, 0]], np.float32)
    # 最后一张异常图的高响应不应被当作四个负例。
    kwargs = {"raw_scores": [0, 1, 2], "labels": [0, 1, 1], "raw_maps": [normal, defect, normal + 2]}
    absent = calibrate_anomaly_outputs(**kwargs, pixel_masks=[None, defect, None])
    assert calibrate_anomaly_outputs(**kwargs, pixel_masks=[None, defect, normal]) == absent


def test_f1_calibration_preserves_decision_across_backend_roundoff() -> None:
    """标定样本在不同推理后端漂移几个 float32 单位后仍保持原判定。"""

    scores = [16.0, 20.0, 68.70327758789062, 74.0]
    calibration = calibrate_anomaly_outputs(
        raw_scores=scores, raw_maps=[np.full((2, 2), s) for s in scores], labels=[0, 0, 1, 1]
    )
    processor = AnomalyPostProcessor(_metadata(calibration))
    assert calibration.raw_image_threshold == (scores[1] + scores[2]) / 2
    assert processor.normalize_score(20.0001) < 0.5
    assert processor.normalize_score(68.70325469970703) > 0.5
    assert postprocessor.separating_threshold(None, 0.0) == 0.0
    assert postprocessor.separating_threshold(np.nextafter(0.5, 0.0), 0.5) == 0.5


def test_recall_point_respects_nearest_negative_and_tied_scores() -> None:
    """取工作点不能越过最靠近边界的正常图，或将同分的异常图拆开。"""

    points = evaluator._compute_operating_points(np.array([0, 0, 1, 1]), np.array([0.1, 0.49, 0.5, 0.5]))
    for point in points:
        assert point["threshold"] == pytest.approx(0.495)
        assert (point["tp"], point["fp"]) == (2, 0)


@pytest.mark.parametrize("score, pixel", [(np.nan, 0.0), (1.0, np.inf)])
def test_calibration_rejects_nonfinite_values(score: float, pixel: float) -> None:
    """异常数值不能写入模型的固定标定参数。"""

    with pytest.raises(ValueError, match="有限"):
        calibrate_anomaly_outputs(raw_scores=[score], raw_maps=[np.full((1, 1), pixel)], labels=[0])


def test_aupimo_includes_normal_image_with_explicit_zero_mask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """显式全零掩膜和隐式正常标记应提供相同的 AUPIMO 正常图。"""

    normal, defect = np.zeros((4, 4), np.uint8), np.eye(4, dtype=np.uint8)
    paths = [tmp_path / "normal.png", tmp_path / "defect.png"]
    for path, pixels in zip(paths, [normal, defect], strict=True):
        Image.fromarray(pixels).save(path)
    calibration = calibrate_anomaly_outputs(
        raw_scores=[0, 1], raw_maps=[normal, defect], labels=[0, 1], pixel_masks=[normal, defect]
    )
    monkeypatch.setattr(evaluator, "_compute_aupimo", lambda normals, maps, masks: float(len(normals)))
    report, _ = evaluator.evaluate_anomaly_samples(
        samples=[
            AnomalySampleItem("ok", "test", paths[0], "normal", mask_path=paths[0]),
            AnomalySampleItem("ng", "test", paths[1], "anomaly", mask_path=paths[1]),
        ],
        metadata=_metadata(calibration),
        predictor=lambda rgb: (float(rgb.max()), rgb[:, :, 0]),
    )
    assert report["aupimo"] == 1.0
    assert report["pixel_f1"] == 1.0
    assert report["image_f1"] == 1.0


def test_region_outline_preserves_small_notches_on_large_components() -> None:
    """输出轮廓与原图掩膜对齐，长边上的窄缺口不能被周长比例抹平。"""
    mask = np.zeros((512, 1024), np.uint8)
    mask[40:460, 60:960] = 1
    mask[40:54, 300:324] = 0
    calibration = calibrate_anomaly_outputs(raw_scores=[0, 1], raw_maps=[mask, mask], labels=[0, 1])
    processor = AnomalyPostProcessor(_metadata(calibration))
    region, = processor.extract_defect_regions(mask.astype(np.float32), mask)
    restored = np.zeros_like(mask)
    cv2.fillPoly(restored, [np.asarray(region.polygon, np.int32)], 1)
    assert not restored[45, 312]
    assert restored[56, 312]
    assert region.area_pixels == mask.sum()
    mask[40:54, 65:955:3] = 0
    complex_region, = processor.extract_defect_regions(mask.astype(np.float32), mask)
    assert len(complex_region.polygon) <= 256


def test_aupimo_does_not_reclassify_tiny_defects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """异常图排在正常图前，细小缺陷在缩小后消失时不能算入正常分布。"""
    normal = np.zeros((512, 768), np.uint8)
    defect = normal.copy()
    defect[1, 1] = 1
    paths = [tmp_path / "normal.png", tmp_path / "defect.png"]
    for path, pixels in zip(paths, [normal, defect], strict=True):
        Image.fromarray(pixels).save(path)
    calibration = calibrate_anomaly_outputs(
        raw_scores=[0, 1], raw_maps=[normal, defect], labels=[0, 1], pixel_masks=[normal, defect]
    )
    compute = evaluator._compute_aupimo

    def check_shapes(normals, maps, masks):
        """仅 AUPIMO 使用限幅后的尺寸，核对三组输入。"""
        assert [a.shape for a in [*normals, *maps, *masks]] == [(256, 256)] * 3
        assert not masks[0].any()
        return compute(normals, maps, masks)

    monkeypatch.setattr(evaluator, "_compute_aupimo", check_shapes)
    report, _ = evaluator.evaluate_anomaly_samples(
        samples=[
            AnomalySampleItem("ng", "test", paths[1], "anomaly", mask_path=paths[1]),
            AnomalySampleItem("ok", "test", paths[0], "normal"),
        ],
        metadata=_metadata(calibration),
        predictor=lambda rgb: (float(rgb.max()), rgb[:, :, 0]),
    )
    assert report["aupimo"] is None
    assert report["pixel_auroc"] == 1.0
    assert report["pixel_f1"] == 1.0


def test_export_reports_actual_fallback_opset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟首次导出失败，确认制品记录回退图实际使用的 ONNX 版本。"""

    onnx = pytest.importorskip("onnx")
    calibration = calibrate_anomaly_outputs(raw_scores=[0], raw_maps=[np.zeros((4, 4))], labels=[0])
    metadata_path = write_anomaly_artifact_metadata(tmp_path / "metadata.json", _metadata(calibration))

    def fail_export(*args, **kwargs):
        """触发 dynamo 备用导出。"""

        raise RuntimeError("legacy export failed")

    def write_graph(*, output_path, opset_version, **kwargs):
        """用指定 opset 保存可通过 checker 的最小测试图。"""

        graph = onnx.helper.make_graph([], "test", [], [])
        model = onnx.helper.make_model(graph, opset_imports=[onnx.helper.make_opsetid("", opset_version)])
        onnx.save(model, output_path)

    monkeypatch.setattr(exporter, "load_anomaly_torch_checkpoint", lambda *a, **kw: (exporter.nn.Identity(), {}))
    monkeypatch.setattr(exporter.torch.onnx, "export", fail_export)
    monkeypatch.setattr(exporter, "export_torch_model_to_onnx", write_graph)
    info = exporter.export_anomaly_to_onnx(
        checkpoint_path=tmp_path / "unused.pt",
        metadata_path=metadata_path,
        output_onnx_path=tmp_path / "fallback.onnx",
        opset_version=17,
    )
    assert info["opset_version"] == 18


@pytest.mark.parametrize(
    ("scores", "labels", "candidate"),
    [
        ([1, 2, 4, 6], [0, 0, 1, 1], 0.4),
        ([1, 3, 3, 5], [0, 0, 1, 1], None),
        ([1, 3, 2, 5], [0, 0, 1, 1], None),
        ([1, 2, 2.00001, 5], [0, 0, 1, 1], None),
        ([1, 2], [0, 0], None),
    ],
)
def test_calibration_summary_only_recommends_separated_scores(scores, labels, candidate) -> None:
    """验证集重叠、缺少异常或舍入后没有余量时不给出候选阈值。"""
    calibration = calibrate_anomaly_outputs(
        raw_scores=scores, raw_maps=[np.ones((2, 2)) for _ in scores], labels=labels,
    )
    threshold = calibration.raw_image_threshold
    summary = summarize_calibration(scores, labels, calibration)
    assert summary["recall_candidate_threshold"] == candidate
    assert summary["false_positives"] == sum(
        y == 0 and s >= threshold for s, y in zip(scores, labels, strict=True)
    )
    assert summary["false_negatives"] == sum(
        y == 1 and s < threshold for s, y in zip(scores, labels, strict=True)
    )
    assert calibration.raw_image_threshold == threshold
    fallback = calibration.model_copy(update={"validation_split_used": "test"})
    assert summarize_calibration(scores, labels, fallback)["recall_candidate_threshold"] is None


def test_pixel_ranking_uses_raw_maps_even_when_display_is_saturated(tmp_path: Path) -> None:
    """所有热图均显示饱和时仍按原始分数排名，像素 F1 使用实际掩膜。"""
    background = np.zeros((8, 8), dtype=np.uint8)
    defect = np.eye(8, dtype=np.uint8)
    for name, pixels in (("ok", background), ("ng", defect)):
        Image.fromarray(pixels).save(tmp_path / f"{name}.png")
    calibration = calibrate_anomaly_outputs(
        raw_scores=[0, 1], raw_maps=[background, defect], labels=[0, 1], pixel_masks=[background, defect],
    )
    report, _ = evaluator.evaluate_anomaly_samples(
        samples=[
            AnomalySampleItem("ok", "test", tmp_path / "ok.png", "normal"),
            AnomalySampleItem("ng", "test", tmp_path / "ng.png", "anomaly", mask_path=tmp_path / "ng.png"),
        ],
        metadata=_metadata(calibration),
        predictor=lambda rgb: (float(rgb.max()), 10.0 + rgb[:, :, 0].astype(np.float32)),
    )
    assert report["pixel_auroc"] == 1
    assert report["aupro"]["0.30"] == pytest.approx(1)
    assert report["pixel_f1"] < 0.2


def test_signed_pixel_ranking_and_ties() -> None:
    """负值和正负零按实际大小排名，与逐像素 AUROC 一致。"""
    from sklearn.metrics import roc_auc_score

    values = np.array([[-2, -1, -0.0], [0, 0.01, 2]], dtype=np.float32)
    mask = np.array([[0, 1, 0], [1, 0, 1]], dtype=np.uint8)
    ranking = evaluator.PixelRanking()
    ranking.update(values, mask)
    assert ranking.metrics()[0] == pytest.approx(roc_auc_score(mask.flatten(), values.flatten()))


@pytest.mark.parametrize("score, pixel", [(float("nan"), 1.0), (0.1, float("inf"))])
def test_invalid_prediction_cannot_be_reported_as_normal(score: float, pixel: float) -> None:
    """推理非有限值应明确报错，不能放行成正常品。"""
    calibration = calibrate_anomaly_outputs(raw_scores=[0], raw_maps=[np.zeros((4, 4))], labels=[0])
    with pytest.raises(ValueError, match="非有限值"):
        AnomalyPostProcessor(_metadata(calibration)).postprocess(
            raw_score=score, raw_map=np.full((4, 4), pixel), original_height=4, original_width=4,
        )


def test_declared_missing_mask_is_not_an_unannotated_image(tmp_path: Path) -> None:
    """显式声明的真值丢失时不允许静默跳过像素评估。未提供掩膜仍支持整图。中文路径可用。"""
    image = tmp_path / "原图.png"
    Image.new("RGB", (8, 8)).save(image)
    entry = {"id": "ng", "image": image.name, "split": "test", "label": "anomaly"}
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"samples": [entry]}), encoding="utf-8")
    assert load_anomaly_samples_from_export_manifest(manifest).test[0].mask_path is None
    entry["mask"] = "missing.png"
    manifest.write_text(json.dumps({"samples": [entry]}), encoding="utf-8")
    with pytest.raises(InvalidRequestError, match="掩膜文件缺失"):
        load_anomaly_samples_from_export_manifest(manifest)
