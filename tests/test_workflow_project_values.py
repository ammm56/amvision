"""项目公共变量的并发累计、保留和失败边界。"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.project_runtime.variables import (
    ProjectVariables,
    bindings,
)
from backend.service.application.workflows.worker.variables import InstanceVariables
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)


def graph(**parameters):
    """读写同一变量的多个独立入口。"""
    return bindings({"nodes": [
        {"node_id": op, "node_type_id": "core.logic.project." + op, "parameters": {"name": "count", **parameters}}
        for op in ("get", "increment", "clear", "set")
    ]})


def test_concurrent_project_counter_and_restart(tmp_path):
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path))
    values = ProjectVariables(storage)
    shared = graph()
    with ThreadPoolExecutor(8) as workers:
        list(workers.map(lambda _: values.commit("a", shared, [("increment", 1)]), range(1000)))
    assert values.snapshot("a", shared) == {"get": 1000}
    assert not values.snapshot("b", shared)
    persistent = graph(name="batch", retain=True)
    values.commit("a", persistent, [("set", 10), ("increment", 2)])
    recovered = ProjectVariables(storage)
    assert not recovered.snapshot("a", shared)
    assert recovered.snapshot("a", persistent) == {"get": 12}
    plain = graph(name="batch")
    assert recovered.snapshot("a", plain) == {"get": 12}
    recovered.commit("a", plain, [("clear", True)])
    assert not ProjectVariables(storage).snapshot("a", persistent)
    recovered.commit("a", persistent, [("set", False)])
    recovered.commit("a", plain, [("set", 0)])
    assert recovered.snapshot("a", plain)["get"] is not False
    assert recovered.snapshot("a", plain) == {"get": 0}
    assert not ProjectVariables(storage).snapshot("a", persistent)


def test_unauthorized_or_failed_batch_has_no_partial_writes(tmp_path, monkeypatch):
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path))
    values = ProjectVariables(storage)
    allowed = graph(retain=True)
    for last in (("unknown", 1), ("get", 2), ("increment", False), ("set", "x" * 65536)):
        with pytest.raises(InvalidRequestError):
            values.commit("a", allowed, [("increment", 1), last])
        assert not values.snapshot("a", allowed)
    instance = InstanceVariables()

    def failed(*args):
        raise OSError("模拟保存失败")

    monkeypatch.setattr(storage, "write_json", failed)
    with pytest.raises(OSError):
        instance.merge({"a": 2}, before_apply=lambda: values.commit("a", allowed, [("set", 3)]))
    assert not instance.snapshot() and not values.snapshot("a", allowed)
