"""二维计量的标量结果序列化。"""

from .contracts import NumericTable


def numeric_table_to_value(table: NumericTable) -> dict:
    """显式转换成可供 Extract Value Field/Value Display 使用的普通值对象。"""
    return {
        "observation_id": table.observation_id,
        "values": {item.item_id: item.value for item in table.items},
        "items": [item.model_dump(mode="json") for item in table.items],
    }
