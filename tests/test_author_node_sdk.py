"""受管节点包 v1 的离线构建、登记和真实 handler 调用验证。"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend, json_bytes
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_archive import content_digest, file_digest, parse_archive
from backend.nodes.node_pack_snapshot import Package, Selection, Snapshot
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    ServiceConfigurationError,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.runtime_registry_loader import (
    WorkflowNodeRuntimeRegistryLoader,
)


def _prepare(root, *, change=None):
    """按消费方在前的顺序放入独立候选目录，不从开发源码树解析入口。"""
    snapshot = Snapshot()
    overrides = {}
    for source in reversed(build(root)):
        with ZipFile(source) as archive:
            manifest = json.loads(archive.read("backend/manifest.json"))
            files = {
                record["file"]: archive.read("backend/" + record["file"])
                for record in manifest["files"]
            }
        if change:
            change(manifest, files)
        key = manifest["id"]
        original = build_backend(
            root / key / "original.zip",
            publisher="example-tools",
            release="1",
            manifest=manifest,
            files=files,
        )
        parsed = parse_archive(original, file_digest(original))
        selection = Selection(
            version="1.0.0",
            enabled=True,
            versions={"1.0.0": parsed.artifacts["backend"]},
        )
        snapshot.packages[key] = Package(backend=selection)
        overrides[key] = parsed.directories["backend"]
    loader = LocalNodePackLoader(root)
    loader.load_snapshot(snapshot, overrides)
    loader.isolated_registration = True
    return loader


def _runtime(loader):
    """仅请求消费者节点，使用真实的工作流注册器。"""
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
        node_pack_loader=loader,
        required_node_type_ids={"custom.example.inspect"},
    )
    runtime.refresh()
    return runtime


def _invoke(runtime, **kwargs):
    """调用适配后的处理器并返回真实输出。"""
    registry = runtime.get_runtime_registry()
    definition = registry.get_node_definition("custom.example.inspect")
    handler = registry.resolve_handler(node_definition=definition)
    return handler(WorkflowNodeExecutionRequest("n", definition, **kwargs))


def test_transitive_pack_and_cancel(tmp_path):
    """传递依赖预解析、串行缺省、取消传播以及不可变制品校验。"""
    loader = _prepare(tmp_path)
    assert not loader.load_errors
    runtime = _runtime(loader)
    assert _invoke(runtime) == {"result": {"mm": 42}}
    assert (
        runtime.get_runtime_registry()
        .get_node_definition("custom.example.inspect")
        .concurrency_policy
        == "serialized"
    )
    for key, digest in loader.runtime_digests.items():
        assert content_digest(loader.runtime_package_directory(key)) == digest
    event = Event()
    event.set()
    with pytest.raises(OperationCancelledError):
        _invoke(runtime, node_cancellation_event=event)


@pytest.mark.parametrize(
    "response",
    [
        "{}",
        "{'bad': 42}",
        "{'result': None}",
        "{'result': [{'mm': 2}]}",
        "{'result': {'mm': 'wrong'}}",
        "{'result': {'mm': float('nan')}}",
    ],
)
def test_output_validation(tmp_path, response):
    """不合规输出在边界直接拒绝。"""

    def change(manifest, files):
        if manifest["id"] == "example.inspect":
            files["runtime.py"] += (
                f"\ndef execute(request): return {response}\n".encode()
            )

    runtime = _runtime(_prepare(tmp_path, change=change))
    with pytest.raises(ServiceConfigurationError) as error:
        _invoke(runtime)
    assert error.value.details["stage"] == "outputs"


@pytest.mark.parametrize(
    "statement",
    [
        "from backend import version",
        "from custom_nodes.example_gauge import runtime",
        "from ..example_gauge import runtime",
        "import importlib",
        "import undeclared_module",
    ],
)
def test_forbidden_imports(tmp_path, statement):
    """任何文件的越权导入都应在解包时拒绝。"""

    def change(manifest, files):
        files["hidden.py"] = statement.encode()

    with pytest.raises(InvalidRequestError):
        _prepare(tmp_path, change=change)


@pytest.mark.parametrize(
    "failure", ["version", "missing", "payload", "cycle", "module", "sdk"]
)
def test_static_incompatibilities(tmp_path, failure):
    """依赖版本、授权、循环和命名冲突均不能产生可运行的消费节点。"""

    def change(manifest, files):
        if manifest["id"] == "example.inspect":
            edge = manifest["dependencies"][0]
            if failure == "version":
                edge["algorithms"]["example.double"] = ">=2"
            if failure == "missing":
                edge["algorithms"]["example.missing"] = ">=1"
            if failure == "payload":
                edge["payloads"] = []
            if failure == "module":
                manifest["module"] = "example_gauge"
                manifest["entrypoints"]["backend"] = (
                    "custom_nodes.example_gauge.runtime:register"
                )
            if failure == "sdk":
                manifest["sdk"] = ">=2"
        elif failure == "cycle":
            manifest["dependencies"] = [
                {
                    "nodePackId": "example.inspect",
                    "versionRange": ">=1",
                    "payloads": ["example.length.v1"],
                }
            ]

    assert "example.inspect" in _prepare(tmp_path, change=change).load_errors


def test_restricted_context_and_lifetime(tmp_path):
    """调用者不能得到宿主对象、可变输入、越权算法或过期能力。"""

    def change(manifest, files):
        if manifest["id"] != "example.inspect":
            return
        files["runtime.py"] += b"""
old = []
events = []

def execute(request):
    assert not hasattr(request, 'runtime_context')
    assert not hasattr(request, 'execution_metadata')
    if old:
        assert old[0].cancelled()
        assert events == [2, 1]
    old.append(request.control)
    request.control.on_cleanup(lambda: events.append(1))
    request.control.on_cleanup(lambda: events.append(2))
    try:
        request.parameters['secret'] = 1
    except TypeError:
        return {'result': {'mm': 1}}
    raise ValueError('secret')
"""

    runtime = _runtime(_prepare(tmp_path, change=change))
    assert _invoke(runtime) == _invoke(runtime) == {"result": {"mm": 1}}
    with pytest.raises(ServiceConfigurationError) as error:
        _invoke(runtime, parameters={"secret": "private"})
    assert "private" not in str(error.value.details)


def test_registration_is_atomic(tmp_path):
    """登记失败保留既有可运行版本。"""
    runtime = _runtime(_prepare(tmp_path / "ok"))

    def change(manifest, files):
        if manifest["id"] == "example.inspect":
            files["runtime.py"] += (
                b"    context.register_python_callable('custom.example.inspect', execute)\n"
            )

    other = _prepare(tmp_path / "bad", change=change)
    runtime.node_pack_loader = other
    runtime.node_catalog_registry = NodeCatalogRegistry(node_pack_loader=other)
    with pytest.raises(ServiceConfigurationError):
        runtime.refresh()
    assert _invoke(runtime) == {"result": {"mm": 42}}


def test_shared_resource_lease(tmp_path):
    """工作流节点共享设备排他锁，资源未授权或已占用时不进入处理器。"""
    from backend.service.application.workflows.node_resources import resource_usage

    def change(manifest, files):
        if manifest["id"] == "example.inspect":
            catalog = json.loads(files["catalog.json"])
            node = catalog["node_definitions"][0]
            node["metadata"] = {"resources": ["device:sample"]}
            node["category"] = "opencv.image.color"
            files["catalog.json"] = json_bytes(catalog)
            files["runtime.py"] += b"""
def execute(request):
    assert request.resources == ('device:sample',)
    return {'result': {'mm': 42}}
"""

    runtime = _runtime(_prepare(tmp_path, change=change))
    node = runtime.get_runtime_registry().get_node_definition("custom.example.inspect")
    assert node.concurrency_policy == "serialized"
    with pytest.raises(ServiceConfigurationError):
        _invoke(runtime)
    context = SimpleNamespace(node_pack_root=tmp_path)
    with resource_usage(tmp_path, ("device:sample",)):
        with pytest.raises(ServiceConfigurationError) as error:
            _invoke(runtime, runtime_context=context)
        assert error.value.details["stage"] == "resources"
    assert _invoke(runtime, runtime_context=context) == {"result": {"mm": 42}}


@pytest.mark.parametrize("mode", ["wrong-input", "unauthorized", "hidden-output"])
def test_algorithm_contract_and_direct_grants(tmp_path, mode):
    """接口两端都要校验，未授予的算法不能因已加载提供包而可用。"""

    def change(manifest, files):
        if manifest["id"] == "example.inspect":
            if mode == "wrong-input":
                files["runtime.py"] = files["runtime.py"].replace(b", 21)", b", '21')")
            if mode == "unauthorized":
                del manifest["dependencies"][0]["algorithms"]
        elif mode == "hidden-output":
            files["runtime.py"] += (
                b"\ndef measure(value, control): return {'private': 42}\n"
            )

    runtime = _runtime(_prepare(tmp_path, change=change))
    with pytest.raises(ServiceConfigurationError) as error:
        _invoke(runtime)
    assert error.value.details["stage"] == "execute"


def test_independent_install(tmp_path):
    """隔离解释器从独立工程离线安装，移除宿主及第三方包路径后生成两个发布物。"""
    source = Path(__file__).resolve().parents[1] / "sdks/node/python"
    shutil.copytree(
        source, tmp_path / "sdk", ignore=shutil.ignore_patterns("__pycache__")
    )
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "install",
            "--no-index",
            "--disable-pip-version-check",
            "--no-deps",
            "--no-build-isolation",
            "--target",
            "author",
            "./sdk",
        ],
        check=True,
        cwd=tmp_path,
    )
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            (
                "import sys; sys.path.insert(0,'author'); import runpy; "
                "runpy.run_module('amvar_node_sdk.examples.build',run_name='__main__')"
            ),
            "out",
        ],
        cwd=tmp_path,
        check=True,
    )
    assert {p.name: p.read_bytes() for p in (tmp_path / "out").glob("*.zip")} == {
        p.name: p.read_bytes() for p in build(tmp_path / "expected")
    }


def test_lock_and_template(tmp_path):
    """通配和双栈互斥、失败逆序释放、格式表达式拒绝。"""
    from backend.contracts.nodes.node_resources import resolve_resources
    from backend.service.application.errors import ResourceConflictError
    from backend.service.application.workflows.node_resources import resource_usage
    with resource_usage(tmp_path, ["tcp:[::]:1234"]):
        with pytest.raises(ResourceConflictError), resource_usage(tmp_path, ["device:A", "tcp:127.0.0.1:1234"]):
            pytest.fail()
        with resource_usage(tmp_path, ["device:a", "udp:0.0.0.0:1234"]):
            pass
    with pytest.raises(ValueError):
        resolve_resources(["device:{id.foo}"], {"id": 3})


def test_manifest_rejects_independent_services(tmp_path):
    """不能静默接受已移除的服务声明。"""
    from backend.contracts.nodes.node_pack_manifest import NodePackManifest

    with ZipFile(next(iter(build(tmp_path)))) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
    NodePackManifest.model_validate(manifest)
    with pytest.raises(ValueError, match="services"):
        NodePackManifest.model_validate({**manifest, "services": []})
