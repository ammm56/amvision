"""节点包的跨进程使用锁。进程异常退出时由操作系统回收锁。"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from backend.service.application.errors import ResourceConflictError

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _Overlapped(ctypes.Structure):
        """Win32 同步锁的状态、长度、文件偏移和事件，均初始化为零。"""

        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _lock = _kernel.LockFileEx
    _unlock = _kernel.UnlockFileEx
    _unlock.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _lock.argtypes = [wintypes.HANDLE, wintypes.DWORD, *_unlock.argtypes[1:]]
    _lock.restype = _unlock.restype = wintypes.BOOL

    @contextmanager
    def _hold(stream: BinaryIO, exclusive: bool) -> Iterator[None]:
        """对 stream 首字节加共享或排他锁，冲突立即失败。"""
        handle = msvcrt.get_osfhandle(stream.fileno())
        offset = _Overlapped()
        # LOCKFILE_FAIL_IMMEDIATELY，写入时再加 LOCKFILE_EXCLUSIVE_LOCK。
        flags = 1 | (2 if exclusive else 0)
        if not _lock(handle, flags, 0, 1, 0, ctypes.byref(offset)):
            code = ctypes.get_last_error()
            if code == 33:  # ERROR_LOCK_VIOLATION
                raise BlockingIOError
            raise ctypes.WinError(code)
        try:
            yield
        finally:
            if not _unlock(handle, 0, 1, 0, ctypes.byref(offset)):
                raise ctypes.WinError(ctypes.get_last_error())

else:
    import fcntl

    @contextmanager
    def _hold(stream: BinaryIO, exclusive: bool) -> Iterator[None]:
        """在独立打开的 stream 上持有非阻塞共享或排他锁。"""
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(stream.fileno(), mode | fcntl.LOCK_NB)
        yield
        # ExitStack 紧接着关闭文件描述符，正常和异常退出均释放 flock。


@contextmanager
def pack_usage(
    root: Path, pack_ids: Iterable[str], *, exclusive: bool = False
) -> Iterator[None]:
    """在 root 下按包 ID 加锁。执行共享，管理提交排他，任一失败即撤销整组。"""
    ids = sorted(set(pack_ids))
    if not ids:
        yield
        return
    directory = Path(root) / ".amvision-node-packs" / "leases"
    directory.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        for pack_id in ids:
            # 锁文件保留稳定的文件身份。删除再重建会让两个进程锁住不同文件。
            path = directory / (sha256(pack_id.encode()).hexdigest() + ".lock")
            stream = locks.enter_context(path.open("a+b"))
            try:
                locks.enter_context(_hold(stream, exclusive))
            except BlockingIOError as error:
                raise ResourceConflictError(
                    "节点包正在使用或切换中",
                    details={"node_pack_id": pack_id},
                ) from error
        yield
