"""轮询条件按同类数值或文本比较。"""

import operator

from amvar_node_sdk.values import NodeError


def compare_values(*, left_value, right_value, operator):
    """布尔值只允许等于和不等于比较。"""
    key = operator.strip().lower()
    if key in ("eq", "="):
        return left_value == right_value
    if key in ("ne", "!="):
        return left_value != right_value
    if key not in _RELATIONS or not (
        all(type(item) in (int, float) for item in (left_value, right_value))
        or all(type(item) is str for item in (left_value, right_value))
    ):
        raise NodeError("不支持的条件比较")
    return _RELATIONS[key](left_value, right_value)


_RELATIONS = {
    "lt": operator.lt,
    "<": operator.lt,
    "le": operator.le,
    "<=": operator.le,
    "gt": operator.gt,
    ">": operator.gt,
    "ge": operator.ge,
    ">=": operator.ge,
}
