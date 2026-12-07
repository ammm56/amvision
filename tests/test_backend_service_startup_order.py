"""验证主数据面早于节点装配就绪，但业务资源保持完整初始化门槛。"""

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
    entered, release = Event(), Event()
    runtime = SimpleNamespace(lifecycle=RuntimeLifecycle())
    bootstrap = BackendServiceBootstrap()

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
    monkeypatch.setattr(bootstrap, "_build_catalog_and_recovery_steps", lambda: (_Step("catalog", load_catalog),))
    monkeypatch.setattr(bootstrap, "_start_primary_buffer", lambda _: calls.append("broker"))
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
        assert entered.wait(10)
        assert calls == ["database", "seeders", "broker", "catalog"]
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive() and not errors
    assert calls == ["database", "seeders", "broker", "catalog", "managed"]
    bootstrap.initialize_and_start_runtime(runtime)
    assert calls.count("broker") == calls.count("managed") == 1


@pytest.mark.parametrize("failing_stage", ["foundation", "broker", "catalog", "managed"])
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
    monkeypatch.setattr(bootstrap, "_build_catalog_and_recovery_steps", lambda: (_Step("catalog", lambda _: stage("catalog")),))
    monkeypatch.setattr(bootstrap, "_start_primary_buffer", lambda _: stage("broker"))
    monkeypatch.setattr(bootstrap, "_start_runtime", lambda _, **__: stage("managed"))
    with pytest.raises(RuntimeError) as caught:
        bootstrap.initialize_and_start_runtime(runtime)
    assert caught.value is error
    expected = ["foundation", "broker", "catalog", "managed"]
    assert calls == expected[:expected.index(failing_stage) + 1]
    with pytest.raises(RuntimeError, match="停止"):
        bootstrap.initialize_and_start_runtime(runtime)
    assert calls == expected[:expected.index(failing_stage) + 1]
