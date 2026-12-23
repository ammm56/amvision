"""多组并发前先验证实例变量的隔离、原子容量限制与回执归属。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
from time import monotonic
from types import SimpleNamespace

import pytest

from backend.service.application.errors import (
    InvalidRequestError, OperationCancelledError, OperationTimeoutError, ResourceConflictError,
)
from backend.service.application.workflows.snapshot_execution import _InstanceDraft
from backend.service.application.workflows.worker.manager import WorkflowRuntimeWorkerManager
from backend.service.application.workflows.worker.state_events import StateEvents, Subscription
from backend.service.application.workflows.worker.variables import InstanceVariables


def test_merge_only_explicit_keys():
    """两个并发调用各自看到相同的初始值，外部修改引用不构成隐式写入。"""
    store = InstanceVariables()
    store.merge({"nested": [1]})
    barrier = Barrier(2)

    def commit(key):
        draft = _InstanceDraft(store.snapshot())
        assert draft == {"nested": [1]}
        draft["nested"].append(2)
        draft[key] = {"key": [key]}
        draft[key]["key"].clear()
        barrier.wait(5)
        store.merge(draft.changes)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(commit, ["a", "b"]))
    assert store.snapshot() == {"nested": [1], "a": {"key": ["a"]}, "b": {"key": ["b"]}}


def test_atomic_limit():
    store = InstanceVariables()
    store.merge({"a": "x" * 33000})
    for changes in ({"b": "y" * 33000, "c": 1}, {"a": float("nan")}, {" ": 1}):
        with pytest.raises(InvalidRequestError):
            store.merge(changes)
        assert store.snapshot() == {"a": "x" * 33000}


def test_failed_cancelled_and_stale_do_not_commit():
    manager = WorkflowRuntimeWorkerManager.__new__(WorkflowRuntimeWorkerManager)
    manager._lock = Lock()
    manager.state_events = StateEvents()
    handle = SimpleNamespace(variables=InstanceVariables(), expected_shutdown=False,
                             project_id="p", workflow_runtime_id="rt",
                             state_routes={"updated": ("change", {"scope": "instance", "name": "work"})},
                             active_execution_token_id="token", active_execution_run_id="run")
    token = SimpleNamespace(_handle=handle, token_id="token", workflow_runtime_id="rt", workflow_run_id="run")
    listener = Subscription(handle, None, None)
    manager.state_events._groups["worker"] = listener
    manager._handles = {"rt": handle}
    manager._execution_tokens = {"token": token}
    message = {"instance_changes": {"work": "ok"}, "workflow_run_id": "run"}
    cancel = Event()
    cancel.set()
    with pytest.raises(OperationCancelledError):
        manager._commit_instance_changes(token, message, cancel, monotonic()+2)
    cancel.clear()
    with pytest.raises(OperationTimeoutError):
        manager._commit_instance_changes(token, message, cancel, monotonic()-1)
    manager._handles.clear()
    with pytest.raises(ResourceConflictError):
        manager._commit_instance_changes(token, message, cancel, monotonic()+2)
    assert handle.variables.snapshot() == {}
    assert listener.take() is None
    manager._handles["rt"] = handle
    manager._commit_instance_changes(token, message, cancel, monotonic()+2)
    assert handle.variables.snapshot() == {"work": "ok"}
    node, (change, _, _) = listener.take()
    assert node == "updated" and change["value"] == "ok"
    assert listener.take() is None
