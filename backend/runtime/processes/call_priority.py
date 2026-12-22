"""Windows 独立调用端的专用同步线程。只供调用方显式选择，不修改服务或系统策略。"""

import ctypes
import sys
from contextlib import contextmanager


@contextmanager
def dedicated_call_priority():
    """普通调用线程临时使用 ABOVE_NORMAL。保留外部优先级策略，失败明确报错。"""
    if sys.platform != "win32":
        raise RuntimeError("独立调用线程优先级仅支持 Windows")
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
    if original == 0x7FFFFFFF:
        raise ctypes.WinError(ctypes.get_last_error())
    if original != 0:
        raise RuntimeError("调用线程已设置优先级，保留原有策略")
    if not kernel.SetThreadPriority(thread, 1):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not kernel.SetThreadPriority(thread, original):
            raise ctypes.WinError(ctypes.get_last_error())
