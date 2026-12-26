"""空白恢复进程的领取、并发和停机边界。"""

from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Event
from types import SimpleNamespace

import pytest

from backend.service.application.workflows.worker import reserve


@pytest.mark.parametrize("shutdown", [False, True])
def test_reserve_is_single_use_and_never_blocks_on_import(monkeypatch, shutdown):
    """预导入期间走原启动路径。就绪后两个竞争者最多一个取得进程。"""
    manager = SimpleNamespace(_stopping=Event(), _spawn_slots=BoundedSemaphore(1))
    released = []
    ready = Event()
    slot = SimpleNamespace(ready=ready, start=lambda: None, close=lambda: released.append(True),
                           process=SimpleNamespace(is_alive=lambda: True))
    monkeypatch.setattr(reserve, "WorkerSlot", lambda _: slot)
    bank = reserve.RecoveryReserve(manager)
    bank.prepare()
    bank.thread.join(5)
    assert bank.take() is None and bank.slot is slot
    assert manager._spawn_slots.acquire(blocking=False)
    manager._spawn_slots.release()
    if not shutdown:
        ready.set()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: bank.take(), range(2)))
        assert sum(item is slot for item in results) == 1
    manager._stopping.set()
    bank.close()
    bank.close()
    assert released == ([True] if shutdown else [])


def test_dead_reserve_falls_back_to_normal_start():
    """空白进程故障后只释放旧通道，不把旧句柄交给业务。"""
    bank = reserve.RecoveryReserve(None)
    released = []
    bank.slot = SimpleNamespace(process=SimpleNamespace(is_alive=lambda: False),
                                close=lambda: released.append(True))
    assert bank.take() is None
    assert bank.take() is None
    assert released == [True]
