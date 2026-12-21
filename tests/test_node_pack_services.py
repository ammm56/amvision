"""服务使用真实受管进程，测试包不接硬件、不调用外部网络。"""

import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.contracts.nodes.node_pack_service import NodePackService, resolve_resources
from backend.nodes.node_pack_leases import pack_usage
from backend.service.application.errors import (
    PermissionDeniedError,
    ResourceConflictError,
)
from backend.service.application.node_pack_services import (
    controller,
    disable_services,
    resource_usage,
)
from backend.service.application.node_pack_services.controller import Controller
from backend.service.application.node_pack_services.records import Change, Create
from backend.service.application.node_pack_services.resources import Plan


class Host:
    """模拟授权撤回，统计宿主实际执行次数。"""

    allowed = True
    calls = 0

    def authorize(self, item):
        """复核用户是否有效。"""
        if not self.allowed:
            raise PermissionDeniedError()

    def invoke(self, item, capability, request_id, payload):
        """返回稳定的业务编号。"""
        self.calls += 1
        return {"task_id": "task"}


@pytest.fixture
def service(tmp_path, monkeypatch):
    """隔离已选包索引，过程控制、跨进程锁、记录和通信均走真实实现。"""
    root = tmp_path.resolve()
    directory = root / "custom_nodes" / "sim"
    directory.mkdir(parents=True)
    (directory / "__init__.py").write_text(
        """class Service:
    def __init__(self, context, config):
        self.context, self.config = context, config
    def start(self):
        if self.config.get("crash"):
            raise RuntimeError
        for _ in range(2):
            assert self.context.call("training.anomaly.submit", "event", {})["task_id"] == "task"
    def get_health(self):
        return True
    def stop(self):
        pass
""", encoding="utf-8")
    declaration = NodePackService(
        service_id="listener", entrypoint="custom_nodes.sim:Service", config_schema={"type": "object"},
        capabilities=("training.anomaly.submit",), resources=("device:{id}",), timeout_seconds=15,
    )
    digests = {"sim": "a" * 64, "dep": "b" * 64}
    monkeypatch.setattr(controller, "plan", lambda root, pack, service, config: Plan(
        declaration, resolve_resources(declaration.resources, config), digests, [str(directory)]
    ))
    monkeypatch.setattr(controller, "Pointer", SimpleNamespace(
        read=lambda root: SimpleNamespace(load=lambda root: SimpleNamespace(digests=lambda: digests))
    ))
    host = Host()
    controllers = []

    def open_controller():
        """模拟宿主重启。"""
        value = Controller(root, host)
        value.thread.start()
        controllers.append(value)
        return value

    yield open_controller, host
    for value in controllers:
        if not value.closing.is_set():
            value.close()


def create(value, project="a", **config):
    """新实例保持停止，重复创建查原回执。"""
    body = Create(operation_id=uuid4(), name="sim", project_id=project, pack_id="sim",
                  service_id="listener", config={"id": "camera", **config})
    result = value.operate(body, "u", "local")
    assert value.operate(body, "u", "local") == result
    assert not result.desired and "config" not in result.model_dump()
    return result


def change(value, status, action="start"):
    """携带配置修订和操作版本。"""
    body = Change(operation_id=uuid4(), project_id=status.project_id, action=action,
                  capabilities=["training.anomaly.submit"] if action == "start" else [],
                  config_revision=status.config_revision, expected_version=status.version)
    result = value.operate(body, "u", "local", status.instance_id)
    assert value.operate(body, "u", "local", status.instance_id) == result
    return result


def wait_status(value, state):
    """等待真实进程状态，超时输出最后状态。"""
    until = time.monotonic() + 30
    while time.monotonic() < until:
        status = value.list("a")[0]
        if status.state == state:
            return status
        time.sleep(0.05)
    pytest.fail(str(status))


def test_cross_project_and_recovery(service):
    """重复提交、争用、重启恢复和停用后不复活。"""
    reopen, host = service
    value = reopen()
    first, second = create(value), create(value, "b")
    change(value, first)
    wait_status(value, "running")
    assert host.calls == 1
    with pytest.raises(ResourceConflictError):
        change(value, second)
    assert value.list("b") == [second]
    with pytest.raises(ResourceConflictError), pack_usage(value.root, ["dep"], exclusive=True):
        pytest.fail()
    value.close()
    value = reopen()
    recovered = wait_status(value, "running")
    assert recovered.generation == 2 and host.calls == 1
    value.close()
    disable_services(value.root, "dep")
    value = reopen()
    assert not value.list("a")[0].desired
    assert not value.list("b")[0].desired


def test_stop_backoff_and_revoke(service):
    """异常退出退避，显式停止和撤权取消自动恢复。"""
    reopen, host = service
    value = reopen()
    change(value, create(value, crash=True))
    failed = wait_status(value, "backoff")
    assert failed.failures == 1
    from backend.service.application.node_pack_services import affected_services

    assert affected_services(value.root, {"dep"}, ("b",)) == {"busy": True, "visible": []}
    impact = affected_services(value.root, {"dep"}, ("a",))
    assert impact["visible"][0]["instance_id"] == failed.instance_id
    assert impact["visible"][0]["state"] == "backoff"
    stopped = change(value, failed, "stop")
    assert stopped.state == "stopped" and stopped.released_at
    stopped_impact = affected_services(value.root, {"dep"}, ())
    assert not stopped_impact["busy"]
    assert stopped_impact["visible"][0]["instance_id"] == failed.instance_id
    assert stopped_impact["visible"][0]["state"] == "stopped"
    value.close()
    value = reopen()
    assert not value.list("a")[0].desired
    configured = value.operate(Change(
        operation_id=uuid4(), project_id="a", action="configure", config={"id": "camera"},
        config_revision=stopped.config_revision, expected_version=stopped.version,
    ), "u", "local", stopped.instance_id)
    change(value, configured)
    wait_status(value, "running")
    host.allowed = False
    assert wait_status(value, "stopped").reason == "access_revoked"


def test_supervisor_failure_is_not_replayed_after_restart(service, monkeypatch):
    """单实例监督失败后临时写盘失败，恢复存储后不得再启动原实例。"""
    reopen, host = service
    value = reopen()
    change(value, create(value))
    running = wait_status(value, "running")
    calls = host.calls
    tick, write = value._tick, value._write
    failures = []

    def fail_once(item):
        """只在第一轮注入内部监督异常。"""
        if not failures:
            failures.append("tick")
            raise RuntimeError("simulated failure")
        return tick(item)

    def save_again():
        """第一次写入停止意图失败，第二次成功。"""
        if failures == ["tick"]:
            failures.append("io")
            raise OSError("simulated write failure")
        write()

    with value.lock:
        monkeypatch.setattr(value, "_write", save_again)
        monkeypatch.setattr(value, "_tick", fail_once)
    assert wait_status(value, "stopped").reason == "supervision_failed"
    deadline = time.monotonic() + 5
    while value._pending_save and time.monotonic() < deadline:
        time.sleep(0.05)
    assert failures == ["tick", "io"] and not value._pending_save
    value.close()
    restored = reopen().list("a")[0]
    assert not restored.desired and restored.generation == running.generation
    assert host.calls == calls


def test_lock_and_template(tmp_path: Path):
    """通配和双栈互斥、失败逆序释放、格式表达式拒绝。"""
    with resource_usage(tmp_path, ["tcp:[::]:1234"]):
        with pytest.raises(ResourceConflictError), resource_usage(tmp_path, ["device:A", "tcp:127.0.0.1:1234"]):
            pytest.fail()
        with resource_usage(tmp_path, ["device:a", "udp:0.0.0.0:1234"]):
            pass
    with pytest.raises(ValueError):
        resolve_resources(["device:{id.foo}"], {"id": 3})


def test_service_api_permissions(service, monkeypatch):
    """查询和管理分别鉴权，页内不暴露配置，批准能力必须有原业务权限。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
    from backend.service.api.rest.v2 import pack_services
    from backend.service.application.project_access import (
        require_explicit_project_access,
    )

    app = FastAPI()
    app.include_router(pack_services.router)
    app.state.node_pack_services = service[0]()
    monkeypatch.setattr(
        pack_services, "ensure_project_known_and_visible",
        lambda request, principal, project_id: require_explicit_project_access(
            visible_project_ids=principal.project_ids, project_id=project_id,
        ),
    )
    scopes = ["workflows:read", "workflows:write"]
    app.dependency_overrides[require_principal] = lambda: AuthenticatedPrincipal(
        "operator", "user", ("a",), tuple(scopes)
    )
    body = {"project_id": "a", "operation_id": str(uuid4()), "name": "test", "pack_id": "sim",
            "service_id": "listener", "config": {"id": "device-private"}}
    with TestClient(app) as client:
        url = "/node-pack-services"
        with pytest.raises(PermissionDeniedError):
            client.post(url, json=body)
        scopes.append("node-packs:manage")
        response = client.post(url, json=body)
        assert response.status_code == 201
        status = response.json()
        assert "device-private" not in client.get(url, params={"project_id": "a"}).text
        with pytest.raises(PermissionDeniedError):
            client.get(url, params={"project_id": "b"})
        start = {"operation_id": str(uuid4()), "project_id": "a", "action": "start",
                 "expected_version": 1, "config_revision": 1, "capabilities": ["training.anomaly.submit"]}
        with pytest.raises(PermissionDeniedError):
            client.post(f"{url}/{status['instance_id']}/operations", json=start)
        assert not app.state.node_pack_services.list("a")[0].desired


def test_dispatch_preserves_project_and_scopes(monkeypatch):
    """桥接到原部署控制函数，宽范围账号也只能操作当前项目。"""
    import asyncio

    from backend.service.api.rest.v1.routes.detection_deployments import sync
    from backend.service.api.rest.v2 import pack_services
    from backend.service.application.node_pack_services.records import Instance, Status

    scopes = ["node-packs:manage", "workflows:write", "models:read", "models:write"]
    token = SimpleNamespace(principal_id="u", principal_type="user", project_ids=[], scopes=scopes)
    auth = SimpleNamespace(bearer_auth_enabled=lambda: True, static_tokens=[token])
    app = SimpleNamespace(state=SimpleNamespace(
        backend_service_settings=SimpleNamespace(auth=auth), session_factory=object(),
        dataset_storage=object(), detection_sync_deployment_process_supervisor=object(),
    ))

    async def build():
        """模拟事件循环中构造适配器。"""
        return pack_services.HostPlatform(app)

    host = asyncio.run(build())
    monkeypatch.setattr(pack_services, "ensure_project_known_and_visible", lambda **kwargs: None)
    item = Instance(
        status=Status(instance_id="i", project_id="a", name="sim", pack_id="pack", service_id="s"),
        config={}, schema_version=1, provider="static", actor="u", capabilities=["deployment.detection.start"],
    )
    seen = []

    def submit(deployment, principal, *args):
        """记录生产变更使用的项目范围。"""
        seen.append((deployment, principal.project_ids))
        return SimpleNamespace(model_dump=lambda **kwargs: {"generation": 3})

    monkeypatch.setattr(sync, "start_detection_sync_deployment", submit)
    payload = {"deployment_instance_id": "d"}
    assert host.invoke(item, item.capabilities[0], "r", payload) == {"generation": 3}
    with pytest.raises(PermissionDeniedError):
        host.invoke(item, item.capabilities[0], "r2", {**payload, "project_id": "b"})
    scopes.remove("models:write")
    with pytest.raises(PermissionDeniedError):
        host.invoke(item, item.capabilities[0], "r3", payload)
    assert seen == [("d", ("a",))]


def test_installed_service_and_task_deduplication(tmp_path, monkeypatch):
    """走真实 ZIP、快照、进程和异常训练请求解析，仅替换入队动作。"""
    import asyncio
    import json
    from io import BytesIO
    from zipfile import ZipFile

    from amvar_node_sdk.examples.build import build
    from amvar_node_sdk.packaging import build_backend
    from backend.nodes.node_pack_installation import Change as Install
    from backend.nodes.node_pack_installation import NodePackInstallation
    from backend.service.api.rest.v1.routes.anomaly_training_tasks import (
        router as training,
    )
    from backend.service.api.rest.v2 import pack_services
    from backend.service.application.tasks.model_submission import (
        model_submission_identity,
    )

    provider, _ = build(tmp_path)
    with ZipFile(provider) as zip_file:
        manifest = json.loads(zip_file.read("backend/manifest.json"))
        source = zip_file.read("backend/runtime.py")
        catalog = zip_file.read("backend/catalog.json")
    manifest["services"] = [{
        "serviceId": "listener", "entrypoint": "custom_nodes.example_gauge.runtime:Listener",
        "configSchema": {"type": "object"}, "capabilities": ["training.anomaly.submit"],
        "resources": ["device:sim"], "timeoutSeconds": 20,
    }]
    source += b"""
class Listener:
    def __init__(self, context, config):
        self.context = context
    def start(self):
        body = {"model_type": "patchcore", "dataset_version_id": "v1", "output_model_name": "model"}
        for _ in range(2):
            assert self.context.call("training.anomaly.submit", "event", body)["task_id"] == "task"
    def get_health(self):
        return True
    def stop(self):
        pass
"""
    archive = build_backend(tmp_path / "service.zip", publisher="example-tools", release="service-1",
                            manifest=manifest, files={"catalog.json": catalog, "runtime.py": source})
    store = NodePackInstallation(tmp_path.resolve())
    store.initialize()
    install = Install(action="install", node_pack_id="example.gauge", parts=["backend"], enabled=True)
    stream = BytesIO(archive.read_bytes())
    preview = store.preview(install, "admin", stream)
    store.commit(install, "admin", stream, operation_id=uuid4(), expected_revision=preview["expected_revision"])
    token = SimpleNamespace(principal_id="u", principal_type="user", project_ids=[], scopes=["*"])
    auth = SimpleNamespace(bearer_auth_enabled=lambda: True, static_tokens=[token])
    app = SimpleNamespace(state=SimpleNamespace(
        backend_service_settings=SimpleNamespace(auth=auth), session_factory=object(), dataset_storage=object(),
    ))
    seen = []

    def submit(body, principal, *args):
        """原训练任务服务接收稳定的提交编号和限定项目。"""
        seen.append((body.project_id, principal.project_ids, model_submission_identity.get().principal_id))
        return SimpleNamespace(model_dump=lambda **kwargs: {"task_id": "task"})

    async def build_platform():
        """应用启动时构造业务桥。"""
        return pack_services.HostPlatform(app)

    monkeypatch.setattr(training, "create_anomaly_training_task", submit)
    monkeypatch.setattr(pack_services, "ensure_project_known_and_visible", lambda **kwargs: None)
    value = Controller(store.root, asyncio.run(build_platform()))
    value.thread.start()
    try:
        assert not value.list("a")
        status = value.operate(Create(operation_id=uuid4(), project_id="a", name="sim",
                                     pack_id="example.gauge", service_id="listener"), "u", "static")
        start = Change(operation_id=uuid4(), project_id="a", action="start", expected_version=1,
                       config_revision=1, capabilities=["training.anomaly.submit"])
        value.operate(start, "u", "static", status.instance_id)
        wait_status(value, "running")
        assert seen == [("a", ("a",), "u")]
        value.drain("example.gauge")
        assert wait_status(value, "stopped").released_at
    finally:
        value.close()
