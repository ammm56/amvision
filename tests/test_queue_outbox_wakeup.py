"""验证提交后唤醒仅减少等待，事务回滚、跨进程兜底和停止语义保持不变。"""

from threading import Event

import pytest

from backend.service.application.errors import PersistenceOperationError
from backend.service.application.tasks.queue_outbox import (
    QueueOutboxDispatcher,
    QueueOutboxDispatcherSettings,
    build_queue_outbox_message,
)
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend, LocalFileQueueSettings


@pytest.fixture
def factory(tmp_path):
    """为真实事务测试创建独立文件数据库。"""
    value = SessionFactory(DatabaseSettings(url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}"))
    initialize_database_schema(value.engine)
    yield value
    value.engine.dispose()


def add_message(uow, message_id="wake-test"):
    """添加待提交的测试任务投递消息。"""
    uow.queue_outbox.add_message(build_queue_outbox_message(
        message_id=message_id, queue_name="test", payload={"task_id": message_id},
    ))


@pytest.mark.parametrize("outcome", ["commit", "rollback", "close"])
def test_notification_requires_successful_commit(factory, outcome):
    """未提交及回滚消息不通知，普通后续提交不产生陈旧通知。"""
    uow = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        add_message(uow)
        uow.flush()
        assert not factory.outbox_wakeup.is_set()
        getattr(uow, outcome)()
        assert factory.outbox_wakeup.is_set() == (outcome == "commit")
        factory.outbox_wakeup.clear()
        uow.commit()
        assert not factory.outbox_wakeup.is_set()
    finally:
        uow.close()


def test_failed_commit_does_not_notify(factory):
    """唯一约束失败时不唤醒；回滚清除标记后可复用 Session。"""
    uow = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        add_message(uow)
        uow.commit()
        factory.outbox_wakeup.clear()
        add_message(uow)
        with pytest.raises(PersistenceOperationError):
            uow.commit()
        assert not factory.outbox_wakeup.is_set()
        uow.rollback()
        uow.commit()
        assert not factory.outbox_wakeup.is_set()
    finally:
        uow.close()


@pytest.mark.parametrize("separate_factory", [False, True])
def test_dispatcher_wakes_or_falls_back_to_polling(factory, tmp_path, separate_factory, monkeypatch):
    """同进程通知打断长等待，独立工厂提交则仍由定时扫描投递。"""
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path / "queue")))
    dispatcher = QueueOutboxDispatcher(
        session_factory=factory, queue_backend=queue,
        settings=QueueOutboxDispatcherSettings(poll_interval_seconds=.05 if separate_factory else 30),
    )
    waiting, delivered = Event(), Event()
    original_wait, original_enqueue = dispatcher._wakeup.wait, queue.enqueue

    def wait(timeout=None):
        """确认 dispatcher 已到达空闲等待。"""
        waiting.set()
        return original_wait(timeout)

    def enqueue(**kwargs):
        """先写真实文件队列，再记录可供消费的结果。"""
        result = original_enqueue(**kwargs)
        delivered.set()
        return result

    monkeypatch.setattr(dispatcher._wakeup, "wait", wait)
    monkeypatch.setattr(queue, "enqueue", enqueue)
    writer = SessionFactory(factory.settings) if separate_factory else factory
    dispatcher.start()
    try:
        assert waiting.wait(2)
        uow = SqlAlchemyUnitOfWork(writer.create_session())
        try:
            add_message(uow)
            uow.commit()
        finally:
            uow.close()
        assert delivered.wait(2), "不能等待 30 秒轮询周期才开始投递"
    finally:
        dispatcher.stop()
        if separate_factory:
            writer.engine.dispose()
    message = queue.claim_next(queue_name="test", worker_id="test")
    assert message is not None
    assert queue.claim_next(queue_name="test", worker_id="test") is None


def test_commit_between_empty_scan_and_wait_is_not_lost(factory, tmp_path, monkeypatch):
    """空扫描刚结束时提交的新消息不能因进入等待而丢失唤醒。"""
    queue = LocalFileQueueBackend(LocalFileQueueSettings(root_dir=str(tmp_path / "queue")))
    dispatcher = QueueOutboxDispatcher(
        session_factory=factory, queue_backend=queue,
        settings=QueueOutboxDispatcherSettings(poll_interval_seconds=30),
    )
    original = dispatcher.dispatch_once
    delivered = Event()
    scans = [0]

    def dispatch_once():
        """在第一次空扫描之后的精确窗口提交事务。"""
        count = original()
        scans[0] += 1
        if scans[0] == 1:
            assert count == 0
            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                add_message(uow)
                uow.commit()
            finally:
                uow.close()
        elif count:
            delivered.set()
        return count

    monkeypatch.setattr(dispatcher, "dispatch_once", dispatch_once)
    dispatcher.start()
    try:
        assert delivered.wait(2)
    finally:
        dispatcher.stop()
