"""生成离线工作台示例。用法为 python -m amvar_node_sdk.examples.workbench 目标目录。"""

import argparse
from pathlib import Path

from amvar_node_sdk.packaging import (
    backend_digest,
    build_distribution,
    build_ui,
    json_bytes,
)

PACK = "example.station"
NODE = "custom.example.station"
PUBLISHER = "example-tools"
ASSETS = Path(__file__).with_name("workbench_assets")

_RUNTIME = b"""from amvar_node_sdk import Invocation, Registrar


def execute(request: Invocation):
    request.control.checkpoint()
    bias = request.parameters.get("bias_mm", 0)
    return {"reading": {"mm": 20.0 + bias, "bias_mm": bias}}


def register(context: Registrar):
    context.register_python_callable("custom.example.station", execute)
"""


def backend(version: str) -> tuple[dict, dict[str, bytes]]:
    """构造一个不使用设备的量规节点，输入为可编辑的毫米补偿值。"""
    manifest = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": PACK,
        "version": version,
        "module": "example_station",
        "sdk": ">=1,<2",
        "displayName": "量规示例",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node"],
        "entrypoints": {"backend": "custom_nodes.example_station.runtime:register"},
        "compatibility": {"api": ">=0.1,<1", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 10, "maxSeconds": 20},
        "customNodeCatalogPath": "catalog.json",
    }
    payload = "example.station.reading.v1"
    node = {
        "node_type_id": NODE,
        "display_name": "量规读数",
        "category": "example.measure",
        "description": "用 20 mm 标准值和配置的补偿量模拟读数。",
        "implementation_kind": "custom-node",
        "runtime_kind": "python-callable",
        "version": version,
        "node_pack_id": PACK,
        "node_pack_version": version,
        "parameter_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "bias_mm": {
                    "title": "补偿量 (mm)",
                    "type": "number",
                    "minimum": -5,
                    "maximum": 5,
                    "multipleOf": 0.25,
                    "default": 0,
                },
            },
        },
        "output_ports": [
            {"name": "reading", "display_name": "读数", "payload_type_id": payload}
        ],
    }
    catalog = {
        "node_definitions": [node],
        "payload_contracts": [
            {
                "payload_type_id": payload,
                "display_name": "量规读数",
                "transport_kind": "inline-json",
                "json_schema": {
                    "type": "object",
                    "properties": {
                        "mm": {"type": "number"},
                        "bias_mm": {"type": "number"},
                    },
                    "required": ["mm", "bias_mm"],
                    "additionalProperties": False,
                },
            }
        ],
    }
    return manifest, {"catalog.json": json_bytes(catalog), "runtime.py": _RUNTIME}


def interface(version: str, digests: list[str], *, declarative: bool = False) -> dict:
    """界面明确列出可配对的后端。最后一个版本仅嵌入宿主面板，不带可执行文件。"""
    declaration = {
        "format_id": "amvision.node-pack-ui.v1",
        "id": PACK,
        "version": version,
        "workbenchApi": ">=1,<2",
        "hostCapabilities": ["deployments.select"],
        "backend": {
            "versionRange": ">=1,<2",
            "match": "content",
            "contentSha256": digests,
        },
        "pages": [
            {
                "id": "deployments",
                "title": "部署选择",
                "scopes": ["models:read"],
                "panel": "deployments.select",
                "options": {"taskType": "detection"},
            }
        ],
    }
    if not declarative:
        declaration["hostCapabilities"].append("workflows.editor.open")
        declaration["pages"].insert(
            0,
            {
                "id": "calibration",
                "title": "量规校验",
                "group": "工位工具",
                "exportId": "station",
            },
        )
        declaration["contributions"] = [
            {
                "kind": "parameterEditor",
                "nodeType": NODE,
                "parameter": "bias_mm",
                "exportId": "bias",
            },
            {"kind": "resultView", "nodeType": NODE, "exportId": "reading"},
            {"kind": "previewDisplay", "nodeType": NODE, "exportId": "reading"},
        ]
    return declaration


def build(destination: Path) -> dict[str, Path]:
    """各文件独立导入，两个界面版本与两个后端版本均能配对。"""
    parts = [backend(version) for version in ("1.0.0", "1.1.0")]
    digests = [backend_digest(*part) for part in parts]
    entry = (ASSETS / "station.mjs").read_bytes()
    style = (ASSETS / "station.css").read_bytes()
    result = {}
    for index, (manifest, files) in enumerate(parts):
        version = manifest["version"]
        ui = interface(version, digests)
        code = entry.replace(b"__VERSION__", version.encode("ascii"))
        for name in ["joint", "backend", "ui"] if index == 0 else ["backend", "ui"]:
            release = "station-" + name + "-" + version
            result[release] = build_distribution(
                destination / (release + ".zip"),
                publisher=PUBLISHER,
                release=release,
                manifest=manifest if name != "ui" else None,
                files=files if name != "ui" else None,
                extension=ui if name != "backend" else None,
                entry=code if name != "backend" else None,
                style=style if name != "backend" else None,
            )
    name = "station-declarative-1.2.0"
    result[name] = build_ui(
        destination / (name + ".zip"),
        publisher=PUBLISHER,
        release=name,
        extension=interface("1.2.0", digests, declarative=True),
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    for archive in build(parser.parse_args().destination).values():
        print(archive)
