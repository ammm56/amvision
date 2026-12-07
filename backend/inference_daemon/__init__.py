"""独立 inference daemon 进程包。"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.inference_daemon.runtime import (
        InferenceDaemonRuntime,
        build_inference_daemon_runtime,
    )

__all__ = ["InferenceDaemonRuntime", "build_inference_daemon_runtime"]


def __getattr__(name: str):
    """只在访问运行时导出时加载执行器；只读探针无需装配执行器。"""

    if name not in __all__:
        raise AttributeError(name)
    from backend.inference_daemon import runtime

    return getattr(runtime, name)
