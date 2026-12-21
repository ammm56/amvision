"""YOLO 主线共用几何和坐标变换工具。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class YoloLetterboxTransform:
    """记录一次 YOLO LetterBox 输入变换，便于预测框稳定反算回原图。"""

    source_width: int
    source_height: int
    target_width: int
    target_height: int
    gain: float
    pad_left: int
    pad_top: int
    pad_right: int
    pad_bottom: int
    resized_width: int
    resized_height: int
    scaleup: bool
    centered: bool
    auto: bool
    stride: int
    scale_gain: float
    fill_value: int
    interpolation: str

    @property
    def source_size(self) -> tuple[int, int]:
        """返回原图尺寸，格式为 height, width。"""

        return (self.source_height, self.source_width)

    @property
    def target_size(self) -> tuple[int, int]:
        """返回模型输入尺寸，格式为 height, width。"""

        return (self.target_height, self.target_width)


def build_yolo_letterbox_transform(
    *,
    source_width: int,
    source_height: int,
    input_size: tuple[int, int],
    center: bool = True,
    scaleup: bool = True,
    auto: bool = False,
    stride: int = 32,
    scale_gain: float = 1.0,
    fill_value: int = 114,
    interpolation: str = "bilinear",
) -> YoloLetterboxTransform:
    """按 Ultralytics LetterBox 规则计算缩放 gain 和四边 padding。

    ``input_size`` 明确使用 ``(height, width)``。validation 应传入
    ``scaleup=False``；训练和普通预测使用 ``scaleup=True``。``auto`` 只适合
    PyTorch 或支持动态空间 shape 的运行时，静态构建必须保持 ``False``。
    """

    target_height, target_width = int(input_size[0]), int(input_size[1])
    normalized_interpolation = str(interpolation).strip().lower()
    if normalized_interpolation != "bilinear":
        raise ValueError("YOLO LetterBox 当前只支持 bilinear interpolation")
    resolved_source_width = max(1, int(source_width))
    resolved_source_height = max(1, int(source_height))
    resolved_target_width = max(1, target_width)
    resolved_target_height = max(1, target_height)
    gain = min(
        float(resolved_target_height) / float(resolved_source_height),
        float(resolved_target_width) / float(resolved_source_width),
    )
    if not scaleup:
        gain = min(gain, 1.0)
    gain *= max(0.01, float(scale_gain))
    resized_width = max(1, int(round(float(resolved_source_width) * gain)))
    resized_height = max(1, int(round(float(resolved_source_height) * gain)))
    pad_width = resolved_target_width - resized_width
    pad_height = resolved_target_height - resized_height
    if auto:
        resolved_stride = max(1, int(stride))
        pad_width %= resolved_stride
        pad_height %= resolved_stride
        resolved_target_width = resized_width + pad_width
        resolved_target_height = resized_height + pad_height
    if center:
        pad_left = int(round(float(pad_width) / 2.0 - 0.1))
        pad_right = int(round(float(pad_width) / 2.0 + 0.1))
        pad_top = int(round(float(pad_height) / 2.0 - 0.1))
        pad_bottom = int(round(float(pad_height) / 2.0 + 0.1))
    else:
        pad_left = 0
        pad_top = 0
        pad_right = int(pad_width)
        pad_bottom = int(pad_height)
    return YoloLetterboxTransform(
        source_width=resolved_source_width,
        source_height=resolved_source_height,
        target_width=resolved_target_width,
        target_height=resolved_target_height,
        gain=float(gain),
        pad_left=pad_left,
        pad_top=pad_top,
        pad_right=pad_right,
        pad_bottom=pad_bottom,
        resized_width=resized_width,
        resized_height=resized_height,
        scaleup=bool(scaleup),
        centered=bool(center),
        auto=bool(auto),
        stride=max(1, int(stride)),
        scale_gain=max(0.01, float(scale_gain)),
        fill_value=max(0, min(255, int(fill_value))),
        interpolation=normalized_interpolation,
    )


def letterbox_yolo_image(
    *,
    cv2_module: Any,
    np_module: Any,
    image: Any,
    input_size: tuple[int, int],
    fill_value: int = 114,
    center: bool = True,
    scaleup: bool = True,
    auto: bool = False,
    stride: int = 32,
    scale_gain: float = 1.0,
) -> tuple[Any, YoloLetterboxTransform]:
    """把 BGR 图片按 YOLO LetterBox 规则缩放并填充到模型输入尺寸。"""

    source_height, source_width = int(image.shape[0]), int(image.shape[1])
    transform = build_yolo_letterbox_transform(
        source_width=source_width,
        source_height=source_height,
        input_size=input_size,
        center=center,
        scaleup=scaleup,
        auto=auto,
        stride=stride,
        scale_gain=scale_gain,
        fill_value=fill_value,
        interpolation="bilinear",
    )
    if (
        transform.resized_width == source_width
        and transform.resized_height == source_height
    ):
        resized_image = image
    else:
        resized_image = cv2_module.resize(
            image,
            (transform.resized_width, transform.resized_height),
            interpolation=cv2_module.INTER_LINEAR,
        )
    canvas = np_module.full(
        (transform.target_height, transform.target_width, 3),
        transform.fill_value,
        dtype=np_module.uint8,
    )
    _copy_yolo_letterbox_array(
        source=resized_image,
        target=canvas,
        transform=transform,
    )
    return canvas, transform


def letterbox_yolo_image_to_canvas(
    *,
    cv2_module: Any,
    np_module: Any,
    image: Any,
    input_size: tuple[int, int],
    scale_gain: float = 1.0,
    scaleup: bool = True,
) -> tuple[Any, YoloLetterboxTransform]:
    """生成 LetterBox 画布和唯一的完整几何变换记录。"""

    canvas, transform = letterbox_yolo_image(
        cv2_module=cv2_module,
        np_module=np_module,
        image=image,
        input_size=input_size,
        scaleup=scaleup,
        scale_gain=scale_gain,
    )
    return canvas, transform


def clip_yolo_xyxy_box(
    *,
    box_xyxy: tuple[float, float, float, float],
    image_width: int,
    image_height: int,
) -> tuple[float, float, float, float] | None:
    """把 xyxy bbox 裁剪到指定图像范围。"""

    width = float(max(1, int(image_width)))
    height = float(max(1, int(image_height)))
    x1 = max(0.0, min(float(box_xyxy[0]), width))
    y1 = max(0.0, min(float(box_xyxy[1]), height))
    x2 = max(0.0, min(float(box_xyxy[2]), width))
    y2 = max(0.0, min(float(box_xyxy[3]), height))
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def scale_yolo_box_to_letterbox(
    *,
    box_xyxy: tuple[float, float, float, float],
    transform: YoloLetterboxTransform,
    clip: bool = True,
) -> tuple[float, float, float, float] | None:
    """把原图 xyxy bbox 映射到 LetterBox 输入坐标。"""

    mapped_box = (
        float(box_xyxy[0]) * transform.gain + float(transform.pad_left),
        float(box_xyxy[1]) * transform.gain + float(transform.pad_top),
        float(box_xyxy[2]) * transform.gain + float(transform.pad_left),
        float(box_xyxy[3]) * transform.gain + float(transform.pad_top),
    )
    if not clip:
        return mapped_box
    return clip_yolo_xyxy_box(
        box_xyxy=mapped_box,
        image_width=transform.target_width,
        image_height=transform.target_height,
    )


def scale_yolo_box_from_letterbox(
    *,
    box_xyxy: tuple[float, float, float, float],
    transform: YoloLetterboxTransform,
    clip: bool = True,
) -> tuple[float, float, float, float] | None:
    """把 LetterBox 输入坐标中的 xyxy bbox 反算回原图坐标。"""

    if transform.gain <= 0:
        return None
    mapped_box = (
        (float(box_xyxy[0]) - float(transform.pad_left)) / transform.gain,
        (float(box_xyxy[1]) - float(transform.pad_top)) / transform.gain,
        (float(box_xyxy[2]) - float(transform.pad_left)) / transform.gain,
        (float(box_xyxy[3]) - float(transform.pad_top)) / transform.gain,
    )
    if not clip:
        return mapped_box
    return clip_yolo_xyxy_box(
        box_xyxy=mapped_box,
        image_width=transform.source_width,
        image_height=transform.source_height,
    )


def scale_yolo_point_from_letterbox(
    *,
    point_xy: tuple[float, float],
    transform: YoloLetterboxTransform,
    clip: bool = True,
) -> tuple[float, float]:
    """把 LetterBox 输入坐标中的点反算回原图坐标。"""

    if transform.gain <= 0:
        return (0.0, 0.0)
    x_value = (float(point_xy[0]) - float(transform.pad_left)) / transform.gain
    y_value = (float(point_xy[1]) - float(transform.pad_top)) / transform.gain
    if not clip:
        return x_value, y_value
    x_value = max(0.0, min(x_value, float(transform.source_width)))
    y_value = max(0.0, min(y_value, float(transform.source_height)))
    return (x_value, y_value)


def scale_yolo_point_to_letterbox(
    *,
    point_xy: tuple[float, float],
    transform: YoloLetterboxTransform,
    clip: bool = True,
) -> tuple[float, float]:
    """把原图中的点映射到 LetterBox 输入坐标。"""

    x_value = float(point_xy[0]) * transform.gain + float(transform.pad_left)
    y_value = float(point_xy[1]) * transform.gain + float(transform.pad_top)
    if not clip:
        return x_value, y_value
    x_value = max(0.0, min(x_value, float(transform.target_width)))
    y_value = max(0.0, min(y_value, float(transform.target_height)))
    return (x_value, y_value)


def scale_yolo_xywh_from_letterbox(
    *,
    box_xywh: tuple[float, float, float, float],
    transform: YoloLetterboxTransform,
) -> tuple[float, float, float, float] | None:
    """把 LetterBox 输入坐标中的 xywh bbox 反算回原图坐标。"""

    if transform.gain <= 0:
        return None
    center_x, center_y = scale_yolo_point_from_letterbox(
        point_xy=(float(box_xywh[0]), float(box_xywh[1])),
        transform=transform,
    )
    width = max(0.0, float(box_xywh[2]) / transform.gain)
    height = max(0.0, float(box_xywh[3]) / transform.gain)
    width = min(width, float(transform.source_width))
    height = min(height, float(transform.source_height))
    if width <= 0.0 or height <= 0.0:
        return None
    return (center_x, center_y, width, height)


def scale_yolo_xywhr_to_letterbox(
    *,
    box_xywhr: tuple[float, float, float, float, float],
    transform: YoloLetterboxTransform,
) -> tuple[float, float, float, float, float] | None:
    """把原图 xywhr 旋转框映射到 LetterBox 输入坐标。"""

    center_x, center_y = scale_yolo_point_to_letterbox(
        point_xy=(float(box_xywhr[0]), float(box_xywhr[1])),
        transform=transform,
    )
    width = max(0.0, float(box_xywhr[2]) * transform.gain)
    height = max(0.0, float(box_xywhr[3]) * transform.gain)
    if width <= 0.0 or height <= 0.0:
        return None
    return (center_x, center_y, width, height, float(box_xywhr[4]))


def scale_yolo_xywhr_from_letterbox(
    *,
    box_xywhr: tuple[float, float, float, float, float],
    transform: YoloLetterboxTransform,
) -> tuple[float, float, float, float, float] | None:
    """把 LetterBox 输入坐标中的 xywhr 旋转框反算回原图。"""

    restored = scale_yolo_xywh_from_letterbox(
        box_xywh=(
            float(box_xywhr[0]),
            float(box_xywhr[1]),
            float(box_xywhr[2]),
            float(box_xywhr[3]),
        ),
        transform=transform,
    )
    if restored is None:
        return None
    return (*restored, float(box_xywhr[4]))


def scale_yolo_mask_to_letterbox(
    *,
    mask: Any,
    transform: YoloLetterboxTransform,
    cv2_module: Any,
    np_module: Any,
) -> Any:
    """使用同一 LetterBox transform 把原图 mask 映射到模型画布。"""

    source_mask = np_module.asarray(mask)
    if source_mask.ndim != 2:
        raise ValueError("YOLO mask 必须是二维数组")
    resized_mask = cv2_module.resize(
        source_mask,
        (transform.resized_width, transform.resized_height),
        interpolation=cv2_module.INTER_NEAREST,
    )
    canvas = np_module.zeros(
        (transform.target_height, transform.target_width),
        dtype=source_mask.dtype,
    )
    _copy_yolo_letterbox_array(
        source=resized_mask,
        target=canvas,
        transform=transform,
    )
    return canvas


def scale_yolo_mask_from_letterbox(
    *,
    mask: Any,
    transform: YoloLetterboxTransform,
    cv2_module: Any,
    np_module: Any,
    interpolation: str = "nearest",
) -> Any:
    """从模型画布裁出有效区域并恢复到原图 mask 尺寸。"""

    canvas_mask = np_module.asarray(mask)
    if canvas_mask.ndim != 2:
        raise ValueError("YOLO mask 必须是二维数组")
    target_x = max(0, transform.pad_left)
    target_y = max(0, transform.pad_top)
    source_x = max(0, -transform.pad_left)
    source_y = max(0, -transform.pad_top)
    copy_width = max(
        0,
        min(
            transform.resized_width - source_x,
            transform.target_width - target_x,
        ),
    )
    copy_height = max(
        0,
        min(
            transform.resized_height - source_y,
            transform.target_height - target_y,
        ),
    )
    restored_resized = np_module.zeros(
        (transform.resized_height, transform.resized_width),
        dtype=canvas_mask.dtype,
    )
    if copy_width > 0 and copy_height > 0:
        restored_resized[
            source_y : source_y + copy_height,
            source_x : source_x + copy_width,
        ] = canvas_mask[
            target_y : target_y + copy_height,
            target_x : target_x + copy_width,
        ]
    normalized_interpolation = str(interpolation).strip().lower()
    interpolation_modes = {
        "nearest": cv2_module.INTER_NEAREST,
        "bilinear": cv2_module.INTER_LINEAR,
    }
    interpolation_mode = interpolation_modes.get(normalized_interpolation)
    if interpolation_mode is None:
        raise ValueError("YOLO mask 反变换只支持 nearest 或 bilinear interpolation")
    return cv2_module.resize(
        restored_resized,
        (transform.source_width, transform.source_height),
        interpolation=interpolation_mode,
    )


def _copy_yolo_letterbox_array(
    *,
    source: Any,
    target: Any,
    transform: YoloLetterboxTransform,
) -> None:
    """按 transform 的裁剪与 padding 位置复制二维或三维数组。"""

    source_x = max(0, -transform.pad_left)
    source_y = max(0, -transform.pad_top)
    target_x = max(0, transform.pad_left)
    target_y = max(0, transform.pad_top)
    copy_width = max(
        0,
        min(
            transform.resized_width - source_x,
            transform.target_width - target_x,
        ),
    )
    copy_height = max(
        0,
        min(
            transform.resized_height - source_y,
            transform.target_height - target_y,
        ),
    )
    if copy_width <= 0 or copy_height <= 0:
        return
    target[
        target_y : target_y + copy_height,
        target_x : target_x + copy_width,
    ] = source[
        source_y : source_y + copy_height,
        source_x : source_x + copy_width,
    ]


def build_yolo_center_canvas_matrix(
    *,
    np_module: Any,
    image_shape: tuple[int, ...],
    output_size: tuple[int, int],
) -> Any:
    """构造只把大画布中心裁回目标尺寸的 3x3 affine 矩阵。

    ``output_size`` 使用 ``(width, height)``。该矩阵用于 Mosaic 后没有启用
    随机透视/仿射时的必需裁剪，不引入额外旋转、缩放或平移扰动。
    """

    source_height, source_width = int(image_shape[0]), int(image_shape[1])
    output_width, output_height = int(output_size[0]), int(output_size[1])
    center_matrix = np_module.eye(3, dtype=np_module.float32)
    center_matrix[0, 2] = -float(source_width) / 2.0
    center_matrix[1, 2] = -float(source_height) / 2.0
    translate_matrix = np_module.eye(3, dtype=np_module.float32)
    translate_matrix[0, 2] = float(output_width) / 2.0
    translate_matrix[1, 2] = float(output_height) / 2.0
    return translate_matrix @ center_matrix


def preprocess_image(
    *,
    cv2_module: Any,
    np_module: Any,
    image: Any,
    input_size: tuple[int, int],
) -> tuple[Any, YoloLetterboxTransform]:
    """按普通 YOLO detection LetterBox 规则构造输入张量和反算信息。"""

    letterboxed_image, transform = letterbox_yolo_image(
        cv2_module=cv2_module,
        np_module=np_module,
        image=image,
        input_size=input_size,
    )
    tensor = (
        letterboxed_image[:, :, ::-1].transpose(2, 0, 1).astype(np_module.float32)
        / 255.0
    )
    return np_module.ascontiguousarray(tensor, dtype=np_module.float32), transform


def batched_nms_indices(
    *,
    boxes: Any,
    scores: Any,
    class_ids: Any,
    nms_threshold: float,
    np_module: Any,
) -> Any:
    """按类别执行 batched NMS 并返回保留索引。"""

    if int(boxes.shape[0]) <= 0:
        return np_module.asarray([], dtype=np_module.int64)

    keep_indices: list[int] = []
    for class_id in np_module.unique(class_ids):
        class_mask = class_ids == class_id
        candidate_indices = np_module.flatnonzero(class_mask)
        class_keep = yolox_nms_indices(
            boxes=boxes[class_mask],
            scores=scores[class_mask],
            nms_threshold=nms_threshold,
            np_module=np_module,
        )
        keep_indices.extend(
            int(candidate_indices[index]) for index in class_keep.tolist()
        )
    keep_indices.sort(key=lambda index: float(scores[index]), reverse=True)
    return np_module.asarray(keep_indices, dtype=np_module.int64)


def yolox_nms_indices(
    *, boxes: Any, scores: Any, nms_threshold: float, np_module: Any
) -> Any:
    """对单个类别的候选框执行标准 NMS。"""

    if int(boxes.shape[0]) <= 0:
        return np_module.asarray([], dtype=np_module.int64)
    order = np_module.argsort(scores)[::-1]
    keep_indices: list[int] = []
    while int(order.size) > 0:
        current_index = int(order[0])
        keep_indices.append(current_index)
        if int(order.size) == 1:
            break
        remaining_order = order[1:]
        iou_values = compute_yolox_iou_array(
            box=boxes[current_index],
            boxes=boxes[remaining_order],
            np_module=np_module,
        )
        order = remaining_order[iou_values <= nms_threshold]
    return np_module.asarray(keep_indices, dtype=np_module.int64)


def compute_yolox_iou_array(*, box: Any, boxes: Any, np_module: Any) -> Any:
    """计算单个边界框与一组边界框的 IoU。"""

    x1 = np_module.maximum(box[0], boxes[:, 0])
    y1 = np_module.maximum(box[1], boxes[:, 1])
    x2 = np_module.minimum(box[2], boxes[:, 2])
    y2 = np_module.minimum(box[3], boxes[:, 3])
    intersection_width = np_module.maximum(0.0, x2 - x1)
    intersection_height = np_module.maximum(0.0, y2 - y1)
    intersection_area = intersection_width * intersection_height

    box_area = np_module.maximum(0.0, box[2] - box[0]) * np_module.maximum(
        0.0, box[3] - box[1]
    )
    boxes_area = np_module.maximum(0.0, boxes[:, 2] - boxes[:, 0]) * np_module.maximum(
        0.0,
        boxes[:, 3] - boxes[:, 1],
    )
    union_area = np_module.maximum(box_area + boxes_area - intersection_area, 1e-12)
    return intersection_area / union_area
