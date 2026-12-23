"""从受控参数清单生成静态目录。生成过程不加载 MVS。"""

import json
from pathlib import Path

from amvar_node_sdk.device_catalog import connection_node, operation_node

from ..backend.live import TUNABLE
from ..spec import CONNECTION, DEVICE, NODE_SPECS, PREFIX, SESSION, SHOT, schema

# 画布上保留一个可信编辑器入口。曝光输入的连线锚点须单独显示。
EDITORS = {
    "enumerate": "transport",
    "preview-stream": "serial_number",
    "open-device": "serial_number",
    "inspect-features": "groups",
    "read-settings": "groups",
    "set-exposure-gain": "exposure_mode",
    "set-roi": "roi_mode",
    "set-image-format": "pixel_format",
    "set-trigger": "trigger_source",
    "set-strobe": "strobe_line",
    "set-white-balance": "white_balance_mode",
    "set-image-quality": "gamma_enabled",
    "capture-frame": "device_mode",
}


def editor_schema(key: str, parameters: dict) -> dict:
    """保留原字段约束，由包内编辑器批量更新同一节点的参数。"""
    fields = {}
    for name, source in parameters["properties"].items():
        field = dict(source)
        if key == "capture-frame" and name in (
            "exposure_mode",
            "gain_mode",
            "roi_mode",
        ):
            # 旧图可能在 overrides 中指定模式，编辑器不能另补一份同名默认值。
            field.pop("default", None)
        if name == EDITORS.get(key):
            field["title"] = "相机设置" if key != "enumerate" else "设备接口"
        fields[name] = field
    return {**parameters, "properties": fields}


def port(key: str) -> dict:
    """将带可选标记 ? 的端口名映射为工作流类型。"""
    name = key.removesuffix("?")
    return {
        "name": name,
        "display_name": name,
        "required": not key.endswith("?"),
        "payload_type_id": {"session": SESSION, "image": "image-ref.v1"}.get(
            name, "value.v1"
        ),
    }


def build_custom_node_catalog_document() -> dict:
    """按包版本生成端口、参数绑定和载荷类型，安装时由宿主校验目录。"""
    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    version = manifest["version"]
    nodes = []
    for key, spec in NODE_SPECS.items():
        nodes.append(
            {
                "node_type_id": PREFIX + key,
                "display_name": spec.title,
                "description": spec.description,
                "category": "hikrobot.camera." + spec.group,
                "version": version,
                "node_pack_id": manifest["id"],
                "node_pack_version": version,
                "runtime_kind": "python-callable",
                "implementation_kind": "custom-node",
                "concurrency_policy": "serialized",
                "parameter_schema": editor_schema(key, spec.parameters),
                "input_ports": [port(p) for p in spec.inputs],
                "output_ports": [port(p) for p in spec.outputs],
                "parameter_input_bindings": [
                    {
                        "parameter_name": "exposure_us",
                        "input_port_name": "exposure_input",
                    }
                ]
                if key == "set-exposure-gain"
                else [],
                "metadata": {
                    **(
                        {"worker_startup": True}
                        if key in ("open-device", "capture-frame")
                        else {}
                    ),
                    "requires_preview_review": key not in ("diagnose", "enumerate"),
                    **({"device_provider":"Hikrobot MVS","device_actions":["release","reconnect","reset"]} if key=="open-device" else {}),
                    "requires_execution_review": key not in ("diagnose", "enumerate"),
                    **(
                        {"interactive_preview": True, "preview_control_fields":sorted(TUNABLE)} if key == "preview-stream" else {}
                    ),
                },
                "capability_tags": manifest["capabilities"],
            }
        )
    fixed = set(DEVICE) | set(CONNECTION) | {"device_mode", "ready_mode", "overrides"}
    camera = {
        "title": "Hikrobot MVS",
        "connection": schema({
            **DEVICE, "serial_number": {**DEVICE["serial_number"], "not": {"const": "SET_CAMERA_SN"}},
        }, "serial_number"),
        "channel": schema({key: field for key, field in SHOT.items() if key not in fixed}),
    }
    nodes.append(connection_node(
        manifest, title="海康相机连接", driver="hikrobot-mvs", category="hikrobot.camera.connection", schema=camera,
    ))
    for name, title, action in (
        ("acquire", "项目相机采图", "capture"),
        ("latest-frame", "读取相机最近帧", "latest"),
    ):
        nodes.append(operation_node(
            manifest, node_type=PREFIX + name, title=title, driver="hikrobot-mvs",
            category="hikrobot.camera.capture", action=action,
        ))
    return {
        "payload_contracts": [
            {
                "payload_type_id": SESSION,
                "display_name": "Hikrobot MVS Session",
                "transport_kind": "inline-json",
                "json_schema": schema(
                    {
                        "session_id": {"type": "string", "minLength": 1},
                        "generation": {"type": "string", "minLength": 1},
                        "sequence": {"type": "integer", "minimum": 0},
                    },
                    "session_id",
                    "generation",
                    "sequence",
                ),
            }
        ],
        "node_definitions": nodes,
        "metadata": {"categoryRoot": "hikrobot"},
    }


def write_custom_node_catalog() -> Path:
    """更新供节点包加载器读取的 catalog.json。"""
    path = Path(__file__).with_name("catalog.json")
    document = build_custom_node_catalog_document()
    path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n", newline="\n",
        encoding="utf-8",
    )
    return path


if __name__ == "__main__":
    print(write_custom_node_catalog())
