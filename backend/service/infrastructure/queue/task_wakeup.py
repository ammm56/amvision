"""本地持久任务队列的可丢失唤醒提示；任务所有权始终由原子 claim 决定。"""

from __future__ import annotations

import logging
from pathlib import Path
from threading import Condition, Event, Thread

from backend.service.application.ports.queue import normalize_queue_path_component

LOGGER = logging.getLogger(__name__)


class LocalTaskQueueWakeup:
    """仅监听当前 Worker 的持久任务 pending 目录，按代数广播给空闲执行槽。"""

    def __init__(self, root_dir: Path) -> None:
        """保存队列根目录；构造阶段不启动线程或扫描磁盘。"""
        self.root_dir = root_dir
        self._condition = Condition()
        self._queues: set[str] = set()
        self._generation = 0
        self._closed = False
        self._restart = Event()
        self._ready = Event()
        self._thread: Thread | None = None

    def register_queue(self, queue_name: str) -> None:
        """记录消费者实际领取的固定队列，不订阅临时推理响应目录。"""
        name = normalize_queue_path_component(queue_name, field_name="queue_name")
        with self._condition:
            if self._closed or name in self._queues:
                return
            self._queues.add(name)
            self._ready.clear()
            self._restart.set()
            self._condition.notify_all()

    def snapshot(self) -> int:
        """在扫描队列之前读取代数，避免扫描与等待之间丢失通知。"""
        with self._condition:
            return self._generation

    def wait(self, generation: int, timeout: float) -> None:
        """等待新通知或原轮询超时；广播不清除其他槽位尚未观察到的通知。"""
        with self._condition:
            self._condition.wait_for(
                lambda: self._closed or self._generation != generation,
                timeout=timeout,
            )

    def start(self) -> None:
        """异步启动监听；初次注册前仅等待，不延迟 Worker 执行已有任务。"""
        with self._condition:
            if self._closed:
                raise RuntimeError("任务队列监听已关闭")
            if self._thread is not None:
                return
            self._thread = Thread(target=self._watch, name="task-queue-wakeup", daemon=True)
            try:
                self._thread.start()
            except BaseException:
                self._thread = None
                raise

    def stop(self) -> None:
        """结束原生监听并唤醒全部执行槽；返回前确认监听线程已退出。"""
        with self._condition:
            self._closed = True
            self._restart.set()
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=2)
            if self._thread.is_alive():
                raise RuntimeError("任务队列监听未按时停止")

    def _notify(self) -> None:
        """广播一批新文件变化，不携带任务内容、不改写任何持久化状态。"""
        with self._condition:
            self._generation += 1
            self._condition.notify_all()

    def _watch(self) -> None:
        """复用已有 watchfiles；监听故障只记录一次并退回原定时领取。"""
        try:
            from watchfiles import Change, watch

            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or bool(self._queues))
                    if self._closed:
                        return
                    paths = tuple(self.root_dir / name / "pending" for name in sorted(self._queues))
                    self._restart.clear()
                for path in paths:
                    path.mkdir(parents=True, exist_ok=True)

                def is_pending_write(change: Change, path: str) -> bool:
                    """忽略领取造成的删除和原子写临时文件，避免自身处理反复唤醒。"""
                    return change in (Change.added, Change.modified) and path.endswith(".json")

                for changes in watch(
                    *paths, watch_filter=is_pending_write, recursive=False,
                    debounce=40, step=20, rust_timeout=200, yield_on_timeout=True,
                    stop_event=self._restart, force_polling=False, poll_delay_ms=1000,
                ):
                    with self._condition:
                        if self._restart.is_set():
                            break
                        self._ready.set()
                    if changes:
                        self._notify()
                if not self._restart.is_set():
                    LOGGER.warning("任务队列变化监听已结束，继续使用定时领取")
                    return
        except Exception:
            LOGGER.warning("任务队列变化监听不可用，继续使用定时领取", exc_info=True)
