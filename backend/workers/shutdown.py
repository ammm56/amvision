"""在 Topology 停止通知之后给 Worker 一个共同的退出窗口。"""

from collections.abc import Iterable
import math
import time
from typing import Protocol


class WorkerProcess(Protocol):
    """只观察 Supervisor 已拥有的进程，不查找或接管其他进程。"""

    def poll(self) -> int | None:
        """返回进程退出码；尚未退出时返回 None。"""
        ...


def wait_for_worker_exit(
    processes: Iterable[WorkerProcess], *, timeout_seconds: float = 5.0,
) -> None:
    """共用有界时间等待自行退出，后续进程组回收仍由调用方负责。

    调用前必须成功发布当前 Topology 的 stopping 状态。窗口覆盖默认两秒
    心跳周期和主循环退出；在途任务超过窗口时不延长停止预算。
    """
    if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
        raise ValueError("Worker 退出窗口必须是有限非负秒数")
    pending = list(processes)
    deadline = time.monotonic() + timeout_seconds
    while pending:
        pending = [process for process in pending if process.poll() is None]
        remaining = deadline - time.monotonic()
        if not pending or remaining <= 0:
            return
        time.sleep(min(0.05, remaining))
