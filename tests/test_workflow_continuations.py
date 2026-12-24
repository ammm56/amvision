"""以可控任务状态复测异常重启、主动停机、重复通知和回执丢失。"""

from types import SimpleNamespace as Row

import pytest

from backend.service.application.errors import ResourceConflictError
from backend.service.application.workflows.continuations import Continuations
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)


@pytest.fixture
def source(tmp_path):
    """原始工作流执行历史可以关闭，续接只依赖独立步骤文件和任务记录。"""
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path))
    manager = Row(dataset_storage=storage)
    runtime = Row(project_id="p", created_by="owner", metadata={"workflow_app_version_id": "v1"},
                  workflow_runtime_id="r", desired_state="running", observed_state="running")
    task = Row(project_id="p", state="queued", current_attempt_no=0)
    calls = []

    def register():
        c = Continuations(manager)
        c._task = lambda _: task
        c._authorized = lambda _: True
        c.register(runtime, "first", "done", "task")
        return c

    def admit(rid, req, **kwargs):
        assert rid == "r" and req.entry_key == "task:done"
        assert req.execution_metadata["task_completion"]["submission_id"] == "first"
        return Row(workflow_run=Row(workflow_run_id="next", state="succeeded"))

    def dispatch(admission):
        calls.append(admission.workflow_run.workflow_run_id)
        return admission

    first = register()
    key = first.list_steps("r")[0]["id"]
    task.current_attempt_no = 1
    task.state = "succeeded"
    service = Row(get_workflow_app_runtime=lambda _: runtime, admit_sync_workflow_run=admit,
                  invoke_admitted_sync_workflow_run=dispatch)
    return first, register, runtime, task, key, calls, service


def test_recovery_does_not_repeat(source):
    _, register, _, _, key, calls, service = source
    c = register()
    c.attach("r")
    assert "r" in c._watching
    c.service = service
    c.advance("r", key)
    assert calls == ["next"]
    assert register().list_steps("r") == []


def test_stop_confirm_and_duplicate(source):
    first, register, _, _, key, calls, service = source
    first.pause("r")
    c = register()
    c.service = service
    with pytest.raises(ResourceConflictError):
        c.advance("r", key)
    assert not calls
    c.advance("r", key, actor="operator")
    with pytest.raises(ResourceConflictError):
        c.advance("r", key, actor="operator")
    assert calls == ["next"]


@pytest.mark.parametrize("change", ["cancelled", "failed", "timed_out", "attempt", "project", "version", "permission", "stopped"])
def test_no_invalid_resume(source, change):
    c, _, runtime, task, key, calls, service = source
    c.service = service
    if change == "version":
        runtime.metadata["workflow_app_version_id"] = "v2"
    elif change == "attempt":
        task.current_attempt_no = 2
    elif change == "project":
        task.project_id = "other"
    elif change == "stopped":
        runtime.desired_state = "stopped"
    elif change == "permission":
        c._authorized = lambda _: False
    else:
        task.state = change
    if change == "version":
        with pytest.raises(ResourceConflictError):
            c.advance("r", key)
    else:
        c.advance("r", key)
    assert not calls
    if change == "timed_out":
        assert c.list_steps("r")[0]["state"] == "timed_out"


def test_lost_receipt_is_not_replayed(source):
    c, register, _, _, key, calls, service = source
    c.service = service
    def lost(_):
        calls.append("first")
        raise TimeoutError
    service.invoke_admitted_sync_workflow_run = lost
    with pytest.raises(TimeoutError):
        c.advance("r", key)
    after = register()
    after.attach("r")
    assert not after._watching and after.list_steps("r")[0]["state"] == "dispatching"
    with pytest.raises(ResourceConflictError):
        after.advance("r", key, actor="operator")
    assert calls == ["first"]


def test_two_operators_cannot_confirm_same_step(source):
    """两个请求同时读到待确认时，只有先保存派发编号的调用能执行。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    c, _, _, _, key, calls, service = source
    c.pause("r")
    c.service = service
    barrier = Barrier(2)
    original_admit = service.admit_sync_workflow_run
    rejected = []

    def concurrent_admit(*args, **kwargs):
        barrier.wait(timeout=10)
        return original_admit(*args, **kwargs)

    def submit():
        try:
            return c.advance("r", key, actor="operator")["state"]
        except ResourceConflictError:
            return "conflict"

    service.admit_sync_workflow_run = concurrent_admit
    service.fail_admitted_sync_workflow_run = lambda admission, error: rejected.append(error)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(submit) for _ in range(2)]
        assert sorted(a.result() for a in attempts) == ["completed", "conflict"]
    assert calls == ["next"] and len(rejected) == 1


def test_no_dispatch_after_attempt_changes_during_admission(source):
    """设备或执行组准入后，尚未派发前，任务已重试则归还执行权。"""
    c, _, _, task, key, calls, service = source
    c.service = service
    original_admit = service.admit_sync_workflow_run
    rejected = []

    def changed(*args, **kwargs):
        task.current_attempt_no += 1
        return original_admit(*args, **kwargs)

    service.admit_sync_workflow_run = changed
    service.fail_admitted_sync_workflow_run = lambda admission, error: rejected.append(error)
    with pytest.raises(ResourceConflictError):
        c.advance("r", key)
    c.advance("r", key)
    assert not calls and len(rejected) == 1
    assert c.list_steps("r")[0]["state"] == "attempt_changed"


def test_slow_completion_does_not_block_independent_runtime(source):
    """两个应用同时成功，慢回调解除屏障之前另一个必须先完成，轮询不重复派发。"""
    from threading import Event, Thread

    c, _, runtime, _, _, calls, service = source
    c.manager._stopping = Event()
    c.register(Row(**{**vars(runtime), "workflow_runtime_id": "other"}), "second", "done", "task")
    slow, fast = tuple(c._watching)
    started, release, finished = Event(), Event(), Event()

    def invoke(admission):
        rid = admission.workflow_run.workflow_run_id
        calls.append(rid)
        if rid == slow:
            started.set()
            assert release.wait(10)
        else:
            finished.set()
        return admission

    c.service = service
    service.admit_sync_workflow_run = lambda rid, *a, **kw: Row(workflow_run=Row(workflow_run_id=rid, state="succeeded"))
    service.invoke_admitted_sync_workflow_run = invoke
    loop = Thread(target=c._loop, daemon=True)
    loop.start()
    try:
        assert started.wait(4)
        assert finished.wait(2)
        assert not release.is_set()
    finally:
        release.set()
        c.manager._stopping.set()
        loop.join(5)
    assert not loop.is_alive()
    assert sorted(calls) == sorted([slow, fast])
    assert not c.list_steps(slow) and not c.list_steps(fast)


def test_fair_steps_rotate_across_runtimes_and_jobs():
    """一个实例积压不能抢占全部名额，满载后继续处理未获得名额的实例。"""
    from backend.service.application.workflows.continuations import fair_steps

    pending = {"a": list("12345"), "b": ["1"], "c": ["1"], "d": ["1"], "e": ["1"]}
    first = list(fair_steps(pending, None, {}))
    assert first[:5] == [(rid, "1") for rid in "abcde"]
    again = list(fair_steps(pending, "e", {"a": "1"}))
    assert again[:2] == [("e", "1"), ("a", "2")]
    assert sorted(first) == sorted(again)


def test_completed_steps_remain_deduplicated_after_interrupted_save(source, monkeypatch):
    """先保存派发编号，压缩失败不允许重启后补发。"""
    c, register, _, _, key, calls, service = source
    c.service = service
    save = c.storage.write_json

    def interrupt(path, data):
        if data["steps"][key]["state"] == "completed":
            raise OSError("interrupted")
        save(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(c.storage, "write_json", interrupt)
        with pytest.raises(OSError):
            c.advance("r", key)
    after = register()
    assert after.list_steps("r")[0]["state"] == "dispatching"
    after._change("r", key, "dispatching", "completed")
    assert register()._load("r")[key] == {"state": "completed"}
    assert not register().list_steps("r") and calls == ["next"]


@pytest.mark.parametrize("change", ["ok", "run", "project", "version", "entry", "submission", "attempt", "state", "retry"])
def test_reconcile_requires_same_terminal_run(source, change):
    """核对只能关闭有终态证据的原执行，不能重发。"""
    from backend.contracts.workflows.entries import ROUTE_KEY

    c, register, _, task, key, calls, service = source
    c.service = service
    c._change("r", key, "waiting", "dispatching", run_id="next")
    event = {"task_id": "task", "attempt": 1, "submission_id": "first"}
    run = Row(workflow_run_id="next", workflow_runtime_id="r", project_id="p", workflow_app_version_id="v1",
              state="succeeded", metadata={ROUTE_KEY: "task:done", "task_completion": event})
    events = []
    service.get_workflow_run = lambda _: run
    service._append_workflow_run_event = lambda run, **kw: events.append(kw)
    if change == "run":
        run.workflow_runtime_id = "another"
    if change == "project":
        run.project_id = "wrong"
    if change == "version":
        run.workflow_app_version_id = "v2"
    if change == "entry":
        run.metadata[ROUTE_KEY] = "task:other"
    if change == "submission":
        event["submission_id"] = "other"
    if change == "attempt":
        event["attempt"] = 2
    if change == "state":
        run.state = "running"
    if change == "retry":
        task.current_attempt_no = 2
    if change == "ok":
        assert c.reconcile("r", key, actor="operator")["state"] == "completed"
        assert events[0]["payload"]["actor"] == "operator"
        assert not register().list_steps("r")
    else:
        assert not events
    with pytest.raises(ResourceConflictError):
        c.reconcile("r", key, actor="operator")
    assert not calls and len(events) == (change == "ok")


def test_saturated_pool_serves_next_instance_before_backlog(source):
    """四个名额同时占满，第一个释放的名额须先处理第五个实例。"""
    from threading import Event, Thread

    c, _, runtime, _, _, calls, service = source
    c.manager._stopping = Event()
    for rid in "abcd":
        other = Row(**{**vars(runtime), "workflow_runtime_id": rid})
        for i in range(2):
            c.register(other, "submit", "done", f"job-{i}")
    gates = {rid: Event() for rid in "abcd"}
    started = {rid: Event() for rid in "abcdr"}

    def block(rid, key):
        calls.append((rid, key))
        started[rid].set()
        if rid in gates:
            assert gates[rid].wait(12)
        c._change(rid, key, "waiting", "completed")

    c.advance = block
    c.service = service
    thread = Thread(target=c._loop, daemon=True)
    thread.start()
    try:
        assert all(started[r].wait(4) for r in gates)
        assert not started["r"].is_set()
        gates["a"].set()
        assert started["r"].wait(4)
        assert calls[4][0] == "r"
    finally:
        c.manager._stopping.set()
        for gate in gates.values():
            gate.set()
        thread.join(5)
    assert not thread.is_alive() and len(calls) == len(set(calls))


def test_task_entry_in_worker(tmp_path, monkeypatch):
    """实际子进程必须能将完成通知与普通调用分开执行。"""
    from backend.contracts.workflows.workflow_graph import WorkflowGraphNode as Node
    from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
    from backend.service.application.workflows.runtime.invokes import (
        WorkflowRuntimeInvokeRequest,
    )
    from tests.test_workflow_execution_groups import running
    from tests.test_workflow_project_device_runtime import device_graph

    graph, app = device_graph("notify", "unused")
    event = graph.nodes[-1].model_copy(update={"parameters": {"target_node_id": "var"}})
    nodes = (
        event,
        Node(node_id="var", node_type_id="core.logic.project.get", parameters={"name": "check"}),
        Node(node_id="load", node_type_id="core.event.sdk", parameters={"target_node_id": "job"}),
        Node(node_id="job", node_type_id="custom.amvar.system.task.get", parameters={"task_id": "task-a"}),
        Node(node_id="done", node_type_id="core.event.task",
             parameters={"task_node_id": "job", "target_node_id": "add"}),
        Node(node_id="add", node_type_id="core.logic.project.increment", parameters={"name": "check"}),
    )
    output = graph.template_outputs[0].model_copy(update={"source_node_id": "var", "source_port": "value"})
    graph = graph.model_copy(update={"nodes": nodes, "edges": (), "template_outputs": (output,)})
    with running(tmp_path, (graph, app)) as (service, rid, client, headers):
        req = WorkflowRuntimeInvokeRequest(entry_key="task:done", execution_metadata={
            "workflow_run_record_mode": "full",
            "task_completion": {"task_id": "task-a", "attempt": 1, "submission_id": "first"}
        }, public_response_only=True)
        admission = service.admit_sync_workflow_run(rid, req, created_by="user")
        result = service.invoke_admitted_sync_workflow_run(admission)
        assert result.workflow_run.state == "succeeded", result.workflow_run.metadata.get("error_details")
        # 模拟 Worker 已完成累加，但父进程尚未写回终态。核对仅追加事件。
        steps = service.worker_manager.continuations
        runtime = service.get_workflow_app_runtime(rid)
        rows = {}
        run = result.workflow_run
        steps._add(rows, runtime, "first", "done", "task-a", 1, run.workflow_app_version_id, "dispatching")
        key, = rows
        rows[key]["run_id"] = run.workflow_run_id
        steps._save(rid, rows)
        task = Row(project_id=runtime.project_id, current_attempt_no=1, state="succeeded")
        monkeypatch.setattr(steps, "_task", lambda _: task)
        endpoint = f"/api/v1/workflows/app-runtimes/{rid}/continuations/{key}/reconcile"
        limited = AuthenticatedPrincipal("operator", "user", scopes=("workflows:read", "workflows:write"))
        with monkeypatch.context() as override:
            override.setitem(client.app.dependency_overrides, require_principal, lambda: limited)
            assert client.post(endpoint, headers=headers).status_code == 403
        receipt = client.post(endpoint, headers=headers)
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["run_id"] == run.workflow_run_id
        assert client.post(endpoint, headers=headers).status_code == 409
        events = service.get_workflow_run_events(run.workflow_run_id)
        assert [e.event_type for e in events].count("run.continuation_reconciled") == 1
        response = client.post(f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                               json={}, headers=headers)
        assert response.json()["outputs"]["point"]["value"] == 1
