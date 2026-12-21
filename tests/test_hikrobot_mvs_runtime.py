"""不加载厂商库，核对常连接准入、线程、隔离和故障回收。"""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event, get_ident
from time import monotonic, sleep

import pytest

from backend.service.application.workflows.service_runtime import worker_resources
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from backend.service.application.workflows.service_runtime.worker_resources import (
    WorkflowWorkerIdentity,
)
from tests.hikrobot_mvs_package import connections
from tests.test_hikrobot_mvs_controls import AUTO, FLASH, INPUT, QUALITY, WHITE
from tests.test_hikrobot_mvs_controls import industrial as industrial  # noqa: PLC0414 - 复用数字 IO 夹具
from tests.test_hikrobot_mvs_nodes import (
    SERIAL,
    SESSION,
    InvalidRequestError,
    OperationCancelledError,
    ResourceInUseError,
    ServiceConfigurationError,
    get_or_create_workflow_resource_scope,
)
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 复用模拟设备

RUNTIME = {"serial_number": SERIAL, "connection_scope": "runtime"}


def context(instance="worker-1"):
    """构造与正式 Worker 相同的宿主上下文，所有相机操作仍经过真实节点。"""
    return WorkflowServiceNodeRuntimeContext(
        session_factory=None,
        dataset_storage=None,
        worker_identity=WorkflowWorkerIdentity("runtime", "rev", 1, "fp", instance),
    )


@pytest.fixture
def worker(rig):
    """仅在测试装配提供连接检查，结束时总是先回收工作流再回收进程。"""
    rig.fake.MV_CC_IsDeviceConnected = lambda: rig.fake.fault != "offline"
    ctx = context()
    try:
        yield ctx
    finally:
        rig.scope.close()
        ctx.close()


def shot(rig, worker, **changes):
    """同一工作流中独立采集一次，每拍创建和归还一个新会话。"""
    return rig.run(
        "capture-frame", params={**RUNTIME, **changes}, runtime_context=worker
    )["summary"]["value"]


def test_runtime_requires_trusted_owner_and_editor_is_short_lived(rig, worker):
    """伪造 metadata 不能让临时执行长期占有设备。预览只能临时使用。"""
    meta = {
        "workflow_runtime_id": "runtime",
        "worker_instance_id": "worker-1",
        "execution_image_registry": rig.images,
    }
    with pytest.raises(ServiceConfigurationError, match="正式"):
        rig.run("open-device", params=RUNTIME, meta=meta)
    assert not rig.fake.events
    meta["_preview_execution"] = True
    result = rig.run("capture-frame", params=RUNTIME, meta=meta)
    assert "connection" not in result["summary"]["value"]
    assert rig.fake.events[-3:] == ["close", "destroy", "finalize"]
    shot(rig, worker)
    with pytest.raises(ResourceInUseError):
        rig.run("capture-frame", params=RUNTIME, meta=meta)
    with pytest.raises(ServiceConfigurationError, match="所属"):
        shot(
            rig,
            replace(
                worker,
                worker_identity=replace(worker.worker_identity, runtime_generation=2),
            ),
        )
    assert rig.fake.events.count("open") == 2


def test_same_thread_across_callers_and_no_state_leak(rig, worker, tmp_path):
    """不同调用线程共用一个设备线程。参数、帧、会话、序列号引用各自隔离。"""
    event = rig.fake.event
    threads = set()

    def trace(name):
        """记下每次 SDK 事件的执行线程。"""
        threads.add(get_ident())
        return event(name)

    rig.fake.event = trace
    opened = rig.run("open-device", params=RUNTIME, runtime_context=worker)
    old = opened["session"]
    ref = rig.run("set-exposure-gain", old, {"gain_db": 4})["session"]
    marker = next(tmp_path.glob("*.settings"))
    protection = json.loads(marker.read_text(encoding="utf-8"))
    assert protection["format_id"] == "amvar.hikrobot.settings-guard.v1"
    assert protection["generation"] == old["generation"]
    assert (
        protection["connection_id"]
        == opened["summary"]["value"]["connection"]["connection_id"]
    )
    captured = rig.run("capture-frame", ref, SESSION)
    result = rig.run("close-device", captured["session"])["summary"]["value"]
    assert result["closed"] and result["connection"]["session_closed"]
    assert (
        result["connection"]["device_connected"] and not result["connection"]["reused"]
    )
    assert not list(tmp_path.glob("*.settings"))
    assert rig.fake.values == rig.fake.initial
    with ThreadPoolExecutor(max_workers=1) as pool:
        second = pool.submit(shot, rig, worker, exposure_us=1200).result(timeout=10)
    assert second["connection"]["reused"] and second["shot_index"] == 1
    assert second["generation"] != old["generation"]
    assert (
        second["connection"]["connection_id"] == result["connection"]["connection_id"]
    )
    assert rig.fake.values == rig.fake.initial
    with pytest.raises(InvalidRequestError):
        rig.run("capture-frame", captured["session"], SESSION)
    assert get_ident() not in threads
    assert not worker.close() and not worker.close()
    assert len(threads) == 1
    for action in ("init", "enum", "open", "close", "destroy", "finalize"):
        assert rig.fake.events.count(action) == 1


def test_external_then_software_on_same_handle(industrial, worker, tmp_path):
    """跨工件从外触发频闪切回软件触发，选择器、自动量和线路状态不得遗留。"""
    run = industrial.run
    ref = run("open-device", params=RUNTIME, runtime_context=worker)["session"]
    for key, params in (
        ("set-trigger", INPUT),
        ("set-strobe", FLASH),
        ("set-exposure-gain", AUTO),
        ("set-white-balance", WHITE),
        ("set-image-quality", QUALITY),
    ):
        ref = run(key, ref, params)["session"]
    for _ in range(2):
        ref = run(
            "capture-frame",
            ref,
            {**SESSION, "ready_mode": "matched"},
            inputs={"ready": {"value": {"matched": True}}},
        )["session"]
    assert list(tmp_path.glob("*.strobe")) and list(tmp_path.glob("*.settings"))
    assert not industrial.scope.close()
    assert not list(tmp_path.glob("*.strobe")) and not list(tmp_path.glob("*.settings"))
    assert industrial.fake.values == industrial.fake.initial
    next_run = {
        "workflow_run_id": "next",
        "execution_image_registry": industrial.images,
    }
    try:
        summary = run(
            "capture-frame",
            params={**RUNTIME, "exposure_us": 1200},
            runtime_context=worker,
            meta=next_run,
        )["summary"]["value"]
        assert (
            summary["connection"]["reused"] and summary["trigger_source"] == "Software"
        )
        assert not industrial.lines["Line1"]["StrobeEnable"]
        assert (
            industrial.fake.events.count("open")
            == industrial.fake.events.count("trigger")
            == 1
        )
        assert (
            industrial.fake.events.count("free")
            == industrial.fake.events.count("stop")
            == 3
        )
    finally:
        get_or_create_workflow_resource_scope(next_run).close()


def test_claim_does_not_queue_while_opening(rig, worker):
    """建连期间第二个请求直接失败，不在首个请求结束后补触发。"""
    started, resume = Event(), Event()
    original = rig.fake.MV_CC_OpenDevice

    def wait(*args):
        """挂起一次建连。"""
        started.set()
        assert resume.wait(10)
        return original(*args)

    rig.fake.MV_CC_OpenDevice = wait
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(shot, rig, worker)
        try:
            assert started.wait(10)
            with pytest.raises(ResourceInUseError):
                rig.run("open-device", params=RUNTIME, runtime_context=worker, meta={})
        finally:
            resume.set()
        assert future.result(timeout=10)["shot_index"] == 1
    assert rig.fake.events.count("trigger") == 1


def test_device_constraints_ownership_and_policy(rig, worker, monkeypatch):
    """同一设备禁止改变策略、接口和型号，另一个实例或预览也不得抢占。"""
    monkeypatch.setattr(connections, "MAX_DEVICES", 1)
    first = rig.run("open-device", params=RUNTIME, runtime_context=worker)["session"]
    for value in ("run", "runtime"):
        with pytest.raises(InvalidRequestError, match="会话拍摄"):
            rig.run("capture-frame", first, {**SESSION, "connection_scope": value})
    with pytest.raises(InvalidRequestError, match="不属于"):
        rig.run("capture-frame", first, SESSION, meta={}, runtime_context=worker)
    rig.run("close-device", first)
    with pytest.raises(InvalidRequestError, match="混用"):
        rig.start()
    with pytest.raises(InvalidRequestError, match="型号"):
        shot(rig, worker, expected_model="other")
    with pytest.raises(InvalidRequestError, match="接口"):
        shot(rig, worker, transport="usb3")
    with pytest.raises(ResourceInUseError, match="上限"):
        shot(rig, worker, serial_number="009")
    other = context("worker-2")
    try:
        with pytest.raises(ResourceInUseError):
            rig.run("open-device", params=RUNTIME, runtime_context=other, meta={})
        assert shot(rig, worker, transport="gige", expected_model="MV-TEST")[
            "connection"
        ]["reused"]
        assert not worker.close()
        assert not shot(rig, other)["connection"]["reused"]
    finally:
        other.close()


@pytest.mark.parametrize("extension", ["pending", "strobe", "settings"])
def test_warm_borrow_rechecks_persistent_protection(rig, worker, tmp_path, extension):
    """已有句柄不能绕过保护记录，记录内容损坏也不放行。"""
    shot(rig, worker)
    marker = next(tmp_path.glob("*.lock")).with_suffix("." + extension)
    marker.write_bytes(b"")
    with pytest.raises(ServiceConfigurationError, match="核对"):
        shot(rig, worker)
    with pytest.raises(ServiceConfigurationError, match="核对"):
        rig.run("open-device", params={"serial_number": SERIAL}, meta={})
    assert marker.exists()
    assert rig.fake.events.count("trigger") == rig.fake.events.count("close") == 1


def test_disconnect_discards_handle_and_never_replays_shot(rig, worker):
    """离线借用立即失败，后台重建不得重复上次曝光，恢复后仅接受新调用。"""
    first = shot(rig, worker)["connection"]
    rig.fake.fault = "offline"
    with pytest.raises(ServiceConfigurationError, match="断开") as failure:
        shot(rig, worker)
    assert failure.value.details["trigger_status"] == "not_issued"
    assert rig.fake.events.count("trigger") == rig.fake.events.count("close") == 1
    with pytest.raises(ServiceConfigurationError, match="重连"):
        shot(rig, worker)
    rig.fake.fault = ""
    deadline = monotonic() + 5
    while not worker.resource_watch.snapshot()["devices"][0]["available"]:
        assert monotonic() < deadline
        sleep(0.01)
    assert len(rig.fake.shots) == 1
    recovered = shot(rig, worker)["connection"]
    assert (
        recovered["connection_id"] != first["connection_id"] and not recovered["reused"]
    )
    assert rig.fake.events.count("enum") == rig.fake.events.count("trigger") == 2


@pytest.mark.parametrize("fault", ["trigger", "cancel", "receive", "free", "stop"])
def test_fault_after_command_disposes_and_blocks_retry(rig, worker, tmp_path, fault):
    """不重放不确定的拍摄，缓冲归还或停流失败还须上报作用域异常。"""
    rig.fake.fault = fault
    cancel = Event()
    if fault == "cancel":
        rig.fake.cancel = cancel
    with pytest.raises(
        OperationCancelledError if fault == "cancel" else ServiceConfigurationError
    ):
        rig.run(
            "capture-frame",
            params=RUNTIME,
            runtime_context=worker,
            node_cancellation_event=cancel,
        )
    assert list(tmp_path.glob("*.pending"))
    assert bool(rig.scope.close()) == (fault in ("free", "stop"))
    with pytest.raises(ServiceConfigurationError, match="未决"):
        rig.run("open-device", params=RUNTIME, runtime_context=worker, meta={})
    assert rig.fake.events.count("trigger") == rig.fake.events.count("close") == 1


def test_failed_shot_restore_remains_visible_at_scope_close(rig, worker, tmp_path):
    """局部恢复弹出历史后，即使没有剩余写入，也不能清除参数保护。"""
    rig.fake.fault = "restore"
    with pytest.raises(ServiceConfigurationError):
        shot(rig, worker, gain_db=4)
    assert rig.scope.close_errors and list(tmp_path.glob("*.settings"))
    assert rig.fake.events.count("close") == 1


def test_multi_device_teardown_continues_after_first_error(rig, worker):
    """两台相机共享 SDK 引用，单台关闭失败不能跳过其余设备及最终反初始化。"""
    shot(rig, worker)
    shot(rig, worker, serial_number="009")
    assert rig.fake.events.count("init") == 1
    rig.fake.fault = "close"
    assert worker.close() and worker.close()
    assert rig.fake.events.count("close") == rig.fake.events.count("destroy") == 2
    assert rig.fake.events.count("finalize") == 1


def test_shutdown_never_closes_under_active_lease(rig, worker):
    """异常停止遇到借用必须报告失败，保留使用权直到原会话归还。"""
    meta = {}
    rig.run("open-device", params=RUNTIME, runtime_context=worker, meta=meta)
    assert worker.close()
    assert "close" not in rig.fake.events
    assert not get_or_create_workflow_resource_scope(meta).close()
    assert rig.fake.events.count("close") == 1


def test_expired_worker_still_restores_before_exiting(rig, worker, monkeypatch):
    """超期后禁止新发令，原有设置和物理占用仍须清理。"""
    ref = rig.run("open-device", params=RUNTIME, runtime_context=worker)["session"]
    ref = rig.run("set-exposure-gain", ref, {"gain_db": 4})["session"]
    monkeypatch.setattr(worker_resources, "monotonic", lambda: 0)
    with worker.resource_watch.operation("other", 1.0):
        monkeypatch.setattr(worker_resources, "monotonic", lambda: 2)
    with pytest.raises(ServiceConfigurationError, match="超期"):
        rig.run("capture-frame", ref, SESSION)
    assert not rig.fake.shots and rig.fake.values == rig.fake.initial
    assert rig.scope.close_errors
    assert rig.fake.events.count("close") == 1


def test_missing_connection_probe_only_disables_runtime(rig, worker):
    """绑定能力不足时禁止常连接，原有短连接仍可使用。"""
    del rig.fake.MV_CC_IsDeviceConnected
    with pytest.raises(ServiceConfigurationError, match="连接状态"):
        shot(rig, worker)
    assert not rig.fake.shots
    assert rig.fake.events[-3:] == ["close", "destroy", "finalize"]
    rig.run(
        "capture-frame",
        params={"serial_number": SERIAL},
        meta={"execution_image_registry": rig.images},
    )
    assert rig.fake.events.count("trigger") == 1


def test_failed_device_release_keeps_exclusion_until_worker_exit(rig, worker):
    """关闭失败时其他实例不能凭设备锁已释放误判为可接管。"""
    shot(rig, worker)
    rig.fake.fault = "close"
    assert worker.close()
    rig.fake.fault = ""
    with pytest.raises(ResourceInUseError):
        rig.run("open-device", params={"serial_number": SERIAL}, meta={})
    assert rig.fake.events.count("open") == 1
