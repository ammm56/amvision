"""工业异常检测外部滑窗切片集成（Tiled Ensemble）与羽化融合引擎。

严格遵循 ADR-0016 与 Phase 5 边界约束：
1. 所有滑窗切分、批量前向调度与羽化拼接（feather blend）完全运行在静态导出图之外，
   PyTorch / ONNX Runtime / OpenVINO / TensorRT 静态图始终保持单切片纯前向输入输出。
2. 复用 ``anomalib_core.data.utils.tiler`` 中的 ``Tiler`` 与 ``compute_new_image_size``
   计算规整网格与切块；推理期按单行条带（row-strip）调用 ``Tiler.tile()``，使 4K–12K
   高分辨率图像的峰值内存严格受限于单行切片规模。
3. 边缘扩展使用 ``cv2.BORDER_REPLICATE`` 避免在明亮工业材质边缘引入黑色伪异常边界。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

import cv2
import numpy as np

from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.anomaly.artifact_metadata import (
    AnomalyTilingConfig,
    CenterCropConfig,
)
from backend.service.application.models.anomaly.postprocessor import (
    preprocess_image_rgb,
)
from backend.service.domain.models.model_input_spec import ModelInputSpec

DEFAULT_MAX_ANOMALY_IMAGE_PIXELS = 16_777_216
MAX_TILED_ANOMALY_IMAGE_PIXELS = 100_000_000
MAX_TILED_ANOMALY_DIMENSION = 16_384
MAX_ANOMALY_TILE_COUNT = 2_048
DEFAULT_TILE_INFERENCE_BATCH_SIZE = 8
_FEATHER_WEIGHT_FLOOR = 1e-3

RawBatchPredictorFn = Callable[[np.ndarray], tuple[np.ndarray, np.ndarray]]


@dataclass(frozen=True)
class AnomalyTileWindow:
    """描述单个切片在扩展画布上的坐标位置。"""

    row_index: int
    col_index: int
    y0: int
    x0: int
    height: int
    width: int


@dataclass(frozen=True)
class AnomalyTileGridPlan:
    """描述整张原图对应的滑窗网格布局与扩展尺寸。"""

    original_height: int
    original_width: int
    canvas_height: int
    canvas_width: int
    tile_height: int
    tile_width: int
    stride_height: int
    stride_width: int
    num_rows: int
    num_cols: int

    @property
    def total_tiles(self) -> int:
        """返回整张图像划分出的总切片数量。"""

        return self.num_rows * self.num_cols

    def iter_windows(self) -> Iterator[AnomalyTileWindow]:
        """按行优先顺序生成所有切片窗口坐标。"""

        for row_idx in range(self.num_rows):
            y0 = row_idx * self.stride_height
            for col_idx in range(self.num_cols):
                x0 = col_idx * self.stride_width
                yield AnomalyTileWindow(
                    row_index=row_idx,
                    col_index=col_idx,
                    y0=y0,
                    x0=x0,
                    height=self.tile_height,
                    width=self.tile_width,
                )


def compute_anomaly_tile_grid(
    *,
    original_height: int,
    original_width: int,
    tiling: AnomalyTilingConfig,
) -> AnomalyTileGridPlan:
    """基于 ``anomalib_core.data.utils.tiler.compute_new_image_size`` 规划滑窗网格。"""

    if original_height <= 0 or original_width <= 0:
        raise InvalidRequestError("图像宽高必须大于 0")

    tile_w = int(tiling.tile_size.width)
    tile_h = int(tiling.tile_size.height)
    stride_w = int(tiling.stride.width)
    stride_h = int(tiling.stride.height)
    if stride_w <= 0 or stride_h <= 0 or stride_w > tile_w or stride_h > tile_h:
        raise InvalidRequestError(
            "滑窗步长 stride 必须大于 0 且不超过 tile_size",
            details={
                "tile_size": {"width": tile_w, "height": tile_h},
                "stride": {"width": stride_w, "height": stride_h},
            },
        )

    eff_h = max(int(original_height), tile_h)
    eff_w = max(int(original_width), tile_w)
    # 通用推理契约也会引用本模块。只在实际需要滑窗时加载依赖 PyTorch 的切片器。
    from backend.service.application.models.anomalib_core.data.utils.tiler import (
        compute_new_image_size,
    )

    canvas_h, canvas_w = compute_new_image_size(
        image_size=(eff_h, eff_w),
        tile_size=(tile_h, tile_w),
        stride=(stride_h, stride_w),
    )
    num_rows = ((canvas_h - tile_h) // stride_h) + 1
    num_cols = ((canvas_w - tile_w) // stride_w) + 1
    return AnomalyTileGridPlan(
        original_height=int(original_height),
        original_width=int(original_width),
        canvas_height=int(canvas_h),
        canvas_width=int(canvas_w),
        tile_height=tile_h,
        tile_width=tile_w,
        stride_height=stride_h,
        stride_width=stride_w,
        num_rows=int(num_rows),
        num_cols=int(num_cols),
    )


def validate_anomaly_image_bounds(
    width: int,
    height: int,
    *,
    tiling: AnomalyTilingConfig | None,
) -> AnomalyTileGridPlan | None:
    """按是否启用滑窗切片分别校验异常图像像素上限与总切片数上限。

    规则：
    - 未启用 ``tiling``：严格维持默认 ``16,777,216`` 像素上限（16MP）。
    - 启用 ``tiling``：放开原图上限至受控 ``100,000,000`` 像素（100MP，单边 ``<= 16,384``），
      同时强制整图切分出的切片总数不超过 ``2,048``，避免高分辨率输入造成内存与耗时失控。
    """

    if width <= 0 or height <= 0:
        raise InvalidRequestError("输入图像宽高必须大于 0")
    total_pixels = int(width) * int(height)
    if tiling is None:
        if total_pixels > DEFAULT_MAX_ANOMALY_IMAGE_PIXELS:
            raise InvalidRequestError(
                f"未启用滑窗切片时异常图像不能超过 {DEFAULT_MAX_ANOMALY_IMAGE_PIXELS:,} 像素",
                details={"width": width, "height": height, "pixels": total_pixels},
            )
        return None

    if width > MAX_TILED_ANOMALY_DIMENSION or height > MAX_TILED_ANOMALY_DIMENSION:
        raise InvalidRequestError(
            f"滑窗切片模式下图像单边不能超过 {MAX_TILED_ANOMALY_DIMENSION:,} 像素",
            details={"width": width, "height": height},
        )
    if total_pixels > MAX_TILED_ANOMALY_IMAGE_PIXELS:
        raise InvalidRequestError(
            f"滑窗切片模式下图像总像素不能超过 {MAX_TILED_ANOMALY_IMAGE_PIXELS:,}",
            details={"width": width, "height": height, "pixels": total_pixels},
        )
    plan = compute_anomaly_tile_grid(
        original_height=height,
        original_width=width,
        tiling=tiling,
    )
    if plan.total_tiles > MAX_ANOMALY_TILE_COUNT:
        raise InvalidRequestError(
            f"当前图像切分出 {plan.total_tiles} 个切片，超过受控上限 {MAX_ANOMALY_TILE_COUNT:,}；请适当增大 tile_size 或 stride",
            details={
                "width": width,
                "height": height,
                "total_tiles": plan.total_tiles,
                "max_tiles": MAX_ANOMALY_TILE_COUNT,
            },
        )
    return plan


def build_feather_weight_2d(
    tile_height: int,
    tile_width: int,
    stride_height: int,
    stride_width: int,
) -> np.ndarray:
    """构造二维平滑线性羽化权重矩阵 ``float32[tile_height, tile_width]``。

    特点：
    - 非重叠方向（``stride == tile``）权重恒为 ``1.0``。
    - 重叠方向在宽为 ``overlap = tile - stride`` 的边界带内线性渐入/渐出，下限保护 ``1e-3``。
    - 经全局归一化 ``accum_map / accum_weight`` 后严格满足单位分解（partition of unity），
      在单切片覆盖区与外边界保持恒等无衰减，在重叠带平滑过渡消除接缝。
    """

    def _ramp_1d(length: int, stride: int) -> np.ndarray:
        overlap = max(0, int(length) - int(stride))
        if overlap <= 0:
            return np.ones(length, dtype=np.float32)
        ramp_width = max(1, min(overlap, length // 2))
        idx = np.arange(length, dtype=np.float32)
        dist_edge = np.minimum(idx + 1.0, float(length) - idx)
        weights = np.clip(dist_edge / float(ramp_width), _FEATHER_WEIGHT_FLOOR, 1.0)
        return weights.astype(np.float32, copy=False)

    wy = _ramp_1d(tile_height, stride_height)
    wx = _ramp_1d(tile_width, stride_width)
    weight_2d = np.clip(np.outer(wy, wx), _FEATHER_WEIGHT_FLOOR, 1.0)
    return np.ascontiguousarray(weight_2d, dtype=np.float32)


def extract_padded_tile_crop(
    array: np.ndarray,
    *,
    y0: int,
    x0: int,
    tile_height: int,
    tile_width: int,
    border_mode: int = cv2.BORDER_REPLICATE,
) -> np.ndarray:
    """从整图或二值掩膜上按需裁取单个切片，仅对越出右下边界部分补边，避免整图复制。"""

    orig_h, orig_w = array.shape[:2]
    y1 = min(y0 + tile_height, orig_h)
    x1 = min(x0 + tile_width, orig_w)
    ys = min(y0, orig_h - 1)
    xs = min(x0, orig_w - 1)
    patch = array[ys:y1, xs:x1]
    pad_top = max(0, ys - y0)
    pad_left = max(0, xs - x0)
    pad_bottom = max(0, tile_height - (patch.shape[0] + pad_top))
    pad_right = max(0, tile_width - (patch.shape[1] + pad_left))
    if pad_top == 0 and pad_bottom == 0 and pad_left == 0 and pad_right == 0:
        return np.ascontiguousarray(patch)
    if border_mode == cv2.BORDER_CONSTANT:
        return np.ascontiguousarray(
            cv2.copyMakeBorder(
                patch,
                pad_top,
                pad_bottom,
                pad_left,
                pad_right,
                cv2.BORDER_CONSTANT,
                value=0,
            )
        )
    return np.ascontiguousarray(
        cv2.copyMakeBorder(
            patch,
            pad_top,
            pad_bottom,
            pad_left,
            pad_right,
            border_mode,
        )
    )


class AnomalyTiledProcessor:
    """封装 ``anomalib_core.data.utils.tiler.Tiler`` 的高分辨率滑窗切分与羽化拼接器。"""

    def __init__(self, tiling: AnomalyTilingConfig) -> None:
        from backend.service.application.models.anomalib_core.data.utils.tiler import (
            ImageUpscaleMode,
            StrideSizeError,
            Tiler,
        )

        self.tiling = tiling
        self.tile_h = int(tiling.tile_size.height)
        self.tile_w = int(tiling.tile_size.width)
        self.stride_h = int(tiling.stride.height)
        self.stride_w = int(tiling.stride.width)
        try:
            self._row_tiler = Tiler(
                tile_size=(self.tile_h, self.tile_w),
                stride=(self.stride_h, self.stride_w),
                mode=ImageUpscaleMode.PADDING,
            )
        except (StrideSizeError, ValueError) as error:
            raise InvalidRequestError(f"非法的滑窗切片参数: {error}") from error
        self.feather_weight = build_feather_weight_2d(
            self.tile_h,
            self.tile_w,
            self.stride_h,
            self.stride_w,
        )

    def plan_for_image(self, image_height: int, image_width: int) -> AnomalyTileGridPlan:
        """校验分辨率上限并生成对应的滑窗网格计划。"""

        plan = validate_anomaly_image_bounds(image_width, image_height, tiling=self.tiling)
        assert plan is not None
        return plan

    def iter_row_strip_tiles(
        self,
        image_rgb: np.ndarray,
        plan: AnomalyTileGridPlan,
    ) -> Iterator[tuple[AnomalyTileWindow, np.ndarray]]:
        """按行条带调用 ``anomalib_core.Tiler.tile()`` 逐块产出 RGB ``uint8`` 切片。

        每次仅将高度为 ``tile_height`` 的单行水平条带送入 ``Tiler.tile()``，
        峰值内存与整图高度解耦，确保 4K/8K/12K 推理内存有界。
        """

        import torch

        orig_h, orig_w = image_rgb.shape[:2]
        for row_idx in range(plan.num_rows):
            y0 = row_idx * self.stride_h
            strip = extract_padded_tile_crop(
                image_rgb,
                y0=y0,
                x0=0,
                tile_height=self.tile_h,
                tile_width=plan.canvas_width,
                border_mode=cv2.BORDER_REPLICATE,
            )
            # strip: uint8[tile_h, canvas_w, 3] -> tensor[1, 3, tile_h, canvas_w]
            strip_tensor = torch.from_numpy(
                np.ascontiguousarray(np.transpose(strip, (2, 0, 1)))
            ).unsqueeze(0)
            row_tiles_tensor = self._row_tiler.tile(strip_tensor)
            row_tiles_hwc = (
                row_tiles_tensor.permute(0, 2, 3, 1)
                .contiguous()
                .numpy()
                .astype(np.uint8, copy=False)
            )
            for col_idx in range(plan.num_cols):
                x0 = col_idx * self.stride_w
                window = AnomalyTileWindow(
                    row_index=row_idx,
                    col_index=col_idx,
                    y0=y0,
                    x0=x0,
                    height=self.tile_h,
                    width=self.tile_w,
                )
                yield window, row_tiles_hwc[col_idx]
            # 显式校验原图尺寸不因循环发生变化
            assert orig_h == plan.original_height and orig_w == plan.original_width

    def predict_raw(
        self,
        image_rgb: np.ndarray,
        *,
        predictor_fn: RawBatchPredictorFn,
        input_spec: ModelInputSpec,
        center_crop: CenterCropConfig | None = None,
        tile_batch_size: int = DEFAULT_TILE_INFERENCE_BATCH_SIZE,
    ) -> tuple[float, np.ndarray]:
        """执行外部滑窗批量前向与羽化拼接，返回原图分辨率的原始 ``(raw_score, raw_map)``。"""

        if image_rgb.ndim != 3 or image_rgb.shape[2] != 3:
            raise InvalidRequestError(f"期望 RGB 3 通道图像 [H, W, 3]，实际形状为 {image_rgb.shape}")

        orig_h, orig_w = image_rgb.shape[:2]
        plan = self.plan_for_image(orig_h, orig_w)
        # 按单片像素预算限制前向批量，避免大尺寸沿用 256 级输入的八片并发。
        size = input_spec.spatial_size
        pixel_budget = DEFAULT_TILE_INFERENCE_BATCH_SIZE * 256 * 256
        batch_limit = max(1, min(int(tile_batch_size), pixel_budget // (size.width * size.height)))

        accum_map = np.zeros((plan.canvas_height, plan.canvas_width), dtype=np.float32)
        accum_weight = np.zeros((plan.canvas_height, plan.canvas_width), dtype=np.float32)
        tile_scores: list[float] = []

        pending_windows: list[AnomalyTileWindow] = []
        pending_tensors: list[np.ndarray] = []

        def _flush_batch() -> None:
            if not pending_tensors:
                return
            batch_arr = np.ascontiguousarray(np.stack(pending_tensors, axis=0), dtype=np.float32)
            raw_scores, raw_maps = predictor_fn(batch_arr)
            scores_flat = np.asarray(raw_scores, dtype=np.float32).reshape(-1)
            maps_arr = np.asarray(raw_maps, dtype=np.float32)
            if maps_arr.ndim == 3:
                maps_arr = maps_arr[:, None, :, :]
            for idx, win in enumerate(pending_windows):
                tile_scores.append(float(scores_flat[idx]))
                tile_map = maps_arr[idx, 0]
                if tile_map.shape != (self.tile_h, self.tile_w):
                    tile_map = cv2.resize(
                        tile_map,
                        (self.tile_w, self.tile_h),
                        interpolation=cv2.INTER_LINEAR,
                    )
                y1 = win.y0 + self.tile_h
                x1 = win.x0 + self.tile_w
                accum_map[win.y0 : y1, win.x0 : x1] += tile_map * self.feather_weight
                accum_weight[win.y0 : y1, win.x0 : x1] += self.feather_weight
            pending_windows.clear()
            pending_tensors.clear()

        for window, tile_rgb in self.iter_row_strip_tiles(image_rgb, plan):
            pending_windows.append(window)
            pending_tensors.append(preprocess_image_rgb(tile_rgb, input_spec, center_crop))
            if len(pending_tensors) >= batch_limit:
                _flush_batch()
        _flush_batch()

        stitched_canvas = accum_map / np.maximum(accum_weight, np.float32(1e-6))
        stitched_orig = np.ascontiguousarray(stitched_canvas[:orig_h, :orig_w], dtype=np.float32)

        if self.tiling.image_score_aggregation == "mean":
            agg_score = float(np.mean(tile_scores)) if tile_scores else 0.0
        else:
            agg_score = float(np.max(tile_scores)) if tile_scores else 0.0
        return agg_score, stitched_orig


def predict_tiled_image_raw(
    image_rgb: np.ndarray,
    *,
    predictor_fn: RawBatchPredictorFn,
    input_spec: ModelInputSpec,
    tiling: AnomalyTilingConfig,
    center_crop: CenterCropConfig | None = None,
    tile_batch_size: int = DEFAULT_TILE_INFERENCE_BATCH_SIZE,
) -> tuple[float, np.ndarray]:
    """便捷入口：按 ``AnomalyTilingConfig`` 对单张高分辨率 RGB 图执行滑窗前向与羽化拼接。"""

    processor = AnomalyTiledProcessor(tiling)
    return processor.predict_raw(
        image_rgb,
        predictor_fn=predictor_fn,
        input_spec=input_spec,
        center_crop=center_crop,
        tile_batch_size=tile_batch_size,
    )
