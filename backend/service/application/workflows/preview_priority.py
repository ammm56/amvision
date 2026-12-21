"""仅在 Runtime 预览发送线程运行期间调整其 CPU 调度。"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial

_LOGGER = logging.getLogger(__name__)


def _preview_mask(allowed: int) -> int:
    """按线程可用逻辑处理器的顺序等距取两位，少于八个时保留原掩码。"""
    if allowed.bit_count() < 8:
        return allowed
    # 相同允许集合的 Worker 共享两个位置，最多占用集合的四分之一。
    # 逻辑编号不能证明物理核心类型或 SMT 关系，也不为预览独占核心。
    cpus = [
        1 << index for index in range(allowed.bit_length()) if allowed & (1 << index)
    ]
    return cpus[len(cpus) // 2 - 1] | cpus[-1]


def _windows_thread_mask(kernel, thread: int) -> int:
    """从 kernel 查询 thread 的原有硬限制，多处理器组或已有 CPU Sets 时跳过。"""
    import ctypes
    from ctypes import wintypes

    class GroupAffinity(ctypes.Structure):
        """Windows GROUP_AFFINITY，依次为组内掩码、组编号和保留位。"""

        _fields_ = [
            ("mask", ctypes.c_size_t),
            ("group", wintypes.WORD),
            ("reserved", wintypes.WORD * 3),
        ]

    kernel.GetActiveProcessorGroupCount.argtypes = []
    kernel.GetActiveProcessorGroupCount.restype = wintypes.WORD
    if kernel.GetActiveProcessorGroupCount() != 1:
        return 0

    # 硬亲和性可覆盖 CPU Sets 的调度偏好。宿主有指定时不再施加额外限制。
    for query, handle in (
        (kernel.GetProcessDefaultCpuSets, wintypes.HANDLE(-1)),
        (kernel.GetThreadSelectedCpuSets, thread),
    ):
        query.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.ULONG),
            wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG),
        ]
        query.restype = wintypes.BOOL
        count = wintypes.ULONG()
        success = query(handle, None, 0, ctypes.byref(count))
        if count.value:
            return 0
        if not success:
            raise ctypes.WinError(ctypes.get_last_error())

    affinity = GroupAffinity()
    kernel.GetThreadGroupAffinity.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(GroupAffinity),
    ]
    kernel.GetThreadGroupAffinity.restype = wintypes.BOOL
    if not kernel.GetThreadGroupAffinity(thread, ctypes.byref(affinity)):
        raise ctypes.WinError(ctypes.get_last_error())
    return affinity.mask


def _limit_windows_affinity() -> Callable[[], None] | None:
    """只收紧当前发送线程，原生库独立线程池和业务线程仍由 Worker 管理。"""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentThread.argtypes = []
    kernel.GetCurrentThread.restype = wintypes.HANDLE
    thread = kernel.GetCurrentThread()
    allowed = _windows_thread_mask(kernel, thread)
    selected = _preview_mask(allowed)
    if selected == allowed:
        return None
    kernel.SetThreadAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    kernel.SetThreadAffinityMask.restype = ctypes.c_size_t

    def set_mask(mask: int) -> int:
        """设置线程掩码 mask，保留系统实际替换的原值。"""
        previous = kernel.SetThreadAffinityMask(thread, mask)
        if not previous:
            raise ctypes.WinError(ctypes.get_last_error())
        return previous

    original = set_mask(selected)

    def restore() -> None:
        """在发送线程退出前恢复其原掩码。"""
        set_mask(original)

    return restore


def _lower_windows_priority() -> Callable[[], None] | None:
    """保存当前线程优先级，已处于低优先级时保留原设置。"""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentThread.argtypes = []
    kernel.GetCurrentThread.restype = wintypes.HANDLE
    kernel.GetThreadPriority.argtypes = [wintypes.HANDLE]
    kernel.GetThreadPriority.restype = ctypes.c_int
    kernel.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    kernel.SetThreadPriority.restype = wintypes.BOOL
    thread = kernel.GetCurrentThread()
    original = kernel.GetThreadPriority(thread)
    if original == 0x7FFFFFFF:  # THREAD_PRIORITY_ERROR_RETURN
        raise ctypes.WinError(ctypes.get_last_error())
    below_normal = -1  # THREAD_PRIORITY_BELOW_NORMAL
    if original <= below_normal:
        return None

    def set_priority(priority: int) -> None:
        """伪句柄仅用于调用线程自身，设置与恢复均检查返回值。"""
        if not kernel.SetThreadPriority(thread, priority):
            raise ctypes.WinError(ctypes.get_last_error())

    set_priority(below_normal)
    return partial(set_priority, original)


def _lower_preview_priority() -> Callable[[], None] | None:
    """只变更当前线程，返回应在同一线程执行的恢复操作。"""
    if sys.platform == "win32":
        return _lower_windows_priority()
    if sys.platform == "linux" and os.sched_getscheduler(0) == os.SCHED_OTHER:
        # Linux 的 0 代表调用线程。避免用 nice，以免恢复原值需要额外权限。
        param = os.sched_param(0)
        os.sched_setscheduler(0, os.SCHED_BATCH, param)
        return partial(os.sched_setscheduler, 0, os.SCHED_OTHER, param)
    return None


@contextmanager
def _temporary_setting(
    apply: Callable[[], Callable[[], None] | None], name: str
) -> Iterator[bool]:
    """独立执行调度项 name 的 apply 和恢复，系统拒绝时保留其他调度项。"""
    try:
        restore = apply()
    except (AttributeError, OSError):
        _LOGGER.warning("无法调整 Runtime 预览线程%s，沿用原设置", name, exc_info=True)
        restore = None
    try:
        yield restore is not None
    finally:
        if restore is not None:
            try:
                restore()
            except OSError:
                _LOGGER.warning("Runtime 预览线程退出时恢复%s失败", name, exc_info=True)


@contextmanager
def preview_thread_priority() -> Iterator[None]:
    """发送线程启动和退出时各设置一次，系统拒绝调整时仍正常显示与关闭。"""
    if sys.platform == "win32":
        # 已限制可用处理器时沿用原优先级。饱和时再降级可能整窗拿不到一次编码机会。
        with _temporary_setting(_limit_windows_affinity, "CPU 亲和性") as limited:
            if limited:
                yield
                return
    with _temporary_setting(_lower_preview_priority, "优先级"):
        yield
