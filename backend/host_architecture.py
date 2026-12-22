"""发行布局、节点包准入和执行身份共同使用的架构信息。"""

import platform
import sysconfig


def host_architecture() -> str:
    """保留系统报告的架构，Windows 查询为空时从解释器构建目标确认架构。"""
    machine = platform.machine().strip().lower()
    if machine or platform.system() != "Windows":
        return machine
    # 精简环境不一定传递 PROCESSOR_ARCHITECTURE，WMI 忙时也可能查询失败。
    # 位宽无法区分 ARM64 和 AMD64，未知构建目标交给准入检查拒绝。
    return {"win-amd64": "amd64", "win-arm64": "arm64"}.get(
        sysconfig.get_platform(), ""
    )
