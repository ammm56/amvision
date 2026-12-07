"""LocalBufferBroker 固定 arena 基础设施导出。"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .local_buffer_arena_pool import (
        ExternalBufferCommitTransferResult, LocalBufferArenaPool, LocalBufferWriteResult,
    )
    from .mmap_buffer_arena import (
        MmapBufferArena, MmapBufferArenaConfig, MmapBufferArenaExternalAccess,
    )

# buddy 几何校验不需要导入 arena 文件映射及租约管理实现。
_EXPORT_MODULES = {
    "ExternalBufferCommitTransferResult": ".local_buffer_arena_pool",
    "LocalBufferArenaPool": ".local_buffer_arena_pool",
    "LocalBufferWriteResult": ".local_buffer_arena_pool",
    "MmapBufferArena": ".mmap_buffer_arena",
    "MmapBufferArenaConfig": ".mmap_buffer_arena",
    "MmapBufferArenaExternalAccess": ".mmap_buffer_arena",
}


def __getattr__(name: str):
    """首次使用公共名称时加载原类，避免配置导入附带运行时开销。"""
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """返回已加载名称和可按需加载的公共名称。"""
    return sorted(set(globals()) | set(__all__))

__all__ = [
    "ExternalBufferCommitTransferResult",
    "LocalBufferArenaPool",
    "LocalBufferWriteResult",
    "MmapBufferArena",
    "MmapBufferArenaConfig",
    "MmapBufferArenaExternalAccess",
]
