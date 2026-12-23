"""设备操作节点的端口和静态参数。厂商协议、点位规则与驱动由节点包提供。"""


def connection_type(driver: str) -> str:
    """设备连接节点使用固定类型前缀，迁移时可离线识别项目设备引用。"""
    return f"custom.device.{driver}"


def connection_node(manifest, *, title, driver, category, schema):
    """节点包提供连接参数和通道表单。宿主只处理引用、校验和租约。"""
    return {
        "node_type_id": connection_type(driver),
        "display_name": title,
        "description": "在节点中配置独立设备或选择本项目的共享连接，将设备输出连接到操作节点。",
        "category": category,
        "node_pack_id": manifest["id"], "node_pack_version": manifest["version"], "version": manifest["version"],
        "implementation_kind": "custom-node", "runtime_kind": "python-callable",
        "input_ports": [],
        "output_ports": [{"name": "device", "display_name": "设备", "payload_type_id": "device-ref.v1"}],
        "parameter_schema": {
            "type": "object",
            "properties": {
                "driver": {"type": "string", "title": "设备类型", "const": driver, "default": driver},
                "device_id": {"type": "string", "title": "共享设备"},
                "connection": {"type": "object", "title": "连接参数"},
                "channels": {"type": "array", "title": "通道与测点", "items": {"type": "object"}},
                "owner_group": {"type": "string", "title": "持有组", "default": "default"},
            },
            "required": ["driver"],
            "additionalProperties": False,
        },
        "metadata": {"device_resource_v1": {"driver": driver}, "device_schema_v1": schema},
        "capability_tags": manifest["capabilities"],
    }


def device_reference(invocation):
    """只传递本图的资源节点标识，真实操作由持有连接的进程执行。"""
    return {"device": {"resource_id": invocation.node_id}}


def operation_node(manifest, *, node_type, title, driver, category, action):
    """生成供节点包目录发布的设备节点，主动操作与订阅使用不同动作。"""
    image = action in ("capture", "latest")
    inputs = [{"name": "device", "display_name": "设备", "payload_type_id": "device-ref.v1"}]
    if action == "write":
        inputs.append({"name": "value", "display_name": "写入值", "payload_type_id": "value.v1"})
    else:
        inputs.append({"name": "after", "display_name": "前置", "payload_type_id": "value.v1", "required": False})
    outputs = [
        {"name": "result", "display_name": "采集信息" if image else "结果", "payload_type_id": "value.v1"},
    ]
    if image:
        outputs.append({"name": "image", "display_name": "图像", "payload_type_id": "image-ref.v1"})
    properties = {
        "channel": {"type": "string", "title": "通道标识", "minLength": 1, "maxLength": 96},
        "wait_ms": {"type": "integer", "title": "设备忙时最多等待（毫秒）", "minimum": 0, "maximum": 60000, "default": 0},
    }
    if action == "read":
        properties["sample_ms"] = {
            "type": "integer", "title": "复用读数时长（毫秒）", "minimum": 0, "maximum": 60000, "default": 0,
        }
    return {
        "node_type_id": node_type,
        "display_name": title,
        "description": {
            "read": "读取设备指定通道。复用时长为零时每次读取，正值不得超过通道有效期。",
            "write": "按授权写入一个或一组值。回执不确定时停止，禁止自动重发。",
            "capture": "从设备连接主动采集新帧。采集参数由设备统一管理。",
            "latest": "只读取通道有效期内的最近一帧，不触发相机。",
        }[action],
        "category": category,
        "node_pack_id": manifest["id"], "node_pack_version": manifest["version"], "version": manifest["version"],
        "implementation_kind": "custom-node", "runtime_kind": "python-callable",
        "input_ports": inputs, "output_ports": outputs,
        "parameter_schema": {"type": "object", "properties": properties, "required": ["channel"], "additionalProperties": False},
        "metadata": {
            "device_operation_v1": {"driver": driver, "action": action},
            "requires_execution_review": True, "requires_preview_review": True,
        },
        "capability_tags": manifest["capabilities"],
    }
