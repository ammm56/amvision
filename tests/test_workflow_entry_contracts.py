"""入口身份、旧包转换与分组准入的独立回归。"""

from io import BytesIO
from zipfile import ZipFile

import pytest

from backend.contracts.workflows.entries import ROUTES, graph_entries
from backend.contracts.workflows.workflow_graph import WorkflowGraphEdge, WorkflowGraphNode
from backend.maintenance.workflow_entry_migration import LEGACY, convert_package
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.application.errors import InvalidRequestError, ResourceConflictError
from backend.service.application.workflows.app_package_archive import digest, encode, unpack
from backend.service.application.workflows.app_package_export import _document
from backend.service.application.workflows.entry_contracts import published_routes
from backend.service.application.workflows.input_contracts import build_workflow_app_public_contract, contract_for_entry
from tests.test_workflow_entry_delivery import _branches


def build(graph, app):
    """经过正式发布所用的入口解析和依赖校验。"""
    return build_workflow_app_public_contract(application=app, template=graph, node_catalog_registry=NodeCatalogRegistry())


def legacy_zip(*, missing=False, rename=False, duplicate=False, corrupt=False):
    """两个实例分别绑定名称相同、原节点标识不同的两个版本，草稿另有改动。"""
    files = {}
    dependencies = {"draft": [], "refs-draft": []}
    for number in range(3):
        graph, app = _branches()
        graph_json, app_json = graph.model_dump(mode="json"), app.model_dump(mode="json")
        contract = build(graph, app)
        contract["application_id"] = "package-app"
        old = []
        for node, route, entry in zip(graph_json["nodes"], contract.pop(ROUTES), graph_entries(graph), strict=True):
            key = entry.key
            if entry.kind == "trigger":
                name = "外部输入" if duplicate or node["node_id"] == "detect" else "计数"
                node["parameters"] = {"source_name": name}
                key = "trigger:" + name
            if node["node_id"] == "detect":
                node["node_id"] = "old-" + str(number)
                graph_json["template_outputs"][0]["source_node_id"] = node["node_id"]
            old.append({"key": key, "node_id": node["node_id"], "inputs": route["inputs"], "outputs": route["outputs"]})
        contract["entry_routes_v1"] = old[1:] if missing else old
        document = _document(app_json, graph_json)
        if not number:
            files["application.json"] = document
            continue
        v, r, t = f"version-{number}", f"runtime-{number}", f"trigger-{number}"
        dependencies.update({v: [], "refs-" + v: [], "refs-" + r: [], "refs-" + t: []})
        files[f"versions/{v}.json"] = dict(key=v, display_version=v, release_notes="", document=document, contract=contract)
        files[f"runtimes/{r}.json"] = dict(
            key=r, version=v, display_name=r, request_timeout_seconds=30, heartbeat_interval_seconds=5,
            heartbeat_timeout_seconds=30,
        )
        files[f"triggers/{t}.json"] = dict(
            key=t, runtime=r, display_name="已更名" if rename else "外部输入", trigger_kind="directory-poll",
            submit_mode="async", transport_config={}, match_rule={}, result_mapping={}, input_binding_mapping={},
            default_execution_metadata={}, ack_policy="ack-after-accepted", result_mode="none",
            reply_timeout_seconds=None, debounce_window_ms=None, idempotency_key_path=None,
        )
    files["dependencies.json"] = dependencies
    manifest = {"format_id": LEGACY, "files": {k: digest(v) for k, v in files.items()}}
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr("manifest.json", encode(manifest))
        if corrupt:
            files["application.json"] = {}
        for name, item in files.items():
            archive.writestr(name, encode(item))
    return buf.getvalue()


def test_unique_correspondence_and_frozen_targets():
    """改名、复制和重排不能把现场绑定改到另一条分支。"""
    source = legacy_zip()
    with pytest.raises(InvalidRequestError):
        unpack(source)
    content, report = convert_package(source, NodeCatalogRegistry())
    new = unpack(content)
    assert [row["entry_id"] for row in report] == ["old-1", "old-2"]
    for item, version in zip(new.triggers, new.versions, strict=True):
        contract = version.contract
        route = contract[ROUTES][0]
        assert route["group_id"] == "default" and route["required"] and not route["allow_when_degraded"]
        assert item.entry_id == route["entry_id"]
        route["display_name"] = "新名称"
        assert contract_for_entry(contract, item.entry_id, "directory-poll")["outputs"][0]["binding_id"] == "detect"
        with pytest.raises(InvalidRequestError):
            contract_for_entry(contract, "新名称", "directory-poll")
        with pytest.raises(InvalidRequestError):
            contract_for_entry(contract, None, "directory-poll")
        route["protocol"] = "plc-register"
        with pytest.raises(InvalidRequestError):
            contract_for_entry(contract, item.entry_id, "directory-poll")


@pytest.mark.parametrize("issue", ["missing", "rename", "duplicate", "corrupt"])
def test_legacy_ambiguity_fails_closed(issue):
    """旧指纹、版本和名称冲突都必须阻止迁移。"""
    with pytest.raises(InvalidRequestError):
        convert_package(legacy_zip(**{issue: True}), NodeCatalogRegistry())
    with pytest.raises(ResourceConflictError):
        published_routes({"entry_routes_v1": []})


def test_group_validation_and_effect_ownership():
    """资源可复用，未明确归属的副作用不能同时出现在两个执行分支。"""
    graph, app = _branches()
    detect = graph.nodes[0].model_copy(update={"parameters": {"group_id": "line", "allow_when_degraded": True}})
    graph = graph.model_copy(update={"nodes": (detect, *graph.nodes[1:])})
    with pytest.raises(InvalidRequestError, match="执行组"):
        build(graph, app)
    graph = graph.model_copy(update={"metadata": {"execution_groups": [{"group_id": "line", "name": "检测"}]}})
    route = build(graph, app)[ROUTES][0]
    assert route["required"] and route["allow_when_degraded"] and route["group_name"] == "检测"
    write = WorkflowGraphNode(node_id="shared", node_type_id="core.logic.instance.set", parameters={"name": "counter"})
    graph = graph.model_copy(update={"nodes": (*graph.nodes, write), "edges": tuple(
        WorkflowGraphEdge(edge_id="edge-" + n, source_node_id="shared", source_port="value", target_node_id=n,
                          target_port="value") for n in ("detect", "count")
    )})
    with pytest.raises(InvalidRequestError, match="副作用"):
        build(graph, app)
