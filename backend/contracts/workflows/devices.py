"""工作流项目设备契约。资源引用只标识静态节点，不能代替授权或传递驱动句柄。"""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

DeviceKey = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$")]
DeviceAction = Literal["read", "write", "capture", "latest"]
DEVICE_PORT = "device-ref.v1"
DEVICE_MARKER = "device_operation_v1"
RESOURCE_MARKER = "device_resource_v1"
DEVICE_PREFIX = "custom.device."


class _Frozen(BaseModel):
    """只允许声明字段，拒绝隐式类型转换和非有限数。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


def validate_public_settings(value: object) -> None:
    """配置和图包仅可保存非敏感选项，不接受路径、脚本或凭据。"""
    encoded = json.dumps(value, allow_nan=False, ensure_ascii=False)
    if len(encoded.encode()) > 65536:
        raise ValueError("设备配置超过 64 KiB")
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key in item:
                normalized = re.sub("[^a-z]", "", key.casefold())
                if re.search(r"password|passwd|secret|token|apikey|credential|privatekey|driverpath|script|modulepath", normalized):
                    raise ValueError("设备配置不得含凭据、脚本或驱动路径")
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str) and "://" in item and "@" in item:
            raise ValueError("设备地址不得含身份凭据")


class DeviceChannel(_Frozen):
    """逻辑通道。授权按动作和可选应用白名单检查，缓存仅用于显式订阅。"""

    key: DeviceKey
    name: str = Field(min_length=1, max_length=96)
    actions: list[DeviceAction] = Field(min_length=1, max_length=4)
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    unit: str = Field(default="", max_length=32)
    freshness_ms: int = Field(default=0, ge=0, le=86400000)
    applications: list[DeviceKey] = Field(default_factory=list, max_length=1024)

    @model_validator(mode="after")
    def validate_channel(self):
        """重复动作或无有效时间的最近帧没有明确语义。"""
        if len(set(self.actions)) != len(self.actions) or not self.name.strip():
            raise ValueError("通道名称无效或动作重复")
        if "latest" in self.actions and not self.freshness_ms:
            raise ValueError("读取最近帧需要配置有效期")
        return self


class DeviceSettings(_Frozen):
    """独立设备和项目设备使用同一个驱动配置与通道表。"""

    driver: DeviceKey
    connection: dict[str, JsonValue]
    channels: list[DeviceChannel] = Field(min_length=1, max_length=512)

    @model_validator(mode="after")
    def validate_settings(self):
        """校验通道键和整个配置的公开边界。"""
        if len({item.key for item in self.channels}) != len(self.channels):
            raise ValueError("同一设备的通道标识不可重复")
        validate_public_settings(self.model_dump())
        return self


class ProjectDevice(DeviceSettings):
    """项目设备不含实际连接状态；revision 用于防止并发覆盖。"""

    device_id: DeviceKey
    name: str = Field(min_length=1, max_length=128)
    area: str = Field(default="", max_length=128)
    revision: int = Field(default=0, ge=0)


class DeviceReference(_Frozen):
    """资源节点只允许独立配置或项目引用二选一。"""

    driver: DeviceKey
    device_id: DeviceKey | None = None
    connection: dict[str, JsonValue] | None = None
    channels: list[DeviceChannel] | None = None
    owner_group: DeviceKey = "default"

    @model_validator(mode="after")
    def validate_reference(self):
        """已登记的设备不允许在使用端覆盖物理参数。"""
        if self.device_id is not None:
            if self.connection is not None or self.channels is not None:
                raise ValueError("引用项目设备时不能改写连接或通道")
        else:
            self.private_settings()
        return self

    def private_settings(self) -> DeviceSettings:
        """提取仅由当前运行实例持有的设备配置。"""
        return DeviceSettings(driver=self.driver, connection=self.connection, channels=self.channels)


class DeviceOperation(_Frozen):
    """一条经图校验的固定资源依赖，运行输入不得选择地址和权限。"""

    node_id: str = Field(min_length=1, max_length=256)
    resource_id: str = Field(min_length=1, max_length=256)
    node_type_id: str
    driver: DeviceKey
    action: DeviceAction
    channel: DeviceKey
    wait_ms: int = Field(default=0, ge=0, le=60000)
    sample_ms: int = Field(default=0, ge=0, le=60000)


class DeviceLease(_Frozen):
    """单个资源的冻结绑定，实际占用按 Worker 代次去重。"""

    project_id: str
    application_id: str
    runtime_id: str
    worker_id: str
    # 同一逻辑实例中的不同执行组允许共享资源，各自仍使用独立的 Worker 身份。
    instance_id: str | None = None
    group_id: DeviceKey = "default"
    owner_group: DeviceKey | None = None
    revision_id: str
    generation: int
    fingerprint: str
    resource_id: str
    settings: DeviceSettings
    operations: list[DeviceOperation] = Field(min_length=1)
    device_id: str | None = None
    revision: int = 0

    @property
    def slot(self) -> tuple[str, ...]:
        """共享按项目设备标识，独立使用按逻辑实例与资源节点标识。"""
        if self.device_id is not None:
            return self.project_id, "shared", self.device_id
        return self.project_id, "private", self.instance_id or self.worker_id, self.resource_id


def device_operations(template, definitions) -> tuple[dict[str, DeviceReference], list[DeviceOperation]]:
    """只解析启用入口可达的节点。必须由资源节点直连，公共输入不能伪造权限。"""
    from .entries import startup_scope

    active = startup_scope(template)
    nodes = {node.node_id: node for node in active.nodes if node.enabled}
    resources = {}
    actions = []
    edges = {}
    for edge in active.edges:
        if edge.target_port == "device":
            edges.setdefault(edge.target_node_id, []).append(edge)
    for node in nodes.values():
        definition = definitions.get(node.node_type_id)
        marker = definition.metadata.get(DEVICE_MARKER) if definition else None
        if not marker:
            continue
        refs = edges.get(node.node_id, [])
        if len(refs) != 1 or refs[0].source_port != "device":
            raise ValueError(f"节点 {node.node_id} 需要直连一个设备资源节点")
        source = nodes.get(refs[0].source_node_id)
        if source is None or source.node_type_id != DEVICE_PREFIX + marker["driver"]:
            raise ValueError("设备引用来源与操作节点不匹配")
        ref = DeviceReference.model_validate(source.parameters)
        if ref.driver != marker["driver"]:
            raise ValueError("设备类型与操作节点不匹配")
        resources[source.node_id] = ref
        actions.append(DeviceOperation(
            node_id=node.node_id,
            resource_id=source.node_id,
            node_type_id=node.node_type_id,
            driver=ref.driver,
            action=marker["action"],
            channel=node.parameters.get("channel"),
            wait_ms=node.parameters.get("wait_ms", 0),
            sample_ms=node.parameters.get("sample_ms", 0),
        ))
    return resources, actions
