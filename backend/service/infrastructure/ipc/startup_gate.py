"""工作台开放前延后非必需部署。只观察操作系统锁，遗留空文件不会阻止重启。"""

from pathlib import Path

from backend.service.infrastructure.ipc.mmap_primitives import (
    MmapOwnerLockHandle,
    acquire_mmap_owner_lock,
    is_mmap_owner_lock_held,
)


def _gate_path(root: str | Path) -> Path:
    """每个本机数据面使用独立锁。"""
    return Path(root) / "startup" / "background.lock"


def hold_startup_gate(root: str | Path) -> MmapOwnerLockHandle:
    """服务端在启动主 Broker 前取得锁。"""
    return acquire_mmap_owner_lock(_gate_path(root))


def background_blocked(root: str | Path) -> bool:
    """只在首轮协调时检查。独立运行的 daemon 没有启动锁。"""
    try:
        return is_mmap_owner_lock_held(_gate_path(root))
    except FileNotFoundError:
        return False
