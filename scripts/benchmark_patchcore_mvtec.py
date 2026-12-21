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
from backend.service.application.models.anomaly.postprocessor import (
    preprocess_image_rgb,
)
from backend.service.application.models.anomaly.trainer import (
    load_anomaly_torch_checkpoint,
)


@torch.inference_mode()
def benchmark(category: Path, artifact: Path, device: str, scoring: str = "peak") -> dict:
    """在同一个特征库上固定单近邻与评分方式，标签只用于最终统计。"""
    metadata = read_anomaly_artifact_metadata(artifact / "metadata.json")
    if metadata.model_type != "patchcore" or metadata.tiling or metadata.center_crop:
        raise ValueError("本基准仅支持整图缩放的 PatchCore 训练产物")
    model, _ = load_anomaly_torch_checkpoint(artifact / "model_checkpoint.pt", device=device)
    # 特征库由 train/good 建立，恢复固定整图评分，排除从官方 test 划出的 val 对评分的影响。
    if scoring not in {"peak", "local_detail"}:
        raise ValueError("基准仅支持固定峰值或局部细节评分")
    model.score_fraction = 0.0025 if scoring == "local_detail" else 0.0
    model.image_metric = "local_detail" if scoring == "local_detail" else "euclidean"
    model.num_neighbors = 1
    spec = metadata.to_model_input_spec()
    records = []
    # 正浮点数按位排序等价于按值排序。保留指数和高 12 位尾数，避免累计所有原图热图。
    hist = np.zeros((2, 1 << 20), dtype=np.int64)
    for path in sorted((category / "test").glob("*/*.png")):
        image = load_rgb_image(path)
        tensor = preprocess_image_rgb(image, spec)
        output = model(torch.from_numpy(tensor[None]).to(device))
        score = float(output.pred_score.item())
        heat = cv2.resize(output.anomaly_map[0, 0].cpu().numpy(), image.shape[1::-1])
        if not np.isfinite(score) or not np.isfinite(heat).all() or heat.min() < 0:
            raise ValueError(f"异常原始输出 {path}")
        defect = path.parent.name
        label = defect != "good"
        mask = np.zeros(image.shape[:2], dtype=bool)
        if label:
            mask = load_binary_mask(category / "ground_truth" / defect / f"{path.stem}_mask.png") > 0
            if mask.shape != image.shape[:2] or not mask.any():
                raise ValueError(f"真值掩膜尺寸不符或为空 {path}")
        bins = np.abs(heat.astype(np.float32)).view(np.uint32) >> 11
        for index, region in enumerate((~mask, mask)):
            counts = np.bincount(bins[region])
            hist[index, :counts.size] += counts
        records.append({"file": path.relative_to(category).as_posix(), "label": label, "raw": score})
    if len({row["label"] for row in records}) != 2:
        raise ValueError("test 必须同时包含 good 和异常图片")
    negatives, positives = hist.astype(np.float64)
    ranks = negatives.cumsum() - negatives * 0.5
    return {
        "category": category.name,
        "scoring": scoring,
        "num_neighbors": model.num_neighbors,
        "memory_bank_size": int(model.memory_bank.shape[0]),
        "calibration_split": metadata.raw_calibration.validation_split_used,
        "input_size": list(spec.spatial_size.hw),
        "image_auroc": float(roc_auc_score([r["label"] for r in records], [r["raw"] for r in records])),
        "pixel_auroc_approx": float(positives @ ranks / negatives.sum() / positives.sum()),
        "samples": records,
    }


def main() -> None:
    """按类别输出可核对的分数和文件清单。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--scoring", choices=("peak", "local_detail"), default="peak")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = benchmark(args.category, args.artifact, args.device, args.scoring)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print({key: value for key, value in report.items() if key != "samples"})


if __name__ == "__main__":
    main()
