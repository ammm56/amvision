"""离线打包一个可接入 SDK 事件的现场数值输入节点。"""

import sys
from pathlib import Path

from amvar_node_sdk.operations import Display
from amvar_node_sdk.packaging import backend_digest, build_distribution, json_bytes

_RUNTIME = b'''from amvar_node_sdk.values import build_value_payload, require_value_payload


def execute(request):
    value = require_value_payload(request.inputs["reading"])["value"]
    if type(value) not in (int, float) or not 0 <= value <= 8192:
        raise ValueError("Reading must be between 0 and 8192")
    value += request.parameters.get("offset", 0)
    return {"value": build_value_payload(value), "body": {"type": "value-preview", "value": value,
                     "title": request.parameters.get("title", "Reading")}}


def register(context):
    context.register_python_callable("custom.example.vue-meter", execute)
'''


def build(directory: Path, destination: Path) -> Path:
    """根据公开的端口、参数、输出和显示声明创建独立安装包。"""
    manifest = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": "example.vue-meter",
        "module": "example_vue_meter",
        "sdk": ">=1.2,<2",
        "version": "1.0.0",
        "displayName": "Vue 读数校正",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node"],
        "entrypoints": {"backend": "custom_nodes.example_vue_meter.runtime:register"},
        "compatibility": {"api": ">=0.1,<1", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 5, "maxSeconds": 10},
        "customNodeCatalogPath": "catalog.json",
    }
    node = {
        "node_type_id": "custom.example.vue-meter",
        "display_name": manifest["displayName"],
        "category": "example.measure",
        "implementation_kind": "custom-node",
        "runtime_kind": "python-callable",
        "version": manifest["version"],
        "node_pack_id": manifest["id"],
        "node_pack_version": manifest["version"],
        "parameter_schema": {
            "type": "object",
            "properties": {"offset": {"type": "number", "title": "修正量", "default": 0},
                           "title": {"type": "string", "title": "标题", "maxLength": 64}},
            "additionalProperties": False,
        },
        "input_ports": [{"name": "reading", "display_name": "读数", "payload_type_id": "value.v1"}],
        "output_ports": [{"name": "body", "display_name": "显示", "payload_type_id": "response-body.v1"},
                         {"name": "value", "display_name": "修正值", "payload_type_id": "value.v1"}],
        "capability_tags": ["ui.preview"],
        "metadata": Display("value-preview", widget="number", event_input="reading").metadata(),
    }
    files = {"catalog.json": json_bytes({"node_definitions": [node]}), "runtime.py": _RUNTIME}
    return build_distribution(
        destination / "example.vue-meter.zip",
        publisher="example-tools",
        release="vue-meter-1",
        manifest=manifest,
        files=files,
        extension={
            "format_id": "amvision.node-pack-ui.v1",
            "id": manifest["id"],
            "version": manifest["version"],
            "workbenchApi": ">=1.2,<2",
            "backend": {
                "versionRange": "==" + manifest["version"],
                "match": "content",
                "contentSha256": [backend_digest(manifest, files)],
            },
            "hostCapabilities": ["widget.send"],
            "contributions": [
                {"kind": kind, "nodeType": node["node_type_id"], "exportId": "meter"}
                for kind in ("appWidget", "previewDisplay", "resultView")
            ],
        },
        entry=(directory / "index.mjs").read_bytes(),
        style=(directory / "style.css").read_bytes(),
    )


if __name__ == "__main__":
    print(build(Path(sys.argv[1]), Path(sys.argv[2])))
