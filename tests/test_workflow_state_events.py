"""项目变量只按项目和名称共享，状态事件不改变变量的可读性。"""

from types import SimpleNamespace as Row

from backend.nodes.core_nodes.support.entries import event_spec
from backend.nodes.core_nodes.support.project_state import project_spec
from backend.service.application.workflows.worker.state_events import StateEvents, Subscription


def test_project_variable_node_fields():
    """图中没有额外的业务标识、来源约束，也不要求读取者知道保留策略。"""
    for kind, fields in {
        "get": {"default"}, "set": {"retain"}, "clear": set(), "increment": {"delta", "retain"},
    }.items():
        schema = project_spec(kind).node_definition.parameter_schema
        assert set(schema["properties"]) == {"name"} | fields
        assert set(schema["required"]) == {"name"}
    for kind in ("change", "timeout"):
        schema = event_spec(kind, "状态", "变量事件").node_definition.parameter_schema
        assert not {"work_order", "version", "require_live_source", "max_age_ms"} & schema["properties"].keys()


def test_project_events_scope_and_timeout():
    """另一项目的同名操作不派发，实例变量不串到同项目的其他应用。"""
    clock = [0]
    routes = {
        "watch": ("change", {"name": "x"}),
        "local": ("change", {"name": "x", "scope": "instance"}),
        "alarm": ("timeout", {"name": "x", "timeout_ms": 500}),
    }
    listener = Row(project_id="a", variables=object(), workflow_runtime_id="watcher", state_routes=routes)
    group = Subscription(listener, None, None, clock=lambda: clock[0])
    bus = StateEvents()
    bus._groups["watcher"] = group
    writer = Row(project_id="b", variables=object())
    zero = {"value": 0}
    first = {"x": (None, zero)}
    bus.notify(writer, first, first, [])
    assert group.take() is None
    writer.project_id = "a"
    bus.notify(writer, first, first, [])
    key, (value, chain, _) = group.take()
    assert key == "watch" and value["initial"] and value["value"] == 0
    clock[0] = .25
    bus.notify(writer, {}, {"x": (zero, zero)}, [])
    clock[0] = .5
    assert group.take() is None
    clock[0] = .75
    assert group.take()[0] == "alarm"
    clock[0] = 10
    assert group.take() is None
    bus.notify(writer, {}, {"x": (zero, {"value": False})}, [])
    assert group.take()[1][0]["value"] is False
    bus.notify(writer, {}, first, chain)
    assert group.take() is None
    bus.notify(listener, first, {}, [])
    assert group.take()[0] == "local"
    bus.notify(listener, {"x": (zero, None)}, {}, [])
    assert group.dispatching is None
    assert group.take() is None
