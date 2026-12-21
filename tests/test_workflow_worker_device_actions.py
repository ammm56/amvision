"""跨越 Worker 命令、状态回执与资源登记边界的设备维护回归。"""

from dataclasses import replace
from queue import Queue
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace

import pytest

from backend.contracts.workflows.device_status import RuntimeDeviceAction
from backend.service.application.errors import (
    OperationTimeoutError,
    ResourceConflictError,
    ServiceConfigurationError,
    WorkflowRuntimeBusyError,
)
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkerResourceWatch,
    WorkflowWorkerIdentity,
)
from backend.service.application.workflows.worker import manager as manager_module
from backend.service.application.workflows.worker.device_actions import (
    execute_device_command,
)
from backend.service.application.workflows.worker.health import (
    WorkflowRuntimeWorkerState,
    build_synthetic_runtime_state,
)
from tests.test_workflow_worker_manager_cleanup import (
    _acquire_test_token,
    _build_test_workflow_runtime,
    _build_token_worker_manager,
)


def action(**changes):
    """构造已确认的维护请求，changes 用于模拟过期或非法字段。"""
    return {
        "format_id": "amvar.runtime-device-action.v1",
        "action": "release",
        "provider": "test",
        "serial_number": "A",
        "workflow_runtime_revision_id": "r",
        "runtime_generation": 2,
        "worker_instance_id": "worker-2",
        "state_token": "before",
        "reason": " 工位检修 ",
        "confirmed": True,
        **changes,
    }


def ready():
    """模拟仅允许释放的已连接设备。"""
    return {
        "format_id": "amvar.runtime-device-status.v1",
        "provider": "test",
        "serial_number": "A",
        "state_token": "before",
        "state": "idle",
        "available": True,
        "actions": ["release"],
    }


@pytest.fixture
def worker():
    """装配固定身份的运行实例及其心跳快照，不访问硬件或数据库。"""
    runtime = _build_test_workflow_runtime(
        revision_id="r", generation=2, fingerprint="fp"
    )
    manager = _build_token_worker_manager(runtime)
    manager._async_runs = {}
    rid = runtime.workflow_runtime_id
    handle = manager._handles[rid]
    watch = WorkerResourceWatch()
    assert watch.publish("slot", ready())
    handle.latest_runtime_state = WorkflowRuntimeWorkerState(
        "running",
        instance_id="worker-2",
        loaded_snapshot_fingerprint="fp",
        health_summary={"worker_resources": watch.snapshot()},
    )
    handle.latest_runtime_state_monotonic = monotonic()
    return manager, handle, runtime, watch


@pytest.mark.parametrize(
    "invalid",
    [
        {"reason": "   "},
        {"confirmed": 1},
        {"confirmed": False},
        {"state_token": ""},
        {"serial_number": " "},
        {"action": "open!"},
        {"action": "a" * 33},
        {"runtime_generation": True},
        {"runtime_generation": 0},
        {"extra": "raw"},
    ],
)
def test_request_requires_bounded_target_and_confirmation(invalid):
    """禁止操作扩展字段、非法动作名、缺失原因或不明确的操作对象。"""
    with pytest.raises(ValueError):
        RuntimeDeviceAction.model_validate(action(**invalid))


def test_registration_and_device_state_are_scoped_and_isolated(worker):
    """快照中的列表与写入方、读取方隔离，注销后令牌立即失效。"""
    _, _, _, watch = worker
    original = ready()
    assert watch.publish("slot", original)
    original["actions"].append("reset")
    watch.snapshot()["devices"][0]["actions"].clear()
    assert watch.snapshot()["devices"][0]["actions"] == ["release"]
    watch.register_device_handler("test", lambda _: pytest.fail("不应调用"))
    with pytest.raises(ResourceConflictError):
        watch.register_device_handler("test", lambda _: {})
    for invalid in (
        {"action": "reset"},
        {"serial_number": "B"},
        {"state_token": "old"},
    ):
        with pytest.raises(ResourceConflictError):
            watch.apply_device_action(action(**invalid))
    watch.unregister_device_handler("test")
    watch.unregister_device_handler("test")
    assert "devices" not in watch.snapshot()
    with pytest.raises(ResourceConflictError):
        watch.apply_device_action(action())


def test_provider_owns_action_vocabulary(worker):
    """不同提供方可声明各自的动作，合法标识也不可越过已发布的白名单。"""
    _, _, _, watch = worker
    calls = []

    def apply(request):
        """用未内置的设备动作验证提供方收到的标识。"""
        calls.append(request["action"])
        return dict(ready(), actions=[], state_token="updated")

    watch.register_device_handler("test", apply)
    assert watch.publish("slot", dict(ready(), actions=["calibrate_2", "self-test"]))
    with pytest.raises(ResourceConflictError):
        watch.apply_device_action(action(action="release"))
    watch.apply_device_action(action(action="self-test"))
    assert calls == ["self-test"]


def test_providers_can_share_slot_key_and_serial(worker):
    """两包使用同一内部键和序列号时，发布、维护、失效和清理均按提供方隔离。"""
    _, _, _, watch = worker
    other = dict(ready(), provider="other", actions=["calibrate"])
    assert watch.publish("slot", other, provider="other")
    watch.register_device_handler("test", lambda _: pytest.fail("不应接收其他包命令"))
    watch.register_device_handler(
        "other", lambda _: dict(other, actions=[], state_token="new")
    )
    watch.remove("slot")
    assert len(watch.snapshot()["devices"]) == 2
    result = watch.apply_device_action(action(provider="other", action="calibrate"))
    assert result["provider"] == "other"
    assert not watch.publish("slot", dict(other, available=1), provider="other")
    assert watch.snapshot()["devices"][0]["provider"] == "test"
    assert watch.publish("slot", other, provider="other")
    assert not watch.publish("slot", ready(), provider="other")
    assert watch.snapshot()["devices"][0]["provider"] == "test"
    assert watch.publish("slot", other, provider="other")
    watch.remove("slot", provider="other")
    watch.remove("slot", provider="other")
    assert watch.snapshot()["devices"][0]["provider"] == "test"
    assert watch.publish("slot", other, provider="other")
    watch.unregister_device_handler("test")
    assert [d["provider"] for d in watch.snapshot()["devices"]] == ["other"]


def test_action_reply_from_previous_registration_is_rejected(worker):
    """即使同一提供方重新登记同一回调，旧命令也不能作为当前设备的成功回执。"""
    _, _, _, watch = worker

    def replace_registration(_):
        """模拟原回调返回前完成注销并重新登记。"""
        watch.unregister_device_handler("test")
        watch.register_device_handler("test", replace_registration)
        assert watch.publish("slot", dict(ready(), state_token="new"))
        return dict(ready(), state_token="stale")

    watch.register_device_handler("test", replace_registration)
    with pytest.raises(ResourceConflictError):
        watch.apply_device_action(action())
    assert watch.snapshot()["devices"][0]["state_token"] == "new"


@pytest.mark.parametrize(
    "devices",
    [
        [],
        [dict(ready(), provider="other")],
        [dict(ready(), state_token="new")],
        [dict(ready(), actions=["calibrate"])],
        [dict(ready(), available=1)],
        [ready(), ready()],
    ],
)
def test_unadvertised_device_action_never_enters_ipc(worker, devices):
    """缺少节点包、令牌过期或设备有歧义时不向 Worker 发命令，后续业务仍能执行。"""
    manager, handle, runtime, _ = worker
    handle.latest_runtime_state.health_summary["worker_resources"]["devices"] = devices
    handle.request_queue = SimpleNamespace(put=lambda _: pytest.fail("不应发命令"))
    with pytest.raises(ResourceConflictError):
        manager.apply_device_action(handle.workflow_runtime_id, action=action())
    assert not handle.device_action_active and not handle.pending_responses
    token = _acquire_test_token(manager, runtime, "run")
    assert manager.release_execution_token(token)


@pytest.mark.parametrize(
    "fault", ["runtime", "revision", "generation", "instance", "fingerprint", "expired"]
)
def test_worker_rechecks_identity_and_deadline_before_dispatch(worker, fault):
    """入口已放行的过期命令也不能由另一个 Worker 迟到执行。"""
    _, handle, _, watch = worker
    watch.register_device_handler("test", lambda _: pytest.fail("不应执行命令"))
    identity = WorkflowWorkerIdentity(
        handle.workflow_runtime_id, "r", 2, "fp", "worker-2"
    )
    command = {
        "message_id": "req",
        "workflow_runtime_id": "other"
        if fault == "runtime"
        else handle.workflow_runtime_id,
        "expected_snapshot_fingerprint": "other" if fault == "fingerprint" else "fp",
        "action": action(
            workflow_runtime_revision_id="old" if fault == "revision" else "r",
            runtime_generation=1 if fault == "generation" else 2,
            worker_instance_id="old" if fault == "instance" else "worker-2",
        ),
        "deadline_monotonic": monotonic() + (-1 if fault == "expired" else 1),
    }
    assert execute_device_command(command, identity, watch)["device_action_error"] == (
        "expired" if fault == "expired" else "conflict"
    )


@pytest.mark.parametrize("busy", ["acquired", "async", "in_flight", "current_run"])
def test_maintenance_never_queues_behind_run(worker, busy):
    """同步已准入、异步已登记、等待响应和心跳仍在运行都要拒绝维护。"""
    manager, handle, runtime, _ = worker
    if busy == "acquired":
        token = _acquire_test_token(manager, runtime, "run")
    elif busy == "async":
        manager._async_runs["run"] = SimpleNamespace(workflow_app_runtime=runtime)
    elif busy == "in_flight":
        handle.active_run_request_ids["run"] = "message"
    else:
        handle.latest_runtime_state = replace(
            handle.latest_runtime_state, current_run_id="run"
        )
    with pytest.raises(WorkflowRuntimeBusyError):
        manager.apply_device_action(handle.workflow_runtime_id, action=action())
    if busy == "acquired":
        assert manager.release_execution_token(token)
    assert not handle.request_lock.locked() and not handle.pending_responses


@pytest.mark.parametrize("fault", ["stale", "fingerprint", "expired", "changed"])
def test_invalid_runtime_never_receives_command(worker, fault):
    """心跳陈旧、指纹不符、资源超期和切版均在入队前拒绝。"""
    manager, handle, _, watch = worker
    if fault == "stale":
        handle.latest_runtime_state_monotonic -= handle.heartbeat_timeout_seconds
    elif fault == "fingerprint":
        handle.expected_snapshot_fingerprint = "changed"
    elif fault == "expired":
        watch.fail("cleanup")
        resources = watch.snapshot()
        assert not resources["devices"][0]["actions"]
        handle.latest_runtime_state.health_summary["worker_resources"] = resources
    else:
        handle.runtime_generation += 1
    with pytest.raises(ResourceConflictError):
        manager.apply_device_action(handle.workflow_runtime_id, action=action())
    assert not handle.request_lock.locked() and not handle.pending_responses


def test_command_uses_state_reply_and_rejects_replay(worker):
    """复用正常的响应线程更新心跳，回调内可发布快照，成功后重放不会再次调用。"""
    manager, handle, runtime, watch = worker
    rid = handle.workflow_runtime_id
    calls = []

    def release(request):
        """在资源锁外发布结果，维护期间禁止其他执行取得同一槽位。"""
        calls.append(request["reason"])
        assert watch.snapshot()["active_count"] == 1
        with pytest.raises(WorkflowRuntimeBusyError):
            _acquire_test_token(manager, runtime, "run")
        result = dict(
            ready(),
            state="released",
            available=False,
            state_token="after",
            actions=["reconnect"],
        )
        assert watch.publish("slot", result)
        return dict(result, raw=object())

    def dispatch(command):
        """在测试队列中模拟命令主循环，保留真实的回执关联与身份检查。"""
        assert command["message_type"] == "device-action"
        identity = WorkflowWorkerIdentity(rid, "r", 2, "fp", "worker-2")
        result = execute_device_command(command, identity, watch)
        handle.response_queue.put(
            {
                "message_type": "runtime-state",
                "request_id": command["message_id"],
                "workflow_runtime_id": rid,
                "workflow_runtime_revision_id": "r",
                "runtime_generation": 2,
                "worker_instance_id": "worker-2",
                "instance_id": "worker-2",
                "snapshot_fingerprint": "fp",
                "loaded_snapshot_fingerprint": "fp",
                "observed_state": "running",
                "health_summary": {"worker_resources": watch.snapshot()},
                **result,
            }
        )

    watch.register_device_handler("test", release)
    handle.request_queue = SimpleNamespace(put=dispatch)
    handle.response_queue = Queue()
    reader = Thread(target=manager._run_response_loop, args=(handle,), daemon=True)
    reader.start()
    try:
        with manager.runtime_lifecycle_guard(rid, acquisition_mode="reject"):
            status = manager.apply_device_action(rid, action=action())
        assert status["state"] == "released" and "raw" not in status
        assert manager.get_runtime_health(rid).health_summary["worker_resources"][
            "devices"
        ] == [status]
        with pytest.raises(ResourceConflictError):
            manager.apply_device_action(rid, action=action())
        assert calls == ["工位检修"]
        assert not handle.device_action_active and not handle.pending_responses
    finally:
        handle.response_stop_event.set()
        reader.join(1)


def test_heartbeat_loss_revokes_actions_without_changing_history(worker):
    """失联摘要保留历史诊断，不再允许复用设备。"""
    _, handle, _, _ = worker
    previous = handle.latest_runtime_state
    failed = build_synthetic_runtime_state(
        previous_state=previous, observed_state="failed", last_error="心跳超时"
    )
    status = failed.health_summary["worker_resources"]["devices"][0]
    assert (
        not status["available"]
        and status["actions"] == []
        and status["state_token"] is None
    )
    assert previous.health_summary["worker_resources"]["devices"][0]["actions"] == [
        "release"
    ]


def test_action_result_consumes_token_even_without_explicit_publish(worker):
    """提供方仅回传快照时也不允许重复操作。"""
    _, _, _, watch = worker
    watch.register_device_handler(
        "test",
        lambda _: dict(
            ready(), state="released", available=False, actions=[], state_token="after"
        ),
    )
    assert watch.apply_device_action(action())["state"] == "released"
    with pytest.raises(ResourceConflictError):
        watch.apply_device_action(action())


@pytest.mark.parametrize(
    "changes",
    [{"serial_number": "B"}, {"provider": "unknown"}, {"state_token": "before"}],
)
def test_provider_cannot_return_another_or_stale_device(worker, changes):
    """拒绝错误实例下的设备或仍带旧令牌的回执。"""
    _, _, _, watch = worker
    result = dict(ready(), state_token="after")
    result.update(changes)
    watch.register_device_handler("test", lambda _: result)
    with pytest.raises(ServiceConfigurationError):
        watch.apply_device_action(action())


def test_async_admission_during_maintenance_releases_inputs(worker):
    """维护操作正占有槽位时，不接受或保留另一个异步执行。"""
    manager, handle, runtime, _ = worker
    released = []
    manager.cleanup_parent_local_buffer_leases = released.append
    with (
        manager._reserve_device_action(
            handle.workflow_runtime_id, RuntimeDeviceAction.model_validate(action())
        ),
        pytest.raises(WorkflowRuntimeBusyError),
    ):
        manager.submit_async_run(
            workflow_app_runtime=runtime,
            workflow_run_id="run",
            input_bindings={},
            execution_metadata={"lease": "source"},
            timeout_seconds=1,
            callbacks=SimpleNamespace(),
        )
    assert released == [{"lease": "source"}] and not manager._async_runs
    assert not handle.request_lock.locked()


def test_action_timeout_retires_process_before_releasing_slot(worker, monkeypatch):
    """模拟原生操作没有返回，父进程须停止进程组且不能再次分配运行权。"""
    manager, handle, runtime, _ = worker
    manager._recovery_scan_requested = Event()
    manager._monitor_wake_event = Event()
    stopped = []
    handle.process.stop_group = lambda timeout: stopped.append(
        handle.request_lock.locked()
    )
    handle.request_queue = SimpleNamespace(
        put=lambda _: None, close=lambda: None, join_thread=lambda: None
    )
    handle.response_queue = handle.request_queue
    monkeypatch.setattr(manager_module, "DEVICE_ACTION_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(OperationTimeoutError):
        manager.apply_device_action(handle.workflow_runtime_id, action=action())
    assert (
        stopped == [True] and handle.cleanup_completed and not handle.pending_responses
    )
    with pytest.raises(ServiceConfigurationError):
        _acquire_test_token(manager, runtime, "later")
