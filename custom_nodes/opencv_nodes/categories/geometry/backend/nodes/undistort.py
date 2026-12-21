"""Undistort 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from typing import Any

from amvar_node_sdk.values import build_value_payload, require_value_payload
from amvar_node_sdk.vision_geometry import extract_value_by_path
from amvar_node_sdk.vision_geometry import (
    build_bbox_overlay,
    build_checkbox_control,
    build_debug_panel_interaction,
    build_numeric_control,
)
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.images import (
    build_output_image_payload,
    encode_png_image_bytes,
    load_image_matrix,
)
from .....shared.backend.runtime.validators import (
    normalize_resize_interpolation,
    require_number,
    require_positive_int,
    require_uint8_int,
)
from .....shared.backend.runtime.imports import require_opencv_imports


NODE_TYPE_ID = "custom.opencv.undistort"


def handle_node(request: Invocation) -> dict[str, object]:
    """按标定参数执行镜头畸变矫正。"""

    cv2_module, np_module = require_opencv_imports()
    image_payload, _source_object_key, image_matrix = load_image_matrix(request)
    image_height = int(image_matrix.shape[0])
    image_width = int(image_matrix.shape[1])
    config_object, config_source = _resolve_config_object(request)
    camera_matrix = _normalize_matrix3x3(
        _resolve_config_field_value(
            config_object=config_object,
            field_name="camera_matrix",
            parameter_value=request.vision.parameters.get("camera_matrix"),
        ),
        np_module=np_module,
        field_name="camera_matrix",
    )
    distortion_coefficients = _normalize_distortion_coefficients(
        _resolve_config_field_value(
            config_object=config_object,
            field_name="distortion_coefficients",
            parameter_value=request.vision.parameters.get("distortion_coefficients"),
        ),
        np_module=np_module,
    )
    rectify_matrix_value = _resolve_config_field_value(
        config_object=config_object,
        field_name="rectify_matrix",
        parameter_value=request.vision.parameters.get("rectify_matrix"),
    )
    rectify_matrix = (
        _normalize_matrix3x3(
            rectify_matrix_value, np_module=np_module, field_name="rectify_matrix"
        )
        if rectify_matrix_value is not None and rectify_matrix_value != ""
        else None
    )
    output_width, output_height, output_size_source = _resolve_output_size(
        request,
        config_object=config_object,
        image_width=image_width,
        image_height=image_height,
    )
    use_optimal_new_camera_matrix = _read_bool_config_field(
        config_object=config_object,
        field_name="use_optimal_new_camera_matrix",
        parameter_value=request.vision.parameters.get("use_optimal_new_camera_matrix"),
        default_value=True,
    )
    alpha_value = _read_alpha(
        _resolve_config_field_value(
            config_object=config_object,
            field_name="alpha",
            parameter_value=request.vision.parameters.get("alpha"),
        )
    )
    crop_to_valid_roi = _read_bool_config_field(
        config_object=config_object,
        field_name="crop_to_valid_roi",
        parameter_value=request.vision.parameters.get("crop_to_valid_roi"),
        default_value=False,
    )
    raw_new_camera_matrix = _resolve_config_field_value(
        config_object=config_object,
        field_name="new_camera_matrix",
        parameter_value=request.vision.parameters.get("new_camera_matrix"),
    )

    valid_roi_xywh = [0, 0, int(output_width), int(output_height)]
    new_camera_matrix_source = "camera-matrix"
    if raw_new_camera_matrix is not None and raw_new_camera_matrix != "":
        new_camera_matrix = _normalize_matrix3x3(
            raw_new_camera_matrix,
            np_module=np_module,
            field_name="new_camera_matrix",
        )
        new_camera_matrix_source = "input"
    elif use_optimal_new_camera_matrix:
        optimal_new_camera_matrix, valid_roi = cv2_module.getOptimalNewCameraMatrix(
            camera_matrix,
            distortion_coefficients,
            (image_width, image_height),
            alpha_value,
            (output_width, output_height),
        )
        new_camera_matrix = optimal_new_camera_matrix.astype(
            np_module.float32, copy=False
        )
        valid_roi_xywh = [
            int(valid_roi[0]),
            int(valid_roi[1]),
            int(valid_roi[2]),
            int(valid_roi[3]),
        ]
        new_camera_matrix_source = "optimal"
    else:
        new_camera_matrix = camera_matrix.copy()

    raw_interpolation = request.vision.parameters.get("interpolation")
    interpolation = (
        cv2_module.INTER_LINEAR
        if is_empty_parameter(raw_interpolation)
        else normalize_resize_interpolation(raw_interpolation, cv2_module=cv2_module)
    )
    border_mode = _resolve_border_mode(
        request.vision.parameters.get("border_mode"), cv2_module=cv2_module
    )
    border_value = _read_optional_border_value(
        request.vision.parameters.get("border_value")
    )
    border_value_argument = (
        (border_value, border_value, border_value)
        if len(image_matrix.shape) == 3
        else border_value
    )

    map_x, map_y = cv2_module.initUndistortRectifyMap(
        camera_matrix,
        distortion_coefficients,
        rectify_matrix,
        new_camera_matrix,
        (output_width, output_height),
        cv2_module.CV_32FC1,
    )
    undistorted_image = cv2_module.remap(
        image_matrix,
        map_x,
        map_y,
        interpolation=interpolation,
        borderMode=border_mode,
        borderValue=border_value_argument,
    )
    cropped_output = False
    if crop_to_valid_roi:
        roi_x, roi_y, roi_width, roi_height = valid_roi_xywh
        if roi_width > 0 and roi_height > 0:
            undistorted_image = undistorted_image[
                roi_y : roi_y + roi_height, roi_x : roi_x + roi_width
            ]
            cropped_output = True
        else:
            cropped_output = False

    encoded_image = encode_png_image_bytes(
        request,
        image_matrix=undistorted_image,
        error_message="OpenCV undistort 后无法编码输出图片",
    )
    output_payload = build_output_image_payload(
        request,
        source_payload=image_payload,
        content=encoded_image,
        save_location=request.vision.parameters.get("save_location"),
        variant_name="undistort",
        output_extension=".png",
        width=int(undistorted_image.shape[1]),
        height=int(undistorted_image.shape[0]),
        media_type="image/png",
    )
    summary_payload = {
        "config_source": config_source,
        "image_width": image_width,
        "image_height": image_height,
        "output_width": int(undistorted_image.shape[1]),
        "output_height": int(undistorted_image.shape[0]),
        "requested_output_width": int(output_width),
        "requested_output_height": int(output_height),
        "output_size_source": output_size_source,
        "distortion_coefficient_count": int(distortion_coefficients.size),
        "use_optimal_new_camera_matrix": use_optimal_new_camera_matrix,
        "new_camera_matrix_source": new_camera_matrix_source,
        "alpha": round(float(alpha_value), 4),
        "crop_to_valid_roi": crop_to_valid_roi,
        "cropped_output": cropped_output,
        "valid_roi_xywh": valid_roi_xywh,
        "rectify_matrix_provided": rectify_matrix is not None,
    }
    outputs: dict[str, object] = {
        "image": output_payload,
        "summary": build_value_payload(summary_payload),
    }
    outputs.update(
        _build_undistort_debug_preview(
            request,
            output_payload=output_payload,
            valid_roi_xywh=valid_roi_xywh,
            cropped_output=cropped_output,
            alpha_value=alpha_value,
            crop_to_valid_roi=crop_to_valid_roi,
            use_optimal_new_camera_matrix=use_optimal_new_camera_matrix,
        )
    )
    return outputs


def _build_undistort_debug_preview(
    request: Invocation,
    *,
    output_payload: object,
    valid_roi_xywh: list[int],
    cropped_output: bool,
    alpha_value: float,
    crop_to_valid_roi: bool,
    use_optimal_new_camera_matrix: bool,
) -> dict[str, object]:
    """构建镜头矫正调试预览。

    调试图只在编辑态 Preview Run 且节点参数显式开启时生成，生产 runtime 不会额外编码图片。
    """

    overlays: list[dict[str, object]] = []
    roi_x, roi_y, roi_width, roi_height = valid_roi_xywh
    if not cropped_output and roi_width > 0 and roi_height > 0:
        overlays.append(
            build_bbox_overlay(
                overlay_id="valid_roi",
                label="valid_roi",
                bbox_xyxy=[roi_x, roi_y, roi_x + roi_width, roi_y + roi_height],
                kind="bbox",
                target_parameters=["crop_to_valid_roi"],
                parameters={
                    "crop_to_valid_roi": True,
                },
            )
        )
    return request.vision.panel(
        image_payload=output_payload,
        title="Undistort Result",
        artifact_name="undistort-debug-preview",
        overlays=overlays,
        interaction=build_debug_panel_interaction(
            tools=[],
            controls=[
                build_numeric_control(
                    "alpha",
                    "Alpha",
                    round(float(alpha_value), 4),
                    min_value=0.0,
                    max_value=1.0,
                    step=0.01,
                ),
                build_checkbox_control(
                    "crop_to_valid_roi",
                    "Crop valid ROI",
                    crop_to_valid_roi,
                ),
                build_checkbox_control(
                    "use_optimal_new_camera_matrix",
                    "Optimal camera matrix",
                    use_optimal_new_camera_matrix,
                ),
            ],
        ),
    )


def _resolve_config_object(request: Invocation) -> tuple[dict[str, object] | None, str]:
    """读取可选动态标定配置对象。"""

    raw_config_payload = request.vision.inputs.get("config")
    if raw_config_payload is None:
        return None, "parameters"
    config_payload = require_value_payload(raw_config_payload, field_name="config")
    config_path = _read_optional_text(
        request.vision.parameters.get("config_path"), field_name="config_path"
    )
    resolved_value = (
        extract_value_by_path(root=config_payload["value"], path=config_path)
        if config_path is not None
        else config_payload["value"]
    )
    if not isinstance(resolved_value, dict):
        raise NodeError("undistort 节点的 config 输入必须解析为对象")
    return dict(resolved_value), "input"


def _resolve_config_field_value(
    *,
    config_object: dict[str, object] | None,
    field_name: str,
    parameter_value: object,
) -> object:
    """优先读取 config 输入中的字段，否则回退到节点参数。"""

    if config_object is not None and config_object.get(field_name) is not None:
        return config_object.get(field_name)
    return parameter_value


def _resolve_output_size(
    request: Invocation,
    *,
    config_object: dict[str, object] | None,
    image_width: int,
    image_height: int,
) -> tuple[int, int, str]:
    """解析输出尺寸。"""

    raw_output_width = _resolve_config_field_value(
        config_object=config_object,
        field_name="output_width",
        parameter_value=request.vision.parameters.get("output_width"),
    )
    raw_output_height = _resolve_config_field_value(
        config_object=config_object,
        field_name="output_height",
        parameter_value=request.vision.parameters.get("output_height"),
    )
    if is_empty_parameter(raw_output_width) and is_empty_parameter(raw_output_height):
        return int(image_width), int(image_height), "source-image"
    if is_empty_parameter(raw_output_width):
        return (
            int(image_width),
            require_positive_int(raw_output_height, field_name="output_height"),
            "mixed",
        )
    if is_empty_parameter(raw_output_height):
        return (
            require_positive_int(raw_output_width, field_name="output_width"),
            int(image_height),
            "mixed",
        )
    return (
        require_positive_int(raw_output_width, field_name="output_width"),
        require_positive_int(raw_output_height, field_name="output_height"),
        "config",
    )


def _normalize_matrix3x3(raw_value: object, *, np_module: Any, field_name: str):
    """把 3x3 数值矩阵规范化为 float32 ndarray。"""

    if not isinstance(raw_value, list) or len(raw_value) != 3:
        raise NodeError(f"{field_name} 必须是 3x3 数值矩阵")
    normalized_rows: list[list[float]] = []
    for row_index, row_value in enumerate(raw_value):
        if not isinstance(row_value, list) or len(row_value) != 3:
            raise NodeError(f"{field_name}[{row_index}] 必须是长度为 3 的数组")
        normalized_rows.append(
            [
                require_number(
                    cell_value, field_name=f"{field_name}[{row_index}][{column_index}]"
                )
                for column_index, cell_value in enumerate(row_value)
            ]
        )
    return np_module.array(normalized_rows, dtype=np_module.float32)


def _normalize_distortion_coefficients(raw_value: object, *, np_module: Any):
    """规范化畸变系数数组。"""

    flattened_values = _flatten_numeric_values(
        raw_value, field_name="distortion_coefficients"
    )
    if len(flattened_values) < 4:
        raise NodeError("distortion_coefficients 至少需要 4 个数值")
    return np_module.array(flattened_values, dtype=np_module.float32)


def _flatten_numeric_values(raw_value: object, *, field_name: str) -> list[float]:
    """把一维或浅层二维数值数组压平。"""

    if not isinstance(raw_value, list) or not raw_value:
        raise NodeError(f"{field_name} 必须是非空数值数组")
    flattened_values: list[float] = []
    for item_index, item_value in enumerate(raw_value):
        if isinstance(item_value, list):
            if not item_value:
                raise NodeError(f"{field_name}[{item_index}] 不能为空数组")
            for nested_index, nested_value in enumerate(item_value):
                flattened_values.append(
                    require_number(
                        nested_value,
                        field_name=f"{field_name}[{item_index}][{nested_index}]",
                    )
                )
        else:
            flattened_values.append(
                require_number(item_value, field_name=f"{field_name}[{item_index}]")
            )
    return flattened_values


def _read_bool_config_field(
    *,
    config_object: dict[str, object] | None,
    field_name: str,
    parameter_value: object,
    default_value: bool,
) -> bool:
    """读取布尔配置项。"""

    raw_value = _resolve_config_field_value(
        config_object=config_object,
        field_name=field_name,
        parameter_value=parameter_value,
    )
    if is_empty_parameter(raw_value):
        return bool(default_value)
    if not isinstance(raw_value, bool):
        raise NodeError(f"{field_name} 必须是布尔值")
    return raw_value


def _read_alpha(raw_value: object) -> float:
    """读取 optimal camera matrix 的 alpha。"""

    if is_empty_parameter(raw_value):
        return 0.0
    alpha_value = require_number(raw_value, field_name="alpha")
    if alpha_value < 0.0 or alpha_value > 1.0:
        raise NodeError("alpha 必须在 0 到 1 之间")
    return float(alpha_value)


def _resolve_border_mode(raw_value: object, *, cv2_module) -> int:
    """解析边界填充模式。"""

    if is_empty_parameter(raw_value):
        return cv2_module.BORDER_CONSTANT
    if not isinstance(raw_value, str):
        raise NodeError("border_mode 必须是字符串")
    normalized_value = raw_value.strip().lower()
    if normalized_value == "constant":
        return cv2_module.BORDER_CONSTANT
    if normalized_value == "replicate":
        return cv2_module.BORDER_REPLICATE
    if normalized_value == "reflect":
        return cv2_module.BORDER_REFLECT
    if normalized_value == "reflect101":
        return cv2_module.BORDER_REFLECT_101
    if normalized_value == "wrap":
        return cv2_module.BORDER_WRAP
    raise NodeError(
        "border_mode 仅支持 constant、replicate、reflect、reflect101 或 wrap"
    )


def _read_optional_border_value(raw_value: object) -> int:
    """读取边界填充值。"""

    if is_empty_parameter(raw_value):
        return 0
    return require_uint8_int(raw_value, field_name="border_value")


def _read_optional_text(raw_value: object, *, field_name: str) -> str | None:
    """读取可选文本参数。"""

    if is_empty_parameter(raw_value):
        return None
    if not isinstance(raw_value, str):
        raise NodeError(f"{field_name} 必须是字符串")
    normalized_value = raw_value.strip()
    return normalized_value or None
