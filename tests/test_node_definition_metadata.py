"""节点 Schema 补全的内容、隔离与复制复杂度回归。"""

from copy import deepcopy

import pytest

from backend.nodes import definition_metadata as metadata


def _containers(value: object) -> set[int]:
    """收集可变容器身份，验证结果没有借用原始目录的嵌套对象。"""
    if isinstance(value, dict):
        return {id(value)}.union(*(_containers(item) for item in value.values()))
    if isinstance(value, list):
        return {id(value)}.union(*(_containers(item) for item in value))
    return set()


@pytest.mark.parametrize("composition", ["allOf", "anyOf", "oneOf", "prefixItems"])
def test_schema_enrichment_preserves_content_and_detaches_nested_values(composition):
    """已知子 Schema 补齐说明，未知关键字只复制；任何可变值都不能回写原目录。"""
    schema = {
        "type": "object", "required": ["url", 3],
        "properties": {
            "url": {"type": "string", "default": "local"},
            "values": {
                "title": " 自定义 ", "description": "保留人工说明",
                "items": {"properties": {"confidence": {"type": "number", "minimum": 0}}},
                composition: [{"properties": {"enabled": {"type": "boolean"}}}, False, [1]],
                "default": [{"raw": [1]}], "enum": [[{"a": 2}]],
            },
            "flag": True,
            9: {"properties": {"untouched": {}}},
        },
        "$defs": {"raw": {"properties": {"untouched": {}}}},
        "x-extension": [{"properties": {"untouched": {}}}],
    }
    before = deepcopy(schema)
    result = metadata._enrich_schema_node(schema)
    assert schema == before
    assert not (_containers(schema) & _containers(result))
    assert result["properties"]["url"]["title"] == "请求地址"
    assert "必填参数" in result["properties"]["url"]["description"]
    values = result["properties"]["values"]
    assert values["title"] == "自定义"
    assert values["description"] == "保留人工说明"
    assert values["items"]["properties"]["confidence"]["title"] == "置信度"
    assert values[composition][0]["properties"]["enabled"]["title"] == "是否启用"
    assert values[composition][1:] == [False, [1]]
    assert values["default"] == before["properties"]["values"]["default"]
    assert result["properties"][9] == before["properties"][9]
    assert result["$defs"] == before["$defs"]
    assert result["x-extension"] == before["x-extension"]
    values["default"][0]["raw"].append(2)
    assert schema == before


def test_nested_schema_copy_work_grows_linearly(monkeypatch):
    """嵌套深度翻倍时复制工作近似翻倍，不为每一级重复复制全部后代。"""
    calls = 0
    original = metadata._copy_schema_value

    def counted(value):
        """统计实际复制访问次数，不使用受主机负载影响的时间阈值。"""
        nonlocal calls
        calls += 1
        return original(value)

    monkeypatch.setattr(metadata, "_copy_schema_value", counted)
    totals = []
    for depth in (12, 24):
        schema = {"type": "string"}
        for _ in range(depth):
            schema = {"type": "object", "properties": {"value": schema}, "default": [0]}
        calls = 0
        metadata._enrich_schema_node(schema)
        totals.append(calls)
    assert totals[0] > 0
    assert totals[1] <= 2 * totals[0] + 2
