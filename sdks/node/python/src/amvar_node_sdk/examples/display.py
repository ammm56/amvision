"""离线打包一个可接入 SDK 事件的数值显示节点。"""

import sys
from pathlib import Path

from amvar_node_sdk.operations import Display
from amvar_node_sdk.packaging import build_backend, json_bytes

_RUNTIME = b'''from amvar_node_sdk.values import require_value_payload


def execute(request):
    value = require_value_payload(request.inputs["reading"])["value"]
    return {"body": {"type": "value-preview", "value": value,
                     "title": request.parameters.get("title", "Reading")}}


def register(context):
    context.register_python_callable("custom.example.reading", execute)
'''


def build(destination: Path) -> Path:
    """根据公开的端口、参数、输出和显示声明创建独立安装包。"""
    manifest = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": "example.reading",
        "module": "example_reading",
        "sdk": ">=1.2,<2",
        "version": "1.0.0",
        "displayName": "测量读数",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node"],
        "entrypoints": {"backend": "custom_nodes.example_reading.runtime:register"},
        "compatibility": {"api": ">=0.1,<1", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 5, "maxSeconds": 10},
        "customNodeCatalogPath": "catalog.json",
    }
    node = {
        "node_type_id": "custom.example.reading",
        "display_name": manifest["displayName"],
        "category": "example.measure",
        "implementation_kind": "custom-node",
        "runtime_kind": "python-callable",
        "version": manifest["version"],
        "node_pack_id": manifest["id"],
        "node_pack_version": manifest["version"],
        "parameter_schema": {
            "type": "object",
            "properties": {"title": {"type": "string", "title": "标题", "maxLength": 64}},
            "additionalProperties": False,
        },
        "input_ports": [{"name": "reading", "display_name": "读数", "payload_type_id": "value.v1"}],
        "output_ports": [{"name": "body", "display_name": "显示", "payload_type_id": "response-body.v1"}],
        "capability_tags": ["ui.preview"],
        "metadata": Display("value-preview").metadata(),
    }
    return build_backend(
        destination / "example.reading.zip",
        publisher="example-tools",
        release="reading-1",
        manifest=manifest,
        files={"catalog.json": json_bytes({"node_definitions": [node]}), "runtime.py": _RUNTIME},
    )


if __name__ == "__main__":
    build(Path(sys.argv[1]))
