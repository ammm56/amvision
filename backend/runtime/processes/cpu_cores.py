"""独立工作流进程的物理核心识别和亲和性限制，不更改服务或系统策略。"""

from __future__ import annotations

import os
import platform
import re
import struct
import sys
from pathlib import Path

import psutil


# Alder/Raptor Lake 的混合 SKU 只有 P/E 两类；Lunar Lake 的小核则为 LP-E。
_PE_MODELS = {0x97, 0x9A, 0xB7, 0xBA, 0xBF, 0xC6}
_P_LPE_MODELS = {0xBD, 0xD5}
_SPLIT_CACHE_MODELS = {0xAA, 0xAC, 0xB5, 0xC5, 0xCC}


def _windows_classes(rows, model, caches=None):
    """从完整硬件拓扑分类，再与当前进程可用 CPU 取交集；不按 CPU 编号或频率猜测。"""
    levels = sorted(set(rows.values()))
    groups = {}
    if len(levels) not in (2, 3):
        return groups
    fast = {cpu for cpu, eff in rows.items() if eff == levels[-1]}
    small = rows.keys() - fast
    if model in _PE_MODELS | _P_LPE_MODELS and len(levels) == 2:
        groups["performance"] = fast
        groups["efficiency" if model in _PE_MODELS else "low-power-efficiency"] = small
    elif model in _SPLIT_CACHE_MODELS and caches:
        l2, l3 = caches
        if not rows.keys() <= l2 or not fast <= l3:
            return {}
        # 性能簇的 P/E 共享 L3，低功耗岛没有 L3；调度等级本身不是物理核心种类。
        groups["performance"] = fast
        groups["efficiency"] = small & l3
        groups["low-power-efficiency"] = small - l3
    return groups


def _windows_cache_masks(kernel):
    """读取 x64 CACHE_RELATIONSHIP 的实际 L2/L3 覆盖；拒绝不完整记录。"""
    import ctypes
    from ctypes import wintypes

    query = kernel.GetLogicalProcessorInformationEx
    query.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    size = wintypes.DWORD()
    if not query(2, None, ctypes.byref(size)) and ctypes.get_last_error() != 122:
        raise ctypes.WinError(ctypes.get_last_error())
    data = ctypes.create_string_buffer(size.value)
    if not query(2, data, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    offset, masks = 0, {2: set(), 3: set()}
    while offset < size.value:
        kind, length, level = struct.unpack_from("<IIB", data, offset)
        if kind != 2 or length < 56 or offset + length > size.value:
            raise ValueError("Windows 缓存拓扑记录无效")
        if level in masks:
            count, mask, group = struct.unpack_from("<HQH", data, offset + 38)
            if count > 1 or group:
                raise ValueError("多处理器组主机不能使用单组核心掩码")
            masks[level].update(i for i in range(64) if mask & (1 << i))
        offset += length
    return masks[2], masks[3]


def _windows_topology():
    """读取 Windows CPU Sets，包括目标进程允许使用的已分配核心。"""
    import ctypes
    from ctypes import wintypes
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
    ) as key:
        vendor = winreg.QueryValueEx(key, "VendorIdentifier")[0]
        identity = winreg.QueryValueEx(key, "Identifier")[0]
    if vendor != "GenuineIntel":
        return {}
    match = re.search(r"Family 6 Model (\d+)\b", identity)
    model = int(match[1]) if match else None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetSystemCpuSetInformation
    query.argtypes = [
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.HANDLE,
        wintypes.ULONG,
    ]
    query.restype = wintypes.BOOL
    size = wintypes.ULONG()
    process = wintypes.HANDLE(-1)
    if (
        not query(None, 0, ctypes.byref(size), process, 0)
        and ctypes.get_last_error() != 122
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    data = ctypes.create_string_buffer(size.value)
    if not query(data, len(data), ctypes.byref(size), process, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    rows, available = {}, set()
    offset = 0
    while offset < size.value:
        length, kind = struct.unpack_from("<II", data, offset)
        if length < 8 or offset + length > size.value:
            raise ValueError("Windows CPU Sets 记录长度无效")
        if kind == 0:
            if length < 24:
                raise ValueError("Windows CPU Sets 拓扑记录不完整")
            group, cpu, _, _, _, efficiency, flags = struct.unpack_from(
                "<H6B", data, offset + 12
            )
            if group != 0:
                raise ValueError("多处理器组主机不能使用单组核心掩码")
            rows[cpu] = efficiency
            if not flags & 2 or flags & 4:
                available.add(cpu)
        offset += length
    caches = _windows_cache_masks(kernel) if model in _SPLIT_CACHE_MODELS else None
    return {
        key: cpus & available
        for key, cpus in _windows_classes(rows, model, caches).items()
    }


def _linux_topology(root=Path("/sys/devices"), cpuinfo=Path("/proc/cpuinfo")):
    """使用内核公布的混合核心 PMU 列表；未区分小核类别时不冒充 LP-E。"""
    if "microsoft" in platform.release().lower():
        return {}  # WSL 的 vCPU 亲和性不能约束宿主物理核心。
    groups = {}
    for kind, device in (
        ("performance", "cpu_core"),
        ("efficiency", "cpu_atom"),
        ("low-power-efficiency", "cpu_lowpower"),
    ):
        path = root / device / "cpus"
        if not path.is_file():
            continue
        cpus = set()
        for part in path.read_text().strip().split(","):
            bounds = list(map(int, part.split("-")))
            cpus.update(range(bounds[0], bounds[-1] + 1))
        groups[kind] = cpus
    if "efficiency" in groups and "low-power-efficiency" not in groups:
        identity = dict(
            re.findall(
                r"^([^:\n]+?)\s*:\s*([^\n]+)",
                cpuinfo.read_text().split("\n\n")[0],
                re.M,
            )
        )
        model = int(identity.get("model", "-1"))
        if (
            identity.get("vendor_id") != "GenuineIntel"
            or identity.get("cpu family") != "6"
            or model not in _PE_MODELS
        ):
            small = groups.pop("efficiency")
            if (
                identity.get("vendor_id") == "GenuineIntel"
                and identity.get("cpu family") == "6"
                and model in _P_LPE_MODELS
            ):
                groups["low-power-efficiency"] = small
    return groups


def _bind_linux(cpus):
    """Linux 亲和性属于线程；收紧现有线程，新线程继承创建者掩码。"""
    tasks = Path("/proc/self/task")
    for _ in range(8):
        verified = set()
        for path in tasks.iterdir():
            tid = int(path.name)
            try:
                allowed = os.sched_getaffinity(tid) & cpus
                if not allowed:
                    raise ValueError(f"线程 {tid} 的可用 CPU 与指定核心无交集")
                os.sched_setaffinity(tid, allowed)
                if os.sched_getaffinity(tid) != allowed:
                    raise ValueError(f"线程 {tid} 的 CPU 亲和性校验失败")
                verified.add(tid)
            except ProcessLookupError:
                continue
        if all(int(path.name) in verified for path in tasks.iterdir()):
            return
    raise ValueError("不能在工作流启动前确认全部线程的 CPU 亲和性")


def bind_workflow_cpu_cores(core_type: str) -> tuple[int, ...]:
    """只供专属子进程在执行业务前调用；失败的进程不得执行或复用。"""
    if core_type == "auto":
        return ()
    if sys.platform == "win32":
        groups = _windows_topology()
    elif sys.platform.startswith("linux"):
        groups = _linux_topology()
    else:
        groups = {}
    available = groups.get(core_type, set())
    if not available:
        raise ValueError(
            f"当前执行主机没有可确认并可用的 {core_type} 核心；请检查 CPU 核心策略或选择自动调度"
        )
    process = psutil.Process()
    selected = sorted(available.intersection(process.cpu_affinity()))
    if not selected:
        raise ValueError(f"进程允许的 CPU 中没有 {core_type} 核心")
    if sys.platform == "win32":
        process.cpu_affinity(selected)
        if set(process.cpu_affinity()) != set(selected):
            raise ValueError("Windows 进程 CPU 亲和性校验失败")
    else:
        _bind_linux(set(selected))
    return tuple(selected)
