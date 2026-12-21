"""工业结果/报警对象节点共享 helper。"""

from __future__ import annotations

from pydantic import ValidationError

from amvar_node_sdk.cloud.contracts.inspection import InspectionRecord
from backend.nodes.core_nodes.support.logic import require_value_payload
from backend.nodes.runtime_support import require_image_payload
from backend.nodes.video_runtime_support import require_video_payload
from backend.service.application.errors import InvalidRequestError


def require_result_record_payload(raw_value: object, *, field_name: str = "result") -> dict[str, object]:
    """各输出端统一验证记录，不接受旧 ok_ng/ok 或未知状态。"""
    try:
        record = InspectionRecord.model_validate(raw_value)
    except ValidationError as exc:
        raise InvalidRequestError(f"{field_name} 不是合法的三态结果记录: {exc}") from exc
    result = record.model_dump(mode="json", exclude_none=True)
    if record.alarm is not None:
        result["alarm"] = require_alarm_record_payload(record.alarm)
    if record.image is not None:
        result["image"] = require_image_payload(record.image)
    if record.video is not None:
        result["video"] = require_video_payload(record.video)
    return result


def read_optional_value_input(raw_payload: object, *, field_name: str) -> object | None:
    """读取可选 value.v1 输入。"""

    if raw_payload is None:
        return None
    return require_value_payload(raw_payload, field_name=field_name)["value"]


def read_optional_reason_input(raw_payload: object) -> str | None:
    """读取可选 reason 输入。"""

    if raw_payload is None:
        return None
    reason_value = require_value_payload(raw_payload, field_name="reason")["value"]
    if not isinstance(reason_value, str) or not reason_value.strip():
        raise InvalidRequestError("reason 输入必须是非空字符串")
    return reason_value.strip()


def require_alarm_record_payload(payload: object, *, field_name: str = "alarm") -> dict[str, object]:
    """校验 alarm-record.v1 payload。"""

    if not isinstance(payload, dict):
        raise InvalidRequestError(f"{field_name} payload 必须是对象")
    active_value = payload.get("active")
    level_value = payload.get("level")
    message_value = payload.get("message")
    if not isinstance(active_value, bool):
        raise InvalidRequestError(f"{field_name}.active 必须是布尔值")
    if not isinstance(level_value, str) or level_value.strip().lower() not in {"info", "warning", "error", "critical"}:
        raise InvalidRequestError(f"{field_name}.level 仅支持 info/warning/error/critical")
    if not isinstance(message_value, str) or not message_value.strip():
        raise InvalidRequestError(f"{field_name}.message 必须是非空字符串")
    normalized_payload: dict[str, object] = {
        "active": active_value,
        "level": level_value.strip().lower(),
        "message": message_value.strip(),
    }
    code_value = payload.get("code")
    if code_value is not None:
        if not isinstance(code_value, str) or not code_value.strip():
            raise InvalidRequestError(f"{field_name}.code 必须是非空字符串")
        normalized_payload["code"] = code_value.strip()
    if "metrics" in payload:
        normalized_payload["metrics"] = payload.get("metrics")
    metadata_value = payload.get("metadata")
    if metadata_value is not None:
        if not isinstance(metadata_value, dict):
            raise InvalidRequestError(f"{field_name}.metadata 必须是对象")
        normalized_payload["metadata"] = dict(metadata_value)
    image_value = payload.get("image")
    if image_value is not None:
        normalized_payload["image"] = require_image_payload(image_value)
    video_value = payload.get("video")
    if video_value is not None:
        normalized_payload["video"] = require_video_payload(video_value)
    return normalized_payload


def build_result_record_payload(
    *,
    state: str,
    metrics_value: object | None = None,
    conditions_value: object | None = None,
    reason_value: str | None = None,
    metadata_value: object | None = None,
    alarm_payload: object | None = None,
    image_payload: object | None = None,
    video_payload: object | None = None,
) -> dict[str, object]:
    """组装统一的 result-record.v1 payload。"""

    result_payload: dict[str, object] = {
        "format_id": "amvision.result-record.v1",
        "state": state,
        "passed": state == "ok",
    }
    if reason_value is not None:
        result_payload["reason"] = reason_value
    if metrics_value is not None:
        result_payload["metrics"] = metrics_value
    if conditions_value is not None:
        result_payload["conditions"] = conditions_value
    if metadata_value is not None:
        result_payload["metadata"] = metadata_value
    if alarm_payload is not None:
        result_payload["alarm"] = require_alarm_record_payload(alarm_payload)
    if image_payload is not None:
        result_payload["image"] = require_image_payload(image_payload)
    if video_payload is not None:
        result_payload["video"] = require_video_payload(video_payload)
    return require_result_record_payload(result_payload)


__all__ = [
    "build_result_record_payload",
    "read_optional_reason_input",
    "read_optional_value_input",
    "require_alarm_record_payload",
    "require_result_record_payload",
]
