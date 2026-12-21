"""受管服务的静态声明和节点共用的资源模板。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from ipaddress import ip_address

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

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


class NodePackService(BaseModel):
    """服务 ID、工厂入口、实例配置契约、授权及资源上限。"""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True, alias_generator=to_camel)

    service_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,128}$")
    entrypoint: str = Field(pattern=r"^custom_nodes\.[a-zA-Z_]\w*(\.[a-zA-Z_]\w*)*:[a-zA-Z_]\w*$")
    config_schema: dict
    schema_version: int = Field(default=1, ge=1)
    capabilities: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()
    timeout_seconds: int = Field(default=10, ge=1, le=120)

    @model_validator(mode="after")
    def validate_contract(self) -> NodePackService:
        """安装阶段完成配置契约和模板校验，禁止通过 schema 读取远程引用。"""
        def check_refs(value: object) -> None:
            """拒绝动态引用和外部引用。"""
            if isinstance(value, dict):
                for key, child in value.items():
                    if key in ("$ref", "$dynamicRef") and not str(child).startswith("#"):
                        raise ValueError("仅允许本地 JSON Schema 引用")
                    check_refs(child)
            if isinstance(value, list):
                for child in value:
                    check_refs(child)

        check_refs(self.config_schema)
        try:
            Draft202012Validator.check_schema(self.config_schema)
        except SchemaError as exc:
            raise ValueError("服务配置 schema 无效") from exc
        for template in self.resources:
            validate_resource_template(template)
        return self
