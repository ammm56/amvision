"""在单个 MVTec AD 类别完整 test 上复核预设的 PatchCore 整图评分。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from sklearn.metrics import roc_auc_score

from backend.service.application.models.anomaly.artifact_metadata import (
    read_anomaly_artifact_metadata,
)
from backend.service.application.models.anomaly.dataset_loader import (
    load_binary_mask,
    load_rgb_image,
)
from backend.service.application.models.anomaly.evaluator import PixelRanking
from backend.service.application.models.anomaly.postprocessor import (
    AnomalyPostProcessor,
    preprocess_image_rgb,
)
from backend.service.application.models.anomaly.trainer import (
    load_anomaly_torch_checkpoint,
)


def _override_scoring(model: torch.nn.Module, scoring: str) -> None:
    """仅对固定评分实验覆盖模型参数，不能用覆盖后的分数复用原标定。"""
    # 特征库由 train/good 建立，恢复固定整图评分，排除从官方 test 划出的 val 对评分的影响。
    if scoring not in {"peak", "local_detail"}:
        raise ValueError("基准仅支持固定峰值或局部细节评分")
    # 区域系数按训练时的分数尺度标定。切换距离、邻居数或聚合范围后不能复用。
    if (scoring != "local_detail" or model.image_metric != scoring
            or model.score_fraction != 0.0025 or model.num_neighbors != 1):
        model.area_gain = 0.0
    model.score_fraction = 0.0025 if scoring == "local_detail" else 0.0
    model.image_metric = "local_detail" if scoring == "local_detail" else "euclidean"
    # 峰值对照始终使用原始多层距离，不能沿用新模型的空间参考。
    if scoring == "peak" and hasattr(model, "spatial_weight"):
        model.spatial_weight = None
        model.relative_detail = False
    model.num_neighbors = 1


@torch.inference_mode()
def benchmark(category: Path, artifact: Path, device: str, scoring: str = "peak") -> dict:
    """按训练制品复核实际判定，或固定单近邻与评分方式比较排序。"""
    metadata = read_anomaly_artifact_metadata(artifact / "metadata.json")
    if metadata.model_type != "patchcore" or metadata.tiling or metadata.center_crop:
        raise ValueError("本基准仅支持整图缩放的 PatchCore 训练产物")
    model, _ = load_anomaly_torch_checkpoint(artifact / "model_checkpoint.pt", device=device)
    processor = None
    if scoring == "artifact":
        processor = AnomalyPostProcessor(metadata)
    else:
        _override_scoring(model, scoring)
    spec = metadata.to_model_input_spec()
    records = []
    ranking = PixelRanking()
    for path in sorted((category / "test").glob("*/*.png")):
        image = load_rgb_image(path)
        tensor = preprocess_image_rgb(image, spec)
        output = model(torch.from_numpy(tensor[None]).to(device))
        score = float(output.pred_score.item())
        raw_map = output.anomaly_map[0, 0].cpu().numpy()
        heat = cv2.resize(raw_map, image.shape[1::-1])
        if not np.isfinite(score) or not np.isfinite(heat).all() or heat.min() < 0:
            raise ValueError(f"异常原始输出 {path}")
        defect = path.parent.name
        label = defect != "good"
        mask = np.zeros(image.shape[:2], dtype=bool)
        if label:
            mask = load_binary_mask(category / "ground_truth" / defect / f"{path.stem}_mask.png") > 0
            if mask.shape != image.shape[:2] or not mask.any():
                raise ValueError(f"真值掩膜尺寸不符或为空 {path}")
        ranking.update(heat, mask)
        row = {"file": path.relative_to(category).as_posix(), "label": label, "raw": score}
        if processor is not None:
            decision = processor.postprocess(
                raw_score=score, raw_map=raw_map, original_height=image.shape[0], original_width=image.shape[1],
            )
            row["score"] = decision.anomaly_score
            row["predicted"] = decision.is_anomalous
            row["outcome"] = ("T" if label == decision.is_anomalous else "F") + ("P" if decision.is_anomalous else "N")
        records.append(row)
    if len({row["label"] for row in records}) != 2:
        raise ValueError("test 必须同时包含 good 和异常图片")
    pixel_auroc, aupro = ranking.metrics()
    report = {
        "category": category.name,
        "scoring": scoring,
        "spatial_support": getattr(model, "spatial_weight", None) is not None,
        "area_gain": model.area_gain,
        "relative_detail": model.relative_detail,
        "num_neighbors": model.num_neighbors,
        "memory_bank_size": int(model.memory_bank.shape[0]),
        "calibration_split": metadata.raw_calibration.validation_split_used,
        "input_size": list(spec.spatial_size.hw),
        "image_auroc": float(roc_auc_score([r["label"] for r in records], [r["raw"] for r in records])),
        "pixel_auroc_approx": pixel_auroc,
        "aupro": aupro,
        "samples": records,
    }
    if processor is not None:
        report["decision_threshold"] = processor.effective_image_threshold
        report["confusion"] = {key: sum(r["outcome"] == key for r in records) for key in ("TP", "TN", "FP", "FN")}
    return report


def main() -> None:
    """按类别输出可核对的分数和文件清单。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--scoring", choices=("artifact", "peak", "local_detail"), default="peak",
                        help="artifact 保留训练制品的评分与阈值，peak 和 local_detail 固定为单近邻，仅比较排序")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = benchmark(args.category, args.artifact, args.device, args.scoring)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print({key: value for key, value in report.items() if key != "samples"})


if __name__ == "__main__":
    main()
