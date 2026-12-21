"""节点读写 JSON 值的公共工具，不依赖宿主实现。"""

from collections.abc import Mapping
from math import isfinite


class NodeError(ValueError):
    """包内验证失败。诊断上下文仅在包内使用，不回传宿主响应。"""

    def __init__(self, message: str, *, code: str | None = None, details: Mapping[str, object] | None = None):
        super().__init__(message)
        self.details = details or {}
        self.code = code


def plain_json(value: object) -> object:
    """复制只读参数或输入，拒绝图像视图、非有限数值及非文本键。"""
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float and isfinite(value):
        return value
    if isinstance(value, Mapping) and all(type(k) is str for k in value):
        return {k: plain_json(v) for k, v in value.items()}
    if type(value) in (tuple, list):
        return [plain_json(v) for v in value]
    raise NodeError("需要 JSON 值")


def build_value_payload(value: object) -> dict[str, object]:
    """构造 value.v1 端口值。"""
    return {"value": plain_json(value)}


def require_value_payload(payload: object, *, field_name: str = "value") -> dict[str, object]:
    """读取 value.v1 端口，区分字段缺失与显式 null。"""
    if not isinstance(payload, Mapping) or "value" not in payload:
        raise NodeError(f"{field_name} 必须包含 value 字段")
    return build_value_payload(payload["value"])


def try_extract_value_by_path(*, root: object, path: str) -> tuple[bool, object]:
    """按点分路径读取对象或数组。空路径表示整个输入。"""
    current = root
    if path.strip():
        for name in map(str.strip, path.strip().split(".")):
            if not name:
                raise NodeError("字段提取路径不能包含空段")
            if isinstance(current, Mapping) and name in current:
                current = current[name]
            elif isinstance(current, (list, tuple)) and name.isdecimal() and int(name) < len(current):
                current = current[int(name)]
            else:
                return False, None
    return True, plain_json(current)


def build_boolean_payload(value: bool) -> dict[str, bool]:
    """构造布尔端口值，禁止非布尔值隐式转换。"""
    if not isinstance(value, bool):
        raise ValueError("布尔端口缺少布尔值")
    return {"value": value}
