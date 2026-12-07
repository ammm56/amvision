"""Worker 合作退出窗口必须共用预算，且不能阻止最终进程组回收。"""

from types import SimpleNamespace

import pytest

from backend.workers import shutdown


@pytest.fixture
def clock(monkeypatch):
    """用单调时钟推进等待，避免测试依赖机器负载或真实睡眠。"""
    elapsed = [0.0]
    monkeypatch.setattr(shutdown.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(shutdown.time, "sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    return elapsed


def test_worker_shutdown_uses_one_budget_for_all_processes(clock):
    """六个未响应的 Worker 只消耗一次预算，不能累加为六倍。"""
    processes = [SimpleNamespace(poll=lambda: None) for _ in range(6)]
    shutdown.wait_for_worker_exit(processes, timeout_seconds=5)
    assert clock[0] == pytest.approx(5)


def test_worker_shutdown_returns_when_last_process_exits(clock):
    """较早退出和非零退出的进程不拖住最后一个正常退出的进程。"""
    processes = [
        SimpleNamespace(poll=lambda: 1),
        SimpleNamespace(poll=lambda: 0 if clock[0] >= 0.1 else None),
        SimpleNamespace(poll=lambda: 0 if clock[0] >= 0.3 else None),
    ]
    shutdown.wait_for_worker_exit(processes)
    assert clock[0] == pytest.approx(0.3)


@pytest.mark.parametrize("processes", [[], [SimpleNamespace(poll=lambda: 0)]])
def test_worker_shutdown_has_no_minimum_wait(clock, processes):
    """没有存活 Worker 时不增加停止延迟。"""
    shutdown.wait_for_worker_exit(processes)
    assert clock[0] == 0


@pytest.mark.parametrize("timeout", [-1, float("nan"), float("inf")])
def test_worker_shutdown_rejects_unbounded_budget(timeout):
    """错误预算不能造成无限退出等待。"""
    with pytest.raises(ValueError):
        shutdown.wait_for_worker_exit([], timeout_seconds=timeout)


@pytest.mark.parametrize("wait_fails", [False, True])
def test_development_shutdown_reclaims_groups_after_cooperative_wait(tmp_path, monkeypatch, wait_fails):
    """先等待自行退出，再按逆序回收全部组；等待失败也必须回收。"""
    from backend.workers import supervisor as module

    supervisor = module.DevelopmentWorkerSupervisor(app_root=tmp_path)
    supervisor.topology = SimpleNamespace(state="stopping")
    first, second = object(), object()
    supervisor.processes = [SimpleNamespace(process=process, profile=SimpleNamespace(profile_id=str(index))) for index, process in enumerate((first, second))]
    events = []

    def wait(processes):
        """检查等待阶段仍持有全部 Worker 的归属。"""
        assert list(processes) == [first, second]
        events.append("wait")
        if wait_fails:
            raise OSError("模拟等待观察失败")

    monkeypatch.setattr(module, "wait_for_worker_exit", wait)
    monkeypatch.setattr(module, "_stop_process_tree", lambda process: events.append(process))
    supervisor._stop_workers()
    assert events == ["wait", second, first]
    assert supervisor.processes == []


def test_failed_topology_does_not_add_cooperative_wait(tmp_path, monkeypatch):
    """故障 Topology 不宣称正常停止，也不增加等待。"""
    from backend.workers import supervisor as module

    supervisor = module.DevelopmentWorkerSupervisor(app_root=tmp_path)
    supervisor.topology = SimpleNamespace(state="failed")
    monkeypatch.setattr(module, "wait_for_worker_exit", lambda _: pytest.fail("故障状态不应等待正常退出"))
    supervisor._stop_workers()


def test_failed_topology_write_does_not_publish_in_memory_state(tmp_path, monkeypatch):
    """停止通知写入失败时不能在内存中声称已经通知 Worker。"""
    from backend.workers import supervisor as module

    supervisor = module.DevelopmentWorkerSupervisor(app_root=tmp_path)
    previous = SimpleNamespace(
        topology_epoch_id="epoch-test", model_copy=lambda **_: SimpleNamespace(state="stopping"),
    )
    supervisor.topology = previous

    def fail(*_):
        """模拟目录不可写；不访问真实数据目录。"""
        raise OSError("模拟 Topology 写入失败")

    monkeypatch.setattr(module, "write_worker_contract", fail)
    with pytest.raises(OSError):
        supervisor._update_topology_state("stopping")
    assert supervisor.topology is previous
