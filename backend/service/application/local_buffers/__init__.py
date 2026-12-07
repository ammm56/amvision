"""LocalBufferBroker 应用层接口导出。"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .broker_settings import LocalBufferBrokerSettings
    from .direct_mmap_reader import DirectMmapLocalBufferReader, DirectMmapLocalBufferWriter
    from .local_buffer_broker_supervisor import LocalBufferBrokerProcessSupervisor
    from .local_buffer_client import (
        LocalBufferBrokerClient, LocalBufferBrokerEventChannel, LocalBufferReader,
    )

# 配置读取与只读客户端不应顺带加载 Broker owner 和进程监督器。
_EXPORT_MODULES = {
    "LocalBufferBrokerSettings": ".broker_settings",
    "DirectMmapLocalBufferReader": ".direct_mmap_reader",
    "DirectMmapLocalBufferWriter": ".direct_mmap_reader",
    "LocalBufferBrokerProcessSupervisor": ".local_buffer_broker_supervisor",
    "LocalBufferBrokerClient": ".local_buffer_client",
    "LocalBufferBrokerEventChannel": ".local_buffer_client",
    "LocalBufferReader": ".local_buffer_client",
}


def __getattr__(name: str):
    """按导出名加载原实现并复用类身份，保持多进程序列化路径。"""
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """在尚未加载实现时仍提供完整的公共导出名称。"""
    return sorted(set(globals()) | set(__all__))

__all__ = [
    "LocalBufferBrokerClient",
    "LocalBufferBrokerEventChannel",
    "LocalBufferBrokerProcessSupervisor",
    "LocalBufferBrokerSettings",
    "LocalBufferReader",
    "DirectMmapLocalBufferReader",
    "DirectMmapLocalBufferWriter",
]
