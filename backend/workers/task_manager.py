"""后台任务管理器。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Event, local
from typing import Callable, Protocol


class BackgroundTaskConsumer(Protocol):
    """描述可被后台任务管理器调度的消费者。"""

    def run_once(self) -> bool:
        """执行一次任务消费。

        返回：
        - 当实际处理了一条任务时返回 True；否则返回 False。
        """

        ...


class TaskQueueWakeup(Protocol):
    """定义可丢失的任务到达提示；超时后仍使用原消费者扫描。"""

    def start(self) -> None:
        """启动通知资源。"""
        ...

    def stop(self) -> None:
        """释放通知资源并唤醒等待者。"""
        ...

    def snapshot(self) -> int:
        """读取当前通知代数。"""
        ...

    def wait(self, generation: int, timeout: float) -> None:
        """在给定代数之后等待下一次通知或轮询超时。"""
        ...


@dataclass(frozen=True)
class BackgroundTaskManagerConfig:
    """描述后台任务管理器配置。

    字段：
    - max_concurrent_tasks：最大并发任务数。
    - poll_interval_seconds：空闲轮询间隔秒数。
    """

    max_concurrent_tasks: int = 1
    poll_interval_seconds: float = 1.0


class BackgroundTaskManager:
    """按固定并发上限调度后台任务消费者。"""

    def __init__(
        self,
        *,
        consumers: tuple[BackgroundTaskConsumer, ...],
        config: BackgroundTaskManagerConfig,
        queue_wakeup: TaskQueueWakeup | None = None,
    ) -> None:
        """初始化后台任务管理器。

        参数：
        - consumers：要调度的后台任务消费者列表。
        - config：后台任务管理配置。
        - queue_wakeup：可选的队列变化通知，失败或丢失时仍按原周期领取。
        """

        self.consumers = consumers
        self.config = config
        self.queue_wakeup = queue_wakeup
        # 每个常驻执行槽独立轮转，避免繁忙的首个消费者饿死后续队列。
        self._consumer_cursor = local()

    def run_available_tasks(self) -> int:
        """并发处理当前可领取的任务。

        返回：
        - 当前批次成功领取并执行的任务数量。
        """

        max_workers = max(1, self.config.max_concurrent_tasks)
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [
                executor.submit(self._run_next_available_task)
                for _ in range(max_workers)
            ]
            return sum(1 for future in futures if future.result())

    def run_forever(
        self,
        stop_event: Event | None = None,
        *,
        health_check: Callable[[], None] | None = None,
    ) -> None:
        """持续轮询并执行后台任务。

        参数：
        - stop_event：可选的停止事件；触发后退出循环。
        - health_check：主监督循环每轮执行的轻量健康检查。
        """

        event = stop_event or Event()
        max_workers = max(1, self.config.max_concurrent_tasks)
        with ExitStack() as stack:
            executor = stack.enter_context(ThreadPoolExecutor(max_workers=max_workers))
            # LIFO 保证先停止执行槽和监听，再等待 executor；构造 future 失败也能清理。
            if self.queue_wakeup is not None:
                stack.callback(self.queue_wakeup.stop)
            stack.callback(event.set)
            if self.queue_wakeup is not None:
                self.queue_wakeup.start()
            futures = [
                executor.submit(self._run_worker_loop, event)
                for _ in range(max_workers)
            ]
            try:
                while not event.is_set():
                    if health_check is not None:
                        health_check()
                    for future in futures:
                        if future.done():
                            error = future.exception()
                            if error is not None:
                                event.set()
                                raise error
                    event.wait(0.2)
            finally:
                # Ctrl+C 会先打断主线程；必须先通知常驻 worker loop 退出，
                # 否则 ThreadPoolExecutor 关闭时会一直等待仍在轮询的线程。
                event.set()
                for future in futures:
                    future.cancel()

    def _run_next_available_task(self) -> bool:
        """尝试从已注册消费者中执行下一条可用任务。

        返回：
        - 当某个消费者实际处理了一条任务时返回 True；否则返回 False。
        """

        count = len(self.consumers)
        start = getattr(self._consumer_cursor, "index", 0)
        for offset in range(count):
            index = (start + offset) % count
            self._consumer_cursor.index = (index + 1) % count
            consumer = self.consumers[index]
            if consumer.run_once():
                return True

        return False

    def _run_worker_loop(self, stop_event: Event) -> None:
        """持续占用一个 worker 槽位并轮询可执行任务。

        说明：
        - 旧实现按批次提交 future，并等待整批 future 完成。
        - 当一个长训练任务占住批次时，后续新入队任务无法被空闲槽继续领取。
        - 这里让每个槽位常驻轮询，保证后续提交的任务能被空闲槽及时消费。
        """

        while not stop_event.is_set():
            generation = self.queue_wakeup.snapshot() if self.queue_wakeup is not None else 0
            processed = self._run_next_available_task()
            if not processed:
                timeout = max(0.1, self.config.poll_interval_seconds)
                if self.queue_wakeup is not None:
                    self.queue_wakeup.wait(generation, timeout)
                else:
                    stop_event.wait(timeout)
