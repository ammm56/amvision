"""相机操作受节点总时限和单次取帧时限双重约束。"""

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic, sleep

from amvar_node_sdk.devices import DeviceTimeout


@dataclass(frozen=True, slots=True)
class DeviceBudget:
    """check 检查宿主取消，deadline_monotonic 是不可延长的总时限。"""

    check: Callable[[], None] | None
    deadline_monotonic: float

    @classmethod
    def start(cls, request, seconds):
        """节点本地时限不得超出宿主剩余时长。"""
        deadline = monotonic() + min(seconds, request.control.remaining_seconds())
        return cls(request.devices.checkpoint, deadline)

    def child(self, seconds):
        """进一步收紧单拍时限。"""
        return DeviceBudget(
            self.check, min(self.deadline_monotonic, monotonic() + seconds)
        )

    def remaining_seconds(self):
        """返回可用时长，单位秒。"""
        return max(0.0, self.deadline_monotonic - monotonic())

    def checkpoint(self):
        """取消后仅允许在既定时限内清空已发出的软件触发预览帧。"""
        if self.check is not None:
            self.check()
        if not self.remaining_seconds():
            raise DeviceTimeout("设备操作超时")

    def wait_interruptibly(self, seconds):
        """等待光源稳定或下一帧，最长每 20 ms 检查一次取消。"""
        end = monotonic() + seconds
        while True:
            self.checkpoint()
            delay = end - monotonic()
            if delay <= 0:
                return
            sleep(min(delay, self.remaining_seconds(), 0.02))
