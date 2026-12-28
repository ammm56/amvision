"""准入、启动监听和故障恢复使用同一份分组及入口配置。"""

import asyncio
from time import monotonic
from types import SimpleNamespace as Obj

import pytest

from backend.service.api import startup
from backend.service.api.deps import auth
from backend.service.application.errors import (
    AuthenticationRequiredError,
    ResourceConflictError,
    WorkflowRuntimeBusyError,
)
from backend.service.application.workflows.readiness import (
    RuntimeScope,
    WorkflowReadiness,
    assess,
)
from backend.service.application.workflows.startup_dependencies import TriggerPlan
from backend.service.application.workflows.worker.group_management import (
    ExecutionGroups,
)
from backend.service.application.workflows.worker.groups import RuntimeGroups
from backend.service.application.workflows.worker.startup import (
    missing_cuda_for_snapshot,
)


def _routes():
    """故障的 PLC 为必需组，扫码和检测都在同一个可选组。"""
    def entry(key, group="line", degraded=False, models=None, devices=()):
        return {
            "entry_id": key, "kind": "trigger", "group_id": group, "devices": devices,
            "channels": models or {}, "required": group == "plc", "allow_when_degraded": degraded,
        }

    return {"trigger:" + item["entry_id"]: item for item in (
        entry("read", "plc", models={("plc", "sync"): False}),
        entry("scan", models={("scan", "async"): True}),
        entry("detect", degraded=True, devices=["camera"]),
    )}


def _workers():
    return {
        "ready": False, "revision_id": "rev", "generation": 1, "fingerprint": "fp",
        "groups": [{"group_id": "line", "ready": True}, {"group_id": "plc", "ready": False}],
        "devices": {"camera": True},
    }


def test_recovery_keeps_sibling_dependencies_and_limits_degraded_admission():
    routes = _routes()
    sources = tuple(Obj(entry_id=s, trigger_source_id=s) for s in ("scan", "detect"))
    progress = startup.StartupProgress()
    progress.finished.set()
    workers = _workers()
    opened = []
    pending = []
    def restore(source, snapshot_key, problem):
        (pending if problem else opened).append(source.entry_id)
        return Obj(observed_state="failed" if problem else "running")

    runtime = Obj(startup_progress=progress, workflow_runtime_worker_manager=Obj(
        service_status_snapshot=lambda: {"runtime": workers}))
    recovery = startup.ProductionRecovery(runtime, Obj(restore_planned_source=restore), [
        TriggerPlan("runtime", "snapshot", "rev", 1, "project", sources, {}, routes=routes)])
    scan, detect = recovery.pending
    assert scan.channels == {("scan", "async"): True, ("plc", "sync"): False}
    assert detect.channels == {("scan", "async"): True}
    assert not recovery._worker_ready(detect, dict(workers, devices={"camera": False}))
    assert not recovery._worker_ready(detect, dict(workers, generation=2))
    recovery._advance(False)
    assert pending == ["scan"] and not opened
    recovery._channels_ready = lambda plan: plan == detect
    recovery._advance(True)
    recovery._advance(True)
    assert opened == ["detect"]


def test_admission_precedence_and_membership():
    workers = _workers()
    routes = _routes()
    result = assess(routes, workers, {("scan", "sync"): True})  # 通道错误
    assert result["entries"]["trigger:detect"]["reason"] == "group_dependency_unavailable"
    assert not result["ready"] and result["failed_groups"] == ["line", "plc"]
    channels = {("scan", "async"): True}
    result = assess(routes, dict(workers, busy_devices={"camera"}), channels)
    row = result["entries"]["trigger:detect"]
    assert row["ready"] and not row["can_accept"] and row["reason"] == "device_busy"
    assert not result["ready"]
    degraded = dict(workers, devices={"camera": False}, busy_devices={"camera"})
    assert assess(routes, degraded, channels)["entries"]["trigger:detect"]["reason"] == "device_unavailable"
    routes["trigger:read"]["required"] = False
    assert assess(routes, workers, channels)["ready"]
    assert not assess(routes, degraded, channels)["ready"]


def test_recheck_active_dependencies_after_status_read():
    workers = _workers()
    scope = RuntimeScope("p", "r", "v", "rev", 1, "fp", _routes())
    scope.bindings["detect"] = [("b", "test", "owner", True)]
    manager = Obj(observe_runtime=lambda _: workers, listener_identity=lambda _: "owner")
    readiness = WorkflowReadiness(manager)
    model = {("scan", "async"): True}
    handle = Obj(workflow_runtime_id="r", runtime_generation=1, workflow_runtime_revision_id="rev")
    readiness.publish(monotonic(), {"r": scope}, model)
    assert readiness.query("p", "r", "detect")["can_accept"]
    readiness.require(handle, "trigger:detect", workers)
    with pytest.raises(WorkflowRuntimeBusyError) as busy:
        readiness.require(handle, "trigger:detect", dict(workers, busy_devices={"camera"}))
    assert busy.value.details["reason"] == "device_busy"
    workers["devices"]["camera"] = False
    with pytest.raises(ResourceConflictError):
        readiness.require(handle, "trigger:detect", workers)
    workers["devices"]["camera"] = True
    readiness.publish(monotonic()-6, {"r": scope}, model)
    assert readiness.query("p", "r", "detect")["reason"] == "status_stale"
    readiness.invalidate("status_collection_failed")
    with pytest.raises(ResourceConflictError):
        readiness.require(handle, "trigger:detect", workers)


def test_group_recovery_is_bounded_and_reset_on_explicit_start():
    group = RuntimeGroups("runtime", "rev", 1, "fp", _routes())
    runtime = Obj(active_revision_id="rev", revision_generation=1, worker_instance_id=group.instance_id)
    for attempt in range(1, 4):
        ExecutionGroups._record_group_failure(group, runtime, "plc", TimeoutError("read"))
        assert group.recovery["plc"]["retryable"] == (attempt < 3)
    ExecutionGroups._record_group_failure(group, runtime, "line", PermissionError("denied"))
    assert group.recovery["line"]["retryable"] is False
    ExecutionGroups._schedule_group_recovery(Obj(_recovery_threads={}), group, runtime, monotonic()+40, 3)
    assert not RuntimeGroups("runtime", "rev", 1, "fp", _routes()).recovery


@pytest.mark.parametrize("required", [True, False])
def test_optional_gpu_group_does_not_disable_cpu_group(monkeypatch, required):
    from tests.test_workflow_execution_groups import _graph
    template, _ = _graph(required=required)
    payload = template.model_dump(mode="json")
    target = next(n for n in payload["nodes"] if n["node_id"] == "count")
    target["parameters"].update(deployment_instance_id="model")
    monkeypatch.setattr("backend.service.application.workflows.worker.startup.has_nvidia_cuda_device", lambda: False)
    monkeypatch.setattr("backend.service.application.workflows.worker.startup.requires_nvidia", lambda x: True)
    fake_uow = Obj(deployments=Obj(get_deployment_instance=lambda _: Obj(project_id="p")))
    # 启动检查在访问部署时才导入工作单元，替换它的定义位置。
    monkeypatch.setattr("backend.service.infrastructure.db.unit_of_work.SqlAlchemyUnitOfWork", lambda _: fake_uow)
    from contextlib import nullcontext
    assert missing_cuda_for_snapshot(Obj(template_snapshot_object_key="k", project_id="p"),
                                     Obj(read_json=lambda _: payload), Obj(create_session=nullcontext)) is required


def test_only_simultaneous_requests_share_authorization(monkeypatch):
    """同轮不同令牌不合并，撤销令牌后下次查询不得命中旧授权。"""
    loop_state = Obj()
    reads = []
    allowed = {"one": 1, "two": 2}
    async def read(_, request):
        token = request.headers["authorization"]
        reads.append(token)
        return allowed.get(token)

    async def run():
        def request(token):
            return Obj(headers={"authorization": token}, app=Obj(state=loop_state), state=Obj())
        items = [request("one"), request("two"), request("one")]
        assert await asyncio.gather(*(auth.require_polling_principal(r) for r in items)) == [1, 2, 1]
        assert sorted(reads) == ["one", "two"] and not loop_state.pending_status_readers
        allowed.clear()
        with pytest.raises(AuthenticationRequiredError):
            await auth.require_polling_principal(request("one"))
        assert len(reads) == 3 and not loop_state.pending_status_readers

    monkeypatch.setattr(auth, "run_in_threadpool", read)
    asyncio.run(run())
