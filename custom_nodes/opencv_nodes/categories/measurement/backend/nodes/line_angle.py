"""Line Angle 节点实现。"""

from __future__ import annotations

from amvar_node_sdk.vision_geometry import is_empty_parameter

from amvar_node_sdk.values import build_value_payload
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation
from .....shared.backend.runtime.payloads import require_lines_payload
from .....shared.backend.runtime.validators import (
    require_number,
    require_positive_int,
)
from .....shared.backend.runtime.geometry import select_line_item


NODE_TYPE_ID = "custom.opencv.line-angle"


def _read_line_strategy(raw_value: object) -> str:
    """读取 line 选择策略。"""

    if is_empty_parameter(raw_value):
        return "longest"
    if not isinstance(raw_value, str):
        raise NodeError("line_strategy 必须是字符串")
    normalized_value = raw_value.strip().lower()
    if normalized_value not in {"first", "longest", "shortest", "line-index"}:
        raise NodeError("line_strategy 不在支持的列表中")
    return normalized_value


def _read_optional_line_index(raw_value: object) -> int | None:
    """读取可选 line_index。"""

    if is_empty_parameter(raw_value):
        return None
    return require_positive_int(raw_value, field_name="line_index")


def _read_optional_reference_angle(raw_value: object) -> float | None:
    """读取可选参考角度。"""

    if is_empty_parameter(raw_value):
        return None
    return float(require_number(raw_value, field_name="reference_angle_deg"))


def _read_output_metric(raw_value: object, *, reference_angle_deg: float | None) -> str:
    """读取输出指标类型。"""

    if is_empty_parameter(raw_value):
        return "delta_angle_deg" if reference_angle_deg is not None else "angle_deg"
    if not isinstance(raw_value, str):
        raise NodeError("output_metric 必须是字符串")
    normalized_value = raw_value.strip().lower()
    if normalized_value not in {"angle_deg", "abs_angle_deg", "delta_angle_deg"}:
        raise NodeError(
            "output_metric 仅支持 angle_deg、abs_angle_deg 或 delta_angle_deg"
        )
    if normalized_value == "delta_angle_deg" and reference_angle_deg is None:
        raise NodeError(
            "output_metric 为 delta_angle_deg 时必须提供 reference_angle_deg"
        )
    return normalized_value


def _normalize_reference_delta(angle_deg: float, reference_angle_deg: float) -> float:
    """计算无方向语义下的最小角度偏差。"""

    delta_angle = abs(float(angle_deg - reference_angle_deg)) % 180.0
    if delta_angle > 90.0:
        delta_angle = 180.0 - delta_angle
    return round(float(delta_angle), 4)


def handle_node(request: Invocation) -> dict[str, object]:
    """读取选中直线的方向角或相对角度偏差。"""

    lines_payload = require_lines_payload(request.vision.inputs.get("lines"))
    line_strategy = _read_line_strategy(request.vision.parameters.get("line_strategy"))
    line_index = _read_optional_line_index(request.vision.parameters.get("line_index"))
    reference_angle_deg = _read_optional_reference_angle(
        request.vision.parameters.get("reference_angle_deg")
    )
    output_metric = _read_output_metric(
        request.vision.parameters.get("output_metric"),
        reference_angle_deg=reference_angle_deg,
    )
    selected_line = select_line_item(
        lines_payload["items"],
        strategy=line_strategy,
        line_index=line_index,
    )
    angle_deg = round(float(selected_line["angle_deg"]), 4)
    abs_angle_deg = round(abs(angle_deg), 4)
    delta_angle_deg = (
        _normalize_reference_delta(angle_deg, reference_angle_deg)
        if reference_angle_deg is not None
        else None
    )
    measured_value = {
        "angle_deg": angle_deg,
        "abs_angle_deg": abs_angle_deg,
        "delta_angle_deg": delta_angle_deg,
    }[output_metric]
    if measured_value is None:
        raise NodeError("当前输出指标缺少参考角度")
    return {
        "value": build_value_payload(round(float(measured_value), 4)),
        "summary": build_value_payload(
            {
                "line_count": len(lines_payload["items"]),
                "selected_line_index": int(selected_line["line_index"]),
                "line_strategy": line_strategy,
                "output_metric": output_metric,
                "angle_deg": angle_deg,
                "abs_angle_deg": abs_angle_deg,
                "reference_angle_deg": round(reference_angle_deg, 4)
                if reference_angle_deg is not None
                else None,
                "delta_angle_deg": delta_angle_deg,
                "line_length_pixels": round(float(selected_line["length_pixels"]), 4),
            }
        ),
    }
