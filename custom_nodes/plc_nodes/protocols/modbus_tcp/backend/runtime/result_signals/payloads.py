"""PLC Modbus TCP 结果信号回写输入 payload 校验。"""

from __future__ import annotations

from amvar_node_sdk.values import plain_json

from ..errors import NodeError


def require_result_record_payload(
    raw_payload: object,
    *,
    field_name: str,
    node_name: str,
) -> dict[str, object]:
    """校验并规范化 result-record 输入。"""

    record = plain_json(raw_payload)
    if not isinstance(record, dict) or record.get("format_id") != "amvision.result-record.v1":
        raise NodeError(f"{node_name} 的 {field_name} 输入必须是 result-record 对象")
    state = record.get("state")
    if state not in ("ok", "ng", "invalid") or record.get("passed") is not (
        state == "ok"
    ):
        raise NodeError("无效的检测结果状态")
    if state == "invalid" and not str(record.get("reason") or "").strip():
        raise NodeError("无法判定的记录必须说明原因")
    return record


def require_alarm_record_payload(payload, *, field_name):
    """写入前再次核对告警的关键字段。"""
    alarm = plain_json(payload)
    if (
        not isinstance(alarm, dict)
        or type(alarm.get("active")) is not bool
        or alarm.get("level") not in ("info", "warning", "error", "critical")
        or not isinstance(alarm.get("message"), str)
        or not alarm["message"].strip()
    ):
        raise NodeError(f"{field_name} 告警无效")
    return alarm


def read_effective_alarm_payload(
    *,
    explicit_alarm_payload: object,
    result_payload: dict[str, object],
    node_name: str,
) -> dict[str, object] | None:
    """读取信号回写实际使用的 alarm-record。"""

    if explicit_alarm_payload is not None:
        return require_alarm_record_payload(explicit_alarm_payload, field_name="alarm")
    result_alarm_payload = result_payload.get("alarm")
    if result_alarm_payload is None:
        return None
    return require_alarm_record_payload(result_alarm_payload, field_name="result.alarm")
