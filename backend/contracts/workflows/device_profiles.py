"""从可信节点包的静态目录读取设备配置约束，保存与发布均不加载驱动。"""

from __future__ import annotations

from ipaddress import ip_address

from .devices import DEVICE_MARKER, DEVICE_PREFIX, RESOURCE_MARKER, DeviceSettings, device_operations


def device_profiles(definitions) -> dict[str, dict]:
    """同一个驱动的声明只能来自同一包、同一版本。"""
    result = {}
    for item in definitions:
        op = item.metadata.get(DEVICE_MARKER)
        resource = item.metadata.get(RESOURCE_MARKER)
        if not (resource or op):
            continue
        key = (resource or op)["driver"]
        data = result.setdefault(key, {
            "driver": key, "pack_id": item.node_pack_id, "version": item.node_pack_version, "operations": {},
        })
        if data["pack_id"] != item.node_pack_id or data["version"] != item.node_pack_version:
            raise ValueError(f"设备驱动 {key} 存在多个提供包")
        if resource:
            if "schema" in data or item.node_type_id != DEVICE_PREFIX + key or op:
                raise ValueError(f"设备驱动 {key} 连接节点声明冲突")
            data["schema"] = item.metadata["device_schema_v1"]
        else:
            data["operations"][op["action"]] = item.node_type_id
    return result


def _check(data, schema, label):
    """按本地 JSON Schema 精确检查字段，不解析远程引用。"""
    from jsonschema import Draft202012Validator, FormatChecker
    from referencing import Registry

    formats = FormatChecker()

    @formats.checks("device-ip", raises=ValueError)
    def device_ip(value):
        """仅允许固定单播地址或本机，保持物理身份可判定。"""
        if not isinstance(value, str) or "%" in value:
            return False
        ip = ip_address("127.0.0.1" if value.lower() == "localhost" else value)
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return not ip.is_multicast and not ip.is_unspecified

    validator = Draft202012Validator(schema, format_checker=formats, registry=Registry())
    error = next(validator.iter_errors(data), None)
    if error:
        path = ".".join(map(str, error.absolute_path))
        if error.validator == "required":
            path = next((name for name in error.validator_value if name not in error.instance), path)
        raise ValueError(f"{label} 的 {path or '参数'} 不符合设备配置要求")
    for name, prop in schema.get("properties", {}).items():
        if prop.get("type") == "integer" and name in data and type(data[name]) is not int:
            raise ValueError(f"{label} 的 {name} 必须为整数")


def check_settings(settings: DeviceSettings, profiles: dict):
    """先检查设备配置和通道范围，再允许写入。运行时仍逐项核对实际设备。"""
    profile = profiles.get(settings.driver)
    if not profile or not profile.get("schema"):
        raise ValueError(f"未找到设备驱动声明 {settings.driver}，请检查节点包")
    schema = profile["schema"]
    _check(settings.connection, schema["connection"], "连接")
    for point in settings.channels:
        _check(point.parameters, schema["channel"], point.name)
        span = schema.get("span")
        if span and point.parameters[span["start"]] + point.parameters.get(span["length"], 1) > span["end"]:
            raise ValueError(f"通道 {point.name} 超出地址范围")
        for action in point.actions:
            if action not in profile["operations"]:
                raise ValueError(f"通道 {point.name} 的动作不受支持")
            rule = schema.get("actions", {}).get(action)
            if rule:
                _check(point.parameters, rule, point.name)


def validate_device_graph(template, definitions):
    """设备引用只在图内传递，禁用分支不占用设备。"""
    if any(p.payload_type_id == "device-ref.v1" for p in (*template.template_inputs, *template.template_outputs)):
        raise ValueError("设备引用不能作为对外输入或输出")
    if not any(
        node.node_type_id.startswith(DEVICE_PREFIX) or definitions[node.node_type_id].metadata.get(DEVICE_MARKER)
        for node in template.nodes
    ):
        return
    refs, actions = device_operations(template, definitions)
    profiles = device_profiles(definitions.values())
    for ref in refs.values():
        if ref.device_id is None:
            check_settings(ref.private_settings(), profiles)
    for action in actions:
        ref = refs[action.resource_id]
        if ref.device_id is not None:
            continue
        point = next((p for p in ref.channels if p.key == action.channel), None)
        if point is None or action.action not in point.actions or action.sample_ms > point.freshness_ms:
            raise ValueError(f"节点 {action.node_id} 的设备通道、动作或读数有效期不匹配")
