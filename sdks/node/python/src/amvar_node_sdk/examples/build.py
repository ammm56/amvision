"""离线生成两个独立发布物。运行 python -m amvar_node_sdk.examples.build DEST。"""

import sys
from pathlib import Path

from amvar_node_sdk.packaging import build_backend, json_bytes

# 提供方声明一个版本化长度类型和只读纯算法，消费方只通过公开接口调用。
_PROVIDER = b"""from amvar_node_sdk import Invocation, Registrar


def measure(value, control):
    control.checkpoint()
    return {"mm": value * 2}


def execute(request: Invocation):
    return {"result": measure(21, request.control)}


def register(context: Registrar):
    context.register_algorithm("example.double", measure)
    context.register_python_callable("custom.example.gauge", execute)
"""
_CONSUMER = b"""from amvar_node_sdk import Invocation, Registrar


def execute(request: Invocation):
    return {"result": request.call("example.gauge", "example.double", 21)}


def register(context: Registrar):
    context.register_python_callable("custom.example.inspect", execute)
"""
_TYPE = "example.length.v1"
_SCHEMA = {
    "type": "object",
    "properties": {"mm": {"type": "number"}},
    "required": ["mm"],
    "additionalProperties": False,
}


def build(destination: Path) -> tuple[Path, Path]:
    """在指定目录分别创建提供包和消费包，返回安装顺序对应的 ZIP 路径。"""
    return _write(destination, True), _write(destination, False)


def _write(destination: Path, provider: bool) -> Path:
    """生成单个节点定义、清单和实现，不包含 SDK 或第三方库。"""
    name = "example.gauge" if provider else "example.inspect"
    module = name.replace(".", "_")
    version = "1.0.0"
    manifest = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": name,
        "version": version,
        "module": module,
        "sdk": ">=1,<2",
        "displayName": name,
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node"],
        "entrypoints": {"backend": f"custom_nodes.{module}.runtime:register"},
        "compatibility": {"api": ">=0.1,<1", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 10, "maxSeconds": 20},
        "customNodeCatalogPath": "catalog.json",
    }
    node = {
        "node_type_id": "custom." + name,
        "display_name": name,
        "category": "example.measure",
        "implementation_kind": "custom-node",
        "runtime_kind": "python-callable",
        "version": version,
        "node_pack_id": name,
        "node_pack_version": version,
        "parameter_schema": {"type": "object", "additionalProperties": False},
        "output_ports": [
            {"name": "result", "display_name": "长度", "payload_type_id": _TYPE}
        ],
    }
    catalog = {"node_definitions": [node]}
    if provider:
        catalog["payload_contracts"] = [
            {
                "payload_type_id": _TYPE,
                "display_name": "长度",
                "transport_kind": "inline-json",
                "json_schema": _SCHEMA,
            }
        ]
        manifest["algorithms"] = [
            {
                "id": "example.double",
                "version": version,
                "inputSchema": {"type": "number"},
                "outputSchema": _SCHEMA,
            }
        ]
    else:
        manifest["dependencies"] = [
            {
                "nodePackId": "example.gauge",
                "versionRange": ">=1,<2",
                "algorithms": {"example.double": ">=1,<2"},
                "payloads": [_TYPE],
            }
        ]
    return build_backend(
        destination / f"{name}.zip",
        publisher="example-tools",
        release=f"{module.replace('_', '-')}-1",
        manifest=manifest,
        files={
            "catalog.json": json_bytes(catalog),
            "runtime.py": _PROVIDER if provider else _CONSUMER,
        },
    )


if __name__ == "__main__":
    build(Path(sys.argv[1]))
