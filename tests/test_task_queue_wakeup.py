"""验证跨进程任务通知、等待竞态、并发广播和监听故障兜底。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread

import pytest

from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend, LocalFileQueueSettings
from backend.service.infrastructure.queue.task_wakeup import LocalTaskQueueWakeup
from backend.workers.task_manager import BackgroundTaskManager, BackgroundTaskManagerConfig


def test_notification_before_wait_wakes_all_slots(tmp_path):
    """扫描后、等待前收到通知仍唤醒全部执行槽，某个槽不能清除其他槽的提示。"""
    wakeup = LocalTaskQueueWakeup(tmp_path)
    generation = wakeup.snapshot()
    wakeup._notify()
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [executor.submit(wakeup.wait, generation, 30) for _ in range(3)]
        try:
            for future in futures:
                future.result(timeout=1)
        finally:
            wakeup.stop()


def test_native_wakeup_observes_independent_producer(tmp_path):
    """真实独立 Python 进程写入文件队列可唤醒监听者，领取后不因自身删除再次唤醒。"""
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path / "queue")))
    wakeup = queue.create_task_wakeup()
    queue.register_task_consumer_queue("test")
    wakeup.start()
    try:
        assert wakeup._ready.wait(3)
        generation = wakeup.snapshot()
        subprocess.run([
            sys.executable, "-c",
            "import sys; from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend, LocalFileQueueSettings; LocalFileQueueBackend(LocalFileQueueSettings(root_dir=sys.argv[1])).enqueue(queue_name='test', payload={'task_id':'external'})",
            str(queue.root_dir),
        ], cwd=Path(__file__).resolve().parents[1], check=True, timeout=15)
        wakeup.wait(generation, 3)
        assert wakeup.snapshot() > generation
        message = queue.claim_next(queue_name="test", worker_id="test")
        assert message is not None and message.payload["task_id"] == "external"
        queue.complete(message)
        # 让已经收到的批次排空，再验证删除与 completed 写入不触发新通知。
        Event().wait(.25)
        generation = wakeup.snapshot()
        queue.enqueue(queue_name="unrelated", payload={})
        wakeup.wait(generation, .3)
        assert wakeup.snapshot() == generation
        assert queue.claim_next(queue_name="test", worker_id="test") is None
    finally:
        wakeup.stop()
    assert not wakeup._thread.is_alive()


def test_new_queue_subscription_restarts_native_watch(tmp_path):
    """轮转后才访问的消费队列能加入监听，已有订阅不丢失。"""
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path / "queue")))
    wakeup = queue.create_task_wakeup()
    wakeup.register_queue("first")
    wakeup.start()
    try:
        assert wakeup._ready.wait(3)
        wakeup._ready.clear()
        wakeup.register_queue("later")
        assert wakeup._ready.wait(3)
        for name in ("first", "later"):
            generation = wakeup.snapshot()
            queue.enqueue(queue_name=name, payload={})
            wakeup.wait(generation, 2)
            assert wakeup.snapshot() > generation
    finally:
        wakeup.stop()


def test_only_persistent_task_claims_subscribe(tmp_path):
    """持久任务装饰器登记消费目录，原始临时响应队列不进入监听集合。"""
    from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
    from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend

    factory = SessionFactory(DatabaseSettings(url="sqlite:///:memory:"))
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path / "queue")))
    wakeup = queue.create_task_wakeup()
    try:
        decorated = TaskAttemptClaimingQueueBackend(queue_backend=queue, session_factory=factory)
        assert decorated.claim_next(queue_name="persistent", worker_id="test") is None
        assert queue.claim_next(queue_name="temporary-reply", worker_id="test") is None
        assert wakeup._queues == {"persistent"}
    finally:
        wakeup.stop()
        factory.engine.dispose()


@pytest.mark.parametrize("broken_watch", [False, True])
def test_manager_uses_notification_or_original_polling(tmp_path, monkeypatch, broken_watch):
    """通知成功时打断长等待；监听故障时原轮询仍能执行并正常停止。"""
    if broken_watch:
        import watchfiles

        def fail_watch(*_args, **_kwargs):
            """模拟原生监听资源不可用。"""
            raise OSError("watch unavailable")

        monkeypatch.setattr(watchfiles, "watch", fail_watch)
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path / "queue")))
    wakeup = queue.create_task_wakeup()
    consumed, scanned, stop = Event(), Event(), Event()

    class Consumer:
        """通过真实文件队列消费一个任务。"""

        def run_once(self):
            """登记订阅后按既有原子领取规则执行。"""
            queue.register_task_consumer_queue("test")
            message = queue.claim_next(queue_name="test", worker_id="test")
            scanned.set()
            if message is None:
                return False
            queue.complete(message)
            consumed.set()
            return True

    manager = BackgroundTaskManager(
        consumers=(Consumer(),), queue_wakeup=wakeup,
        config=BackgroundTaskManagerConfig(poll_interval_seconds=.1 if broken_watch else 30),
    )
    thread = Thread(target=manager.run_forever, kwargs={"stop_event": stop})
    thread.start()
    try:
        assert scanned.wait(3)
        if broken_watch:
            wakeup._thread.join(3)
            assert not wakeup._thread.is_alive()
        else:
            assert wakeup._ready.wait(3)
        queue.enqueue(queue_name="test", payload={})
        assert consumed.wait(3)
    finally:
        stop.set()
        thread.join(4)
    assert not thread.is_alive()
    assert not wakeup._thread.is_alive()


def test_manager_releases_watcher_when_slot_start_fails(tmp_path, monkeypatch):
    """线程池无法创建执行槽时也关闭监听，不能把资源遗留到进程退出。"""
    wakeup = LocalTaskQueueWakeup(tmp_path)

    def fail_submit(*_args, **_kwargs):
        """模拟创建执行槽失败。"""
        raise RuntimeError("no worker threads")

    monkeypatch.setattr(ThreadPoolExecutor, "submit", fail_submit)
    manager = BackgroundTaskManager(consumers=(), config=BackgroundTaskManagerConfig(), queue_wakeup=wakeup)
    with pytest.raises(RuntimeError, match="no worker threads"):
        manager.run_forever()
    assert not wakeup._thread.is_alive()
