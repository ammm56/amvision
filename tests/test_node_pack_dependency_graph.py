"""安装菱形依赖并在真实 Worker 中核对间接锁定和分支升级。"""

import json
from zipfile import ZipFile

from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend
from backend.contracts.nodes.node_pack_manifest import (
    NodePackDependency,
    NodePackManifest,
)
from backend.nodes.local_node_pack_loader import (
    LocalNodePackLoader,
    _available_packages,
)
from tests.test_node_pack_multi_project import _action, _identity
from tests.test_node_pack_workflow_execution import (
    CONSUMER,
    PROVIDER,
    RUNTIMES,
    _change,
    _client,
    _documents,
    _replacement,
)
from tests.test_node_pack_workflow_recovery import _publish_and_bind

LEFT = "example.left"
RIGHT = "example.right"


def _package(source, key, *, version="1.0.0", algorithm="1.0.0", factor=2, cycle=False):
    """从 SDK 示例派生左右分支和汇总包，cycle 用于模拟升级时新增回边。"""
    with ZipFile(source) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        catalog = json.loads(archive.read("backend/catalog.json"))
    module = key.replace(".", "_")
    manifest.update(
        id=key,
        version=version,
        module=module,
        displayName=key,
        entrypoints={"backend": f"custom_nodes.{module}.runtime:register"},
    )
    node = catalog["node_definitions"][0]
    node.update(
        node_pack_id=key, node_type_id=f"custom.{key}", node_pack_version=version
    )
    if key == CONSUMER:
        manifest.pop("algorithms")
        manifest["dependencies"] = [
            {
                "nodePackId": branch,
                "versionRange": ">=1,<2",
                "algorithms": {branch: ">=1,<2"},
            }
            for branch in (LEFT, RIGHT)
        ]
        node["output_ports"][0]["payload_type_id"] = "example.total.v1"
        catalog["payload_contracts"][0]["payload_type_id"] = "example.total.v1"
        code = b"""
def execute(request):
    left = request.call("example.left", "example.left", 10)
    right = request.call("example.right", "example.right", 11)
    return {"result": {"mm": left["mm"] + right["mm"]}}

def register(context):
    context.register_python_callable("custom.example.inspect", execute)
"""
    else:
        catalog.pop("payload_contracts")
        manifest["algorithms"][0].update(id=key, version=algorithm)
        manifest["dependencies"] = [
            {
                "nodePackId": PROVIDER,
                "versionRange": ">=1,<2",
                "algorithms": {"example.double": ">=1,<2"},
                "payloads": ["example.length.v1"],
            }
        ]
        if cycle:
            manifest["dependencies"].append(
                {
                    "nodePackId": CONSUMER,
                    "versionRange": ">=1,<2",
                    "payloads": ["example.total.v1"],
                }
            )
        code = f"""
def scale(value, control):
    control.checkpoint()
    return {{"mm": value * {factor}}}

def execute(request):
    return {{"result": request.call("example.gauge", "example.double", 21)}}

def register(context):
    context.register_algorithm("{key}", scale)
    context.register_python_callable("custom.{key}", execute)
""".encode()
    return build_backend(
        source.with_name(f"{module}-{version}.zip"),
        publisher="example-tools",
        release=f"{module.replace('_', '-')}-{version}",
        manifest=manifest,
        files={"catalog.json": json.dumps(catalog).encode(), "runtime.py": code},
    ).read_bytes()


def _publish(client, key):
    """图中只有指定节点，分别发布汇总和右分支。"""
    template, app = _documents()
    tid = key.split(".")[1]
    template = template.model_copy(
        update={
            "template_id": tid,
            "nodes": (
                template.nodes[0].model_copy(update={"node_type_id": f"custom.{key}"}),
            ),
            "template_outputs": (
                template.template_outputs[0].model_copy(
                    update={
                        "payload_type_id": "example.total.v1"
                        if key == CONSUMER
                        else "example.length.v1",
                    }
                ),
            ),
        }
    )
    app = app.model_copy(
        update={
            "application_id": tid + "-app",
            "template_ref": app.template_ref.model_copy(
                update={"template_id": tid, "source_uri": f"templates/{tid}/1.0.0.json"}
            ),
        }
    )
    runtime, _ = _publish_and_bind(client, (template, app), tid)
    _action(client, runtime, "start")
    return runtime


def _invoke(client, runtime, expected, keys):
    """核对实际算法输出、锁定集合和每个包的内容指纹。"""
    url = f"{RUNTIMES}/{runtime}"
    response = client.post(url + "/invoke", json={"input_bindings": {}})
    assert response.status_code == 200, response.text
    assert f'"mm":{expected}' in response.text.replace(" ", ""), response.text
    digests = client.get(url + "/preview-snapshot").json()["package_digests"]
    selected = client.app.state.node_catalog_registry.execution_snapshot()[1]
    assert digests == {key: selected[key] for key in keys}
    return digests


def test_diamond_dependency_upgrade(tmp_path):
    """共享根包只锁定一次，左支失效和版本切换均不干扰右支实例。"""
    source, _ = build(tmp_path / "archives")
    client, factory = _client(tmp_path)
    all_keys = {PROVIDER, LEFT, RIGHT, CONSUMER}
    try:
        with client:
            _change(client, PROVIDER, source.read_bytes(), enabled=True)
            for key in (LEFT, RIGHT, CONSUMER):
                _change(client, key, _package(source, key), enabled=True)
            total = _publish(client, CONSUMER)
            right = _publish(client, RIGHT)
            identity = _identity(factory, right)
            before = _invoke(client, total, 42, all_keys)
            sibling = _invoke(client, right, 42, {PROVIDER, RIGHT})
            root = _change(
                client,
                PROVIDER,
                _replacement(source),
                action="upgrade",
                enabled=True,
                preview=True,
            )
            assert set(root["affected_pack_ids"]) == all_keys
            assert {row["runtime_id"] for row in root["impact"]["runtimes"]} == {
                total,
                right,
            }
            upgrade = _package(source, LEFT, version="1.0.1", factor=3)
            branch = _change(
                client, LEFT, upgrade, action="upgrade", enabled=True, preview=True
            )
            assert set(branch["affected_pack_ids"]) == {LEFT, CONSUMER}
            assert {row["runtime_id"] for row in branch["impact"]["runtimes"]} == {
                total
            }
            _action(client, total, "stop")
            for invalid in ({"cycle": True}, {"algorithm": "2.0.0"}):
                data = _package(source, LEFT, version="1.1.0", **invalid)
                rejected = _change(
                    client, LEFT, data, action="upgrade", enabled=True, preview=True
                )
                assert (
                    rejected["blockers"]
                    and rejected["generation"] == branch["generation"]
                )
                assert _invoke(client, right, 42, {PROVIDER, RIGHT}) == sibling
            _change(client, LEFT, upgrade, action="upgrade", enabled=True)
            assert client.post(f"{RUNTIMES}/{total}/start").status_code == 409
            updated = _publish(client, CONSUMER)
            after = _invoke(client, updated, 52, all_keys)
            assert {key for key in all_keys if before[key] != after[key]} == {LEFT}
            _action(client, updated, "stop")
            _change(
                client,
                LEFT,
                action="rollback",
                versions={"backend": "1.0.0"},
                enabled=True,
            )
            _action(client, total, "start")
            assert _invoke(client, total, 42, all_keys) == before
            assert _invoke(client, right, 42, {PROVIDER, RIGHT}) == sibling
            assert _identity(factory, right) == identity
            for runtime in (total, right):
                _action(client, runtime, "stop")
    finally:
        factory.engine.dispose()


def test_layered_graph_checks_each_edge_once(tmp_path, monkeypatch):
    """连续十层共享上游，按声明边数限制版本检查次数，避免机器负载干扰。"""
    source, _ = build(tmp_path)
    with ZipFile(source) as archive:
        files = {
            name: archive.read(f"backend/{name}").decode()
            for name in ("manifest.json", "catalog.json", "runtime.py")
        }

    def write_pack(key, upstream=(), *, version="1.0.0", enabled=True):
        """按包名隔离示例的模块、节点、算法和类型，写入指定版本与上游依赖。"""
        directory = tmp_path / "custom_nodes" / key.replace(".", "_")
        directory.mkdir(parents=True, exist_ok=True)
        contents = {}
        for name, content in files.items():
            contents[name] = (
                content.replace("example.gauge", key)
                .replace("example_gauge", directory.name)
                .replace("example.double", f"{key}.double")
                .replace("example.length.v1", f"{key}.length.v1")
                .replace("1.0.0", version)
            ).encode()
        manifest = json.loads(contents.pop("manifest.json"))
        manifest.update(
            enabledByDefault=enabled,
            dependencies=[
                {
                    "nodePackId": parent,
                    "versionRange": ">=1,<2",
                    "payloads": [f"{parent}.length.v1"],
                }
                for parent in upstream
            ],
        )
        package = build_backend(
            tmp_path / f"{key}.zip",
            publisher="example-tools",
            release=f"{directory.name.replace('_', '-')}-{version}",
            manifest=manifest,
            files=contents,
        )
        with ZipFile(package) as archive:
            for name in ("manifest.json", *contents):
                (directory / name).write_bytes(archive.read(f"backend/{name}"))
        return directory, NodePackManifest.model_validate_json(
            (directory / "manifest.json").read_bytes()
        )

    previous = []
    discovered = []
    edges = 0
    for layer in range(10):
        current = [f"graph.{branch}{layer}" for branch in ("left", "right")]
        for key in current:
            edges += len(previous)
            discovered.append(write_pack(key, previous))
        previous = current
    matches = NodePackDependency.matches_version
    calls = 0

    def counted(dependency, version):
        """计数每一次真实版本匹配。"""
        nonlocal calls
        calls += 1
        return matches(dependency, version)

    # SDK 目录准入会单独校验公开类型的提供方版本，只统计拓扑解析阶段。
    enabled = {m.node_pack_id: m for _, m in reversed(discovered)}
    with monkeypatch.context() as patch:
        patch.setattr(NodePackDependency, "matches_version", counted)
        assert _available_packages(enabled) == set(enabled)
        assert calls == edges == 36

    loader = LocalNodePackLoader(tmp_path / "custom_nodes")
    selection = loader._select_catalogs(list(reversed(discovered)))
    assert not selection.issues
    assert set(selection.catalogs) == selection.available
    assert selection.available == {manifest.node_pack_id for _, manifest in discovered}

    # 在同一加载器反复改变根包。右根本身不依赖左根，其余层均受影响。
    first = discovered[0][1].node_pack_id
    for update in (
        {"upstream": (previous[0],)},
        {"version": "2.0.0"},
        {"enabled": False},
    ):
        changed = [write_pack(first, **update), *discovered[1:]]
        expected = {"graph.right0"}
        if "version" in update:
            expected.add("graph.left0")
        assert loader._select_catalogs(changed).available == expected
        discovered[0] = write_pack(first)
        assert loader._select_catalogs(discovered).available == selection.available
    assert loader._select_catalogs(discovered[1:]).available == {"graph.right0"}
    assert loader._select_catalogs(discovered).available == selection.available
