"""节点 SDK 的 JSON 复制边界与短期对象释放。"""

from types import MappingProxyType
from weakref import ref

import pytest

from backend.service.application.workflows import node_sdk_adapter as adapter


def test_copy_releases_per_call_state_and_detaches_shared_children(monkeypatch):
    """复制返回即释放计数器，无需等待循环回收；重复子树也要各自断开引用。"""
    references = []

    class TrackedCopier(adapter._JsonCopier):
        """仅在测试中允许弱引用，避免探针延长计数器寿命。"""

        def __init__(self, max_items):
            """记录本次复制状态的弱引用。"""
            super().__init__(max_items)
            references.append(ref(self))

    monkeypatch.setattr(adapter, "_JsonCopier", TrackedCopier)
    shared = {"number": [1, None, True]}
    source = MappingProxyType({"items": (shared, shared)})
    for index in range(10):
        copied = adapter._json_value(source)
        assert len(references) == index + 1
        assert references[-1]() is None
        assert copied == {"items": [shared, shared]}
        copied["items"][0]["number"].clear()
        assert copied["items"][1]["number"] == shared["number"] == [1, None, True]


def test_copy_limits_apply_to_whole_tree_and_reset_between_calls():
    """根和两个子数组合计三项，最后一个叶子可恰好占满第 65536 项。"""
    tree = [[0] * 32766, [1] * 32767]
    assert adapter._json_value(tree) == tree
    tree[1].append(1)
    with pytest.raises(ValueError, match="过深或过大"):
        adapter._json_value(tree)
    nested = 0
    for _ in range(32):
        nested = [nested]
    assert adapter._json_value(nested) == nested
    with pytest.raises(ValueError, match="过深或过大"):
        adapter._json_value([nested])
    cycle = []
    cycle.append(cycle)
    with pytest.raises(ValueError, match="过深或过大"):
        adapter._json_value(cycle)


def test_copy_checks_encoded_size_and_rejects_unsupported_values():
    """按 UTF-8 字节和 JSON 引号计算上限，拒绝私有类型、非字符串键和非有限数。"""
    at_limit = "测" * 349524 + "ab"
    assert adapter._json_value(at_limit) == at_limit
    with pytest.raises(ValueError, match="大小限制"):
        adapter._json_value(at_limit + "c")
    for value in (object(), {1: True}, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            adapter._json_value(value)


def test_numeric_preview_batches_keep_json_guards():
    """大数组仍需校验深度、非有限数和可变子项。"""
    values = [None, 1, 2.5] * 200
    result = adapter._json_value(values)
    assert result == values and result is not values
    with pytest.raises(ValueError):
        adapter._json_value([*values, float("inf")])
    nested = values
    for _ in range(32):
        nested = [nested]
    with pytest.raises(ValueError, match="过深"):
        adapter._json_value(nested)
    child = [3]
    assert adapter._json_value([*values, child])[-1] is not child
