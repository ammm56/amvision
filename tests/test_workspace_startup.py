"""工作台分阶段启动、模型门禁和独立入口恢复回归。"""

import asyncio
from threading import Event
from types import SimpleNamespace as Obj

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.service.api.rest.v1.routes.system.health import system_health_router
from backend.service.api.startup import ProductionRecovery, StartupProgress
from backend.service.application.runtime.deployment.deployment_runtime_reconciler import (
    DeploymentRuntimeReconciler,
)
from backend.service.application.workflows.startup_dependencies import (
    TriggerPlan,
    deployment_channels,
)
from backend.service.infrastructure.http.drain_middleware import HttpDrainMiddleware
from backend.service.infrastructure.http.liveness import ServiceLiveness


def test_early_workspace_allows_login_and_read_but_rejects_mutation():
    """恢复期允许基本导航，不能提前提交或绕过排空。"""
    app = FastAPI()
    live = ServiceLiveness()
    startup = StartupProgress(enabled=True)
    startup.workspace.set()
    app.state.service_liveness = live
    app.state.startup_progress = startup
    app.add_middleware(HttpDrainMiddleware, liveness=live, startup=startup)
    app.include_router(system_health_router, prefix="/api/v1/system")

    @app.post("/api/v1/auth/login")
    @app.post("/api/v1/workflows")
    @app.get("/api/v1/projects")
    def ok():
        """占位路由只用于检验接入状态。"""
        return {}


    with TestClient(app) as client:
        response = client.get("/api/v1/system/startup")
        assert response.headers["cache-control"] == "no-store"
        assert not response.json()["workspace_ready"] and not response.json()["daemon_ready"]
        assert client.get("/api/v1/projects").status_code == 200
        assert client.post("/api/v1/auth/login").status_code == 200
        assert client.post("/api/v1/workflows").status_code == 503
        assert client.post("/api/v1/auth/users").status_code == 503
        startup.background.add(("deployments", "background"))
        optional = {"kind": "deployments", "id": "background", "ready": False}
        required = {"kind": "runtimes", "id": "production", "ready": False}
        startup.observe_required([required, optional])
        assert not client.get("/api/v1/system/startup").json()["workspace_ready"]
        required["ready"] = True
        startup.observe_required([required, optional])
        assert client.get("/api/v1/system/startup").json()["workspace_ready"]
        assert client.post("/api/v1/workflows").status_code == 200
        live.phase = "ready"
        assert client.post("/api/v1/workflows").status_code == 200
        live.phase = "draining"
        assert client.post("/api/v1/workflows").status_code == 503


def test_workspace_handoff_does_not_publish_ready_after_shutdown():
    """关停时等待线程返回，不能迟到发布 ready。"""
    async def run():
        progress = StartupProgress()
        done = Event()
        release = Event()

        def initialize():
            progress.workspace.set()
            assert release.wait(5)

        task = asyncio.create_task(progress.run(initialize, done.set))
        await progress.wait_workspace(task)
        assert not task.done()
        progress.stopping.set()
        release.set()
        await task
        assert not done.is_set()
    asyncio.run(run())


def test_startup_failure_before_handoff():
    """初始化失败不能卡住等待或把工作台标为可用。"""
    async def run():
        progress = StartupProgress()

        def fail():
            raise RuntimeError("migration")

        task = asyncio.create_task(progress.run(fail, lambda: None))
        with pytest.raises(RuntimeError, match="migration"):
            await progress.wait_workspace(task)
        assert progress.failed and not progress.workspace.is_set()
    asyncio.run(run())


def test_channels_use_contract_and_deduplicate_per_mode():
    """同一模型的同步与异步通道分开，忽略禁用节点和无关同名参数。"""
    def node(name, auto=False, enabled=True):
        return {"node_type_id": name, "enabled": enabled, "parameters": {
            "deployment_instance_id": "m", "auto_start_process": auto, "runtime_mode": "async",
        }}
    snapshot = {"nodes": [node("a"), node("a", True), node("b"), node("b", True, False), node("c", True)]}
    assert deployment_channels(snapshot, {"a": "sync", "b": "async"}) == {
        ("m", "sync"): True, ("m", "async"): False,
    }


def test_ready_workflows_do_not_wait_for_other_models():
    """无依赖、依赖预热和旧版本三个入口分别判定。"""
    opened = []
    progress = StartupProgress()
    progress.finished.set()
    workers = {key: {"ready": True, "revision_id": "rev", "generation": 1} for key in "abc"}
    workers["c"]["generation"] = 0
    manager = Obj(service_status_snapshot=lambda: workers)
    plans = [TriggerPlan(key, "snapshot", "rev", 1, "project", (key,), {} if key == "a" else {("m", "sync"): True})
             for key in "abc"]

    def restore(source, snapshot_key, problem):
        assert snapshot_key == "snapshot"
        if not problem:
            opened.append(source)
        return Obj(observed_state="failed" if problem else "running")

    observer = ProductionRecovery(
        Obj(startup_progress=progress, workflow_runtime_worker_manager=manager),
        Obj(restore_planned_source=restore), plans,
    )
    observer._advance(False)
    assert opened == ["a"] and progress.trigger_failed == 1
    observer._channels_ready = lambda _: False
    observer._advance(True)
    assert opened == ["a"]
    observer._channels_ready = lambda _: True
    observer._advance(True)
    observer._advance(True)
    assert opened == ["a", "b"] and not progress.daemon_ready


def test_startup_plan_keeps_manual_and_temporary_intent_separate():
    """只有同项目且节点显式授权的通道可临时启动，手动策略优先。"""
    channels = {(key, "sync"): key != "no" for key in ["temp", "manual", "no", "foreign"]}
    plan = TriggerPlan("wf", "snapshot", "rev", 1, "project", (), channels)
    config = Obj(manual_deployments=("manual",))
    view = lambda key: Obj(project_id="other" if key == "foreign" else "project", device_name="cpu",
                           runtime_backend="openvino", task_type="classification")
    started = []
    binding = Obj(deployment_service=Obj(resolve_process_config=lambda key: key),
                  get_supervisor=lambda _: Obj(start_deployment=started.append))
    state = Obj(deployment_instance_id="temp", runtime_mode="sync", desired_state="stopped", generation=1)
    service = Obj(get_runtime_state=lambda **kwargs: state, validate_recovery_device=lambda _: None)
    reconciler = DeploymentRuntimeReconciler(
        state_service=service, lookup_service=Obj(get_deployment_instance=view),
        settings=config, bindings_by_task_type={"classification": binding}, startup_plan=lambda: [plan, plan],
    )
    background = Obj(deployment_instance_id="other", runtime_mode="async", desired_state="running")
    assert reconciler._startup_order((background,)) == (state, background)
    reconciler._prepare_temporary(state)
    assert state.desired_state == "stopped" and started == ["temp"]
    service.get_runtime_state = lambda **kwargs: Obj(generation=2, desired_state="stopped")
    reconciler._prepare_temporary(state)
    assert started == ["temp"]


def test_fleet_reserves_capacity_without_serializing_spawn():
    """启动门等待互不阻塞，已预留名额计入上限，异常退出立即归还。"""
    from concurrent.futures import ThreadPoolExecutor

    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.runtime.deployment.deployment_process_supervisor import (
        _DeploymentProcessFleetLimiter,
    )

    limiter = _DeploymentProcessFleetLimiter()
    entered = [Event(), Event()]
    release = Event()

    def launch(index):
        entered[index].set()
        assert release.wait(4)
        if index == 1:
            raise RuntimeError("spawn")

    def reserve(action):
        limiter.start_with_capacity(
            state=Obj(process=None, config=Obj(deployment_instance_id="test")),
            max_running_process_count=2, starter=action,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(reserve, lambda: launch(0))
        second = pool.submit(reserve, lambda: launch(1))
        try:
            assert all(event.wait(2) for event in entered)
            with pytest.raises(InvalidRequestError):
                reserve(lambda: None)
        finally:
            release.set()
        first.result()
        with pytest.raises(RuntimeError, match="spawn"):
            second.result()
        reserve(lambda: None)
        assert not limiter._starting


def test_deferred_deployments_and_required_dependency(tmp_path):
    """后台通道按就绪事件恢复；产线实例引用的后台通道提前预热。"""
    from backend.service.infrastructure.ipc.startup_gate import background_blocked

    progress = StartupProgress(enabled=True, background={("deployments", "other")})
    progress.workspace.set()
    progress.hold_background(tmp_path)
    assert background_blocked(tmp_path)
    plan = TriggerPlan("rt", "snapshot", "rev", 1, "project", (), {("model", "sync"): False})
    view = Obj(project_id="project", device_name="cpu", runtime_backend="onnx",
               metadata={"startup_policy": "background"})
    reconciler = DeploymentRuntimeReconciler(
        state_service=Obj(), lookup_service=Obj(get_deployment_instance=lambda _: view),
        settings=Obj(), bindings_by_task_type={}, startup_plan=lambda: [plan], startup_buffers_root=tmp_path,
    )
    states = tuple(Obj(deployment_instance_id=key, runtime_mode="sync") for key in ("model", "other"))
    assert reconciler._startup_order(states) == states[:1]
    progress.observe_required([{"kind": "runtimes", "id": "rt", "ready": False}])
    assert background_blocked(tmp_path)
    progress.observe_required([{"kind": "runtimes", "id": "rt", "ready": True}])
    assert not background_blocked(tmp_path)
    assert reconciler._startup_order(states) == states
    progress.stop()


def test_deferred_trigger_of_required_runtime():
    """同一实例按各自策略恢复入口。"""
    opened = []
    progress = StartupProgress(enabled=True, background={("triggers", "later")})
    progress.finished.set()
    manager = Obj(service_status_snapshot=lambda: {"one": {"ready": True, "revision_id": "rev", "generation": 1}})
    plan = TriggerPlan("one", "snapshot", "rev", 1, "project", ("now", "later"), {})

    def restore(source, *_):
        opened.append(source)
        return Obj(observed_state="running")

    observer = ProductionRecovery(
        Obj(startup_progress=progress, workflow_runtime_worker_manager=manager),
        Obj(restore_planned_source=restore), [plan],
    )
    observer._advance(True)
    assert opened == ["now"]
    progress.admitted.set()
    observer._advance(True)
    assert opened == ["now", "later"]
