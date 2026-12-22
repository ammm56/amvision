"""工作流节点的物理资源模板。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from ipaddress import ip_address

_PLACEHOLDER = re.compile(r"\{([a-zA-Z_]\w*)\}")


def resource_key(value: str) -> str:
    """归一物理设备 ID 和端口，双栈与通配地址按协议和端口保守排他。"""
    kind, _, binding = value.partition(":")
    if kind == "device" and re.fullmatch(r"[\w.:/-]{1,192}", binding):
        return "device:" + binding.casefold()
    if kind in ("tcp", "udp"):
        host, _, port = binding.rpartition(":")
        if host not in ("*", "localhost"):
            ip_address(host.removeprefix("[").removesuffix("]"))
        if re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535:
            return f"{kind}:{int(port)}"
    raise ValueError("资源必须为 device:物理标识 或 tcp/udp:地址:端口")


def validate_resource_template(value: str) -> None:
    """模板仅允许平面配置字段，禁止属性访问和格式表达式。"""
    if not value.startswith(("device:", "tcp:", "udp:")):
        raise ValueError("未知资源类型")
    binding, _, last = value.rpartition(":")
    sample = _PLACEHOLDER.sub("127.0.0.1", binding) + ":" + _PLACEHOLDER.sub("1", last)
    resource_key(sample)


def resolve_resources(resources: Iterable[str], config: dict) -> tuple[str, ...]:
    """按配置展开模板并校验每个资源，缺失字段立即拒绝。"""

    def replace(match: re.Match) -> str:
        """只使用字符串或整数资源参数。"""
        item = config.get(match[1])
        if type(item) not in (str, int):
            raise ValueError("资源参数缺失或类型错误")
        return str(item)

    result = []
    for template in resources:
        validate_resource_template(template)
        value = _PLACEHOLDER.sub(replace, template)
        resource_key(value)
        result.append(value)
    return tuple(result)
