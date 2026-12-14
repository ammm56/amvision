"""验证主数据面与节点装配可并行，但业务资源保持完整初始化门槛。"""

from threading import Event, Thread
from types import SimpleNamespace

import pytest

from backend.bootstrap.core import RuntimeLifecycle
from backend.service.api.bootstrap import BackendServiceBootstrap


class _Step:
    """记录步骤顺序并执行测试提供的准备操作。"""

    def __init__(self, name, run):
        """绑定阶段名称与操作。"""
        self.name, self.operation = name, run

    def get_step_name(self):
        """返回稳定步骤名称。"""
        return self.name

    def run(self, runtime):
        """执行该测试阶段。"""
        self.operation(runtime)


def test_broker_ready_during_catalog_load_but_managed_resources_wait(monkeypatch):
    """慢目录不阻塞主数据面，Workflow 等资源仍等待目录完成且只启动一次。"""
    calls, errors = [], []
    entered, release, broker_ready = Event(), Event(), Event()
    runtime = SimpleNamespace(lifecycle=RuntimeLifecycle())
    bootstrap = BackendServiceBootstrap()

    def start_broker(_):
        """模拟冷启动，只有节点开始装配后才允许 Broker 就绪。"""
        assert entered.wait(10)
        calls.append("broker")
        broker_ready.set()

    def load_catalog(_):
        """保持目录装配在途，以检查主数据面和业务资源的不同门槛。"""
        calls.append("catalog")
        entered.set()
        assert release.wait(10)

    def start_managed(_, *, primary_buffer_started):
        """后续启动不能再次创建 Broker。"""
        assert primary_buffer_started
        calls.append("managed")

    monkeypatch.setattr(bootstrap, "_build_foundation_steps", lambda: (
        _Step("database", lambda _: calls.append("database")),
        _Step("seeders", lambda _: calls.append("seeders")),
    ))
    monkeypatch.setattr(bootstrap, "_build_catalog_steps", lambda: (_Step("catalog", load_catalog),))
    monkeypatch.setattr(bootstrap, "_build_recovery_steps", lambda: (_Step("recover", lambda _: calls.append("recover")),))
    monkeypatch.setattr(bootstrap, "_start_primary_buffer", start_broker)
    monkeypatch.setattr(bootstrap, "_start_runtime", start_managed)

    def start():
        """保留后台启动异常供主测试线程断言。"""
        try:
            bootstrap.initialize_and_start_runtime(runtime)
        except BaseException as error:
            errors.append(error)

    thread = Thread(target=start)
    thread.start()
    try:
        assert broker_ready.wait(10)
        assert calls == ["database", "seeders", "catalog", "broker"]
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive() and not errors
    assert calls == ["database", "seeders", "catalog", "broker", "recover", "managed"]
    bootstrap.initialize_and_start_runtime(runtime)
    assert calls.count("broker") == calls.count("managed") == 1


@pytest.mark.parametrize("failing_stage", ["foundation", "broker", "catalog", "recover", "managed"])
def test_partial_initialization_failure_blocks_restart(monkeypatch, failing_stage):
    """任一阶段失败都保留原异常并阻止复用部分初始化的容器。"""
    calls = []
    runtime = SimpleNamespace(lifecycle=RuntimeLifecycle())
    bootstrap = BackendServiceBootstrap()
    error = RuntimeError("injected startup failure")

    def stage(name):
        """记录调用，并在目标阶段注入失败。"""
        calls.append(name)
        if name == failing_stage:
            raise error

    monkeypatch.setattr(bootstrap, "_build_foundation_steps", lambda: (_Step("foundation", lambda _: stage("foundation")),))
    monkeypatch.setattr(bootstrap, "_build_catalog_steps", lambda: (_Step("catalog", lambda _: stage("catalog")),))
    monkeypatch.setattr(bootstrap, "_build_recovery_steps", lambda: (_Step("recover", lambda _: stage("recover")),))
    monkeypatch.setattr(bootstrap, "_start_primary_buffer", lambda _: stage("broker"))
    monkeypatch.setattr(bootstrap, "_start_runtime", lambda _, **__: stage("managed"))
    with pytest.raises(RuntimeError) as caught:
        bootstrap.initialize_and_start_runtime(runtime)
    assert caught.value is error
    assert calls[0] == "foundation"
    if failing_stage == "foundation":
        assert calls == ["foundation"]
    else:
        assert sorted(calls[1:3]) == ["broker", "catalog"]
        assert calls[3:] == {"recover": ["recover"], "managed": ["recover", "managed"]}.get(failing_stage, [])
    before_retry = calls.copy()
    with pytest.raises(RuntimeError, match="停止"):
        bootstrap.initialize_and_start_runtime(runtime)
    assert calls == before_retry
