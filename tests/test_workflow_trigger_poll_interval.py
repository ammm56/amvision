"""活跃数据交换可以缩短等待，但空闲限速与阻塞等待必须保留。"""
from threading import Event, Lock
from types import SimpleNamespace
import pytest
from backend.service.application.workflows.trigger_sources import local_shared_mailbox_supervisor as module


@pytest.mark.parametrize(("pending", "interval", "expected"), [(None, .001, .001), (False, .001, .00025), (False, .0001, .0001), (True, .001, .001)])
def test_poller_keeps_blocking_and_idle_interval(monkeypatch, pending, interval, expected):
    """一轮无进展后只调用一次 sleep，不引入忙轮询，也不延长显式更短的间隔。"""
    stop = Event()
    calls = []
    def sleep(seconds):
        calls.append(seconds)
        stop.set()
    monkeypatch.setattr(module, "sleep", sleep)
    state = SimpleNamespace(_registered_source_ids={"source"}, _stop_event=stop, process_once=lambda: False, _pending_lock=Lock(),
                            _idle_poll_sleep_count=0, _pending={} if pending is None else {1: SimpleNamespace(task_active=pending, prepare_future=None, output_receipts=())},
                            poll_interval_seconds=interval)
    module.WorkflowTriggerMailboxSupervisor._poll_loop(state)
    assert calls == [expected]
    assert state._idle_poll_sleep_count == 1


def test_poller_dormant_only_without_sources_or_pending():
    """无入口时低频清扫，注册后立即恢复原轮询频率。"""
    stop = Event()
    waits = []
    registered = set()

    def wake(seconds):
        """模拟注册入口唤醒休眠线程。"""
        waits.append(seconds)
        registered.add("source")

    def poll():
        """首轮空闲，随后接到正常的轮询。"""
        if registered:
            stop.set()
            return True
        return False

    state = SimpleNamespace(
        _registered_source_ids=registered, _pending={}, _pending_lock=Lock(),
        _stop_event=stop, _idle_poll_sleep_count=0, poll_interval_seconds=0.001,
        _source_wakeup=SimpleNamespace(wait=wake, clear=lambda: None), process_once=poll,
    )
    module.WorkflowTriggerMailboxSupervisor._poll_loop(state)
    assert waits == [0.02]


@pytest.mark.parametrize(("prepare", "expected"), [(False, .001), (True, .00025)])
def test_full_frame_ack_respects_other_preparations(monkeypatch, prepare, expected):
    """原图读者等待 ACK 不加速轮询，其他入口的 PREPARE 仍按短间隔检查。"""
    stop = Event()
    calls = []
    pending = {1: SimpleNamespace(task_active=False, prepare_future=None, output_receipts=("lease",))}
    if prepare:
        pending[2] = SimpleNamespace(task_active=True, prepare_future=object(), output_receipts=())

    def pause(seconds):
        """记录一次等待并退出测试线程。"""
        calls.append(seconds)
        stop.set()

    monkeypatch.setattr(module, "sleep", pause)
    state = SimpleNamespace(
        _registered_source_ids={"source"}, _pending=pending, _pending_lock=Lock(),
        _stop_event=stop, _idle_poll_sleep_count=0, poll_interval_seconds=.001,
        process_once=lambda: False,
    )
    module.WorkflowTriggerMailboxSupervisor._poll_loop(state)
    assert calls == [expected]
