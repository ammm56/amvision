"""PLC 统一节点目录生成器。"""

from __future__ import annotations

import json
from pathlib import Path

from amvar_node_sdk.device_catalog import connection_node, operation_node
from ..backend.device import DRIVER, READ, WRITE

from backend.contracts.nodes.node_pack_manifest import CustomNodeCatalogDocument
from backend.contracts.workflows.workflow_graph import validate_node_definition_catalog
from backend.nodes.core_catalog import get_core_workflow_payload_contracts
from custom_nodes.plc_nodes.protocols.modbus_tcp.workflow.catalog_builder import (
    build_custom_node_catalog_payload as build_modbus_tcp_catalog_payload,
)


NODE_PACK_ID = "plc.nodes"
NODE_PACK_VERSION = "0.1.10"


def get_workflow_dir() -> Path:
    """返回 PLC 统一 workflow 目录。"""

    return Path(__file__).resolve().parent


def _read_category(node_type_id: str) -> str:
    """根据稳定节点类型返回 PLC 分类。"""

    if node_type_id.endswith("read-value"):
        return "plc.modbus_tcp.read"
    if node_type_id.endswith("wait-condition"):
        return "plc.modbus_tcp.wait"
    return "plc.modbus_tcp.write"


def _device_schema() -> dict:
    """登记和编辑共用的公开协议约束，不加载通信驱动。"""
    def integer(title, lower, upper, default=None):
        """生成带上下限的整数字段。"""
        return {"type": "integer", "title": title, "minimum": lower, "maximum": upper,
                **({"default": default} if default is not None else {})}

    def limit(areas, maximum):
        """按地址区限制单次长度。"""
        return {
            "if": {"required": ["area"], "properties": {"area": {"enum": areas}}},
            "then": {"properties": {"count": {"maximum": maximum}}},
        }

    return {
        "title": "Modbus TCP",
        "connection": {
            "type": "object", "required": ["host"], "additionalProperties": False,
            "properties": {
                "host": {"type": "string", "title": "设备 IP", "format": "device-ip"},
                "port": integer("端口", 1, 65535, 502),
                "timeout_seconds": {"title": "通信超时（秒）", "type": "number",
                                    "exclusiveMinimum": 0, "maximum": 60, "default": 3},
                "retries": integer("读取重试次数", 0, 5, 1),
            },
        },
        "channel": {
            "type": "object", "required": ["address"], "additionalProperties": False,
            "properties": {
                "unit_id": integer("站号", 1, 255, 1),
                "area": {"type": "string", "title": "地址区", "default": "holding_register",
                         "enum": ["holding_register", "input_register", "coil", "discrete_input"],
                         "enum_titles": ["保持寄存器", "输入寄存器", "线圈", "离散输入"]},
                "address": integer("起始地址（从 0 开始）", 0, 65535),
                "count": integer("连续点数", 1, 2000, 1),
            },
        },
        "span": {"start": "address", "length": "count", "end": 65536},
        "actions": {
            "read": {**limit(["coil", "discrete_input"], 2000),
                     "else": {"properties": {"count": {"maximum": 125}}}},
            "write": {"properties": {"area": {"enum": ["coil", "holding_register"]},
                                     "count": {"maximum": 123}}, **limit(["coil"], 1)},
        },
    }


def build_custom_node_catalog_document() -> CustomNodeCatalogDocument:
    """合并 PLC 协议目录。"""

    payload = build_modbus_tcp_catalog_payload()
    definitions: list[dict[str, object]] = []
    for raw_definition in payload["node_definitions"]:
        definition = dict(raw_definition)
        node_type_id = str(definition["node_type_id"])
        definition["node_pack_id"] = NODE_PACK_ID
        definition["node_pack_version"] = NODE_PACK_VERSION
        definition["category"] = _read_category(node_type_id)
        definitions.append(definition)

    manifest = json.loads((get_workflow_dir().parent / "manifest.json").read_bytes())
    definitions.append(connection_node(
        manifest, title="Modbus TCP 连接", driver=DRIVER, category="plc.modbus_tcp.connection", schema=_device_schema(),
    ))
    for node_type, action, title in ((READ, "read", "读取 PLC 测点"), (WRITE, "write", "写入 PLC 测点")):
        definitions.append(operation_node(
            manifest, node_type=node_type, title=title, driver=DRIVER,
            category=f"plc.modbus_tcp.{action}", action=action,
        ))
    document = CustomNodeCatalogDocument.model_validate(
        {
            **payload,
            "node_definitions": definitions,
            "metadata": {
                "categoryRoot": "plc",
                "protocolLayout": "protocols/<protocol>",
                "protocols": ["modbus-tcp"],
            },
        }
    )
    validate_node_definition_catalog(
        node_definitions=document.node_definitions,
        payload_contracts=get_core_workflow_payload_contracts()
        + document.payload_contracts,
    )
    return document


def write_custom_node_catalog() -> Path:
    """生成 PLC 统一 catalog.json。"""

    catalog_path = get_workflow_dir() / "catalog.json"
    catalog_path.write_text(
        json.dumps(
            build_custom_node_catalog_document().model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return catalog_path
