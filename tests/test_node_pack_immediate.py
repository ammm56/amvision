"""同步准入与请求对象生命周期，使用真实工作流、受管包和子进程。"""

from threading import Event, Thread
from types import SimpleNamespace
from weakref import ref

from amvar_node_sdk.examples.build import build
from backend.service.api.rest.v1.routes.workflow_runtime import runs
from backend.service.application.workflows.runtime_service import WorkflowRuntimeService
from backend.service.application.workflows.worker.manager import (
    WorkflowRuntimeWorkerManager,
)
from tests.test_node_pack_workflow_execution import (
    CONSUMER,
    PROVIDER,
    RUNTIMES,
    _change,
    _client,
    _documents,
)
from tests.test_node_pack_workflow_recovery import _publish_and_bind


def test_runtime_query_does_not_retain_service():
    """不强制 gc.collect，最后一个请求引用消失后应立即释放控制面服务。"""
    service = WorkflowRuntimeService(
        settings=None, session_factory=SimpleNamespace(), dataset_storage=None,
        node_catalog_registry=None, worker_manager=None,
    )
    identity = ref(service)
    assert service.queries is not None
    del service
    assert identity() is None


def test_reject_busy_without_automatic_dispatch(tmp_path, monkeypatch):
    """首个调用保持执行权，第二个请求必须立即返回，下一次执行只能来自调用方发起的新请求。"""
    client, factory = _client(tmp_path)
    entered, release = Event(), Event()
    dispatched = []
    receipts = []
    services = []
    original = WorkflowRuntimeWorkerManager.invoke_runtime
    build_service = runs._build_workflow_runtime_service

    def count_service(request):
        """记录同步调用构造的控制面对象，不延长它的生命周期。"""
        instance = build_service(request)
        services.append(ref(instance))
        return instance

    def hold_first(manager, *args, **kwargs):
        """在已取得唯一执行权、提交给真实子进程前暂时阻塞。"""
        dispatched.append(kwargs["workflow_run_id"])
        if len(dispatched) == 1:
            entered.set()
            assert release.wait(15)
        return original(manager, *args, **kwargs)

    try:
        with client:
            for key, path in zip((PROVIDER, CONSUMER), build(tmp_path / "packs"), strict=True):
                _change(client, key, path.read_bytes(), enabled=True)
            runtime, _ = _publish_and_bind(client, _documents(), "immediate")
            url = RUNTIMES + "/" + runtime
            client.post(url + "/start").raise_for_status()

            def post():
                """不带重试的单次请求。"""
                return client.post(url + "/invoke", json={"input_bindings": {}})

            try:
                with monkeypatch.context() as patch:
                    patch.setattr(runs, "_build_workflow_runtime_service", count_service)
                    patch.setattr(WorkflowRuntimeWorkerManager, "invoke_runtime", hold_first)
                    first = Thread(target=lambda: receipts.append(post()))
                    first.start()
                    try:
                        assert entered.wait(15)
                        second = post()
                        assert second.status_code == 409, second.text
                        error = second.json()["error"]
                        assert error["code"] == "workflow_runtime_busy"
                        assert error["details"]["busy_phase"] == "execution"
                        assert first.is_alive() and len(dispatched) == 1
                    finally:
                        release.set()
                        first.join(timeout=20)
                    assert not first.is_alive()
                    assert receipts[0].json()["results"] == {"result": {"mm": 42}}
                    assert len(dispatched) == 1
                    third = post().raise_for_status().json()
                    assert third["results"] == {"result": {"mm": 42}}
                    assert dispatched == [receipts[0].json()["workflow_run_id"], third["workflow_run_id"]]
                    assert len(set(dispatched)) == 2 and len(services) == 3
            finally:
                client.post(url + "/stop").raise_for_status()
    finally:
        factory.engine.dispose()
