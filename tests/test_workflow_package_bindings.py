"""应用包的资源边界、跨项目重绑和业务 JSON 保真。"""
from types import SimpleNamespace

import pytest

from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows import app_package_resources as resources


def test_package_only_remaps_declared_bindings(monkeypatch):
    """确认目标后才允许调用已有实例，目标版本必须属于所选数据集。"""
    def choices(service, kinds):
        result = {}
        for kind in kinds:
            result[kind] = {
                service.project + kind: {"identity": kind, "contract": kind, "name": kind,
                                             "value": service.project + kind}
            }
        if "dataset_version_id" in result:
            result["dataset_version_id"][service.project + "dataset_version_id"]["parents"] = {
                "dataset_id": service.project + "dataset_id"
            }
            if service.project == "b":
                result["dataset_id"]["wrong"] = dict(result["dataset_id"]["bdataset_id"], value="wrong")
        return result

    monkeypatch.setattr(resources, "candidates", choices)
    svc = SimpleNamespace(project="a", versions=SimpleNamespace())
    nodes = []
    for action, fields in [("workflow.invoke", ["runtime_id"]), ("annotation.get", ["job_id"]),
                           ("dataset-version.get", ["dataset_id", "dataset_version_id"])]:
        nodes.append({"node_id": action, "node_type_id": "custom.amvar.system." + action,
                      "parameters": {k: "a" + k for k in fields}})
    payload = {"value": {"customer_model_version_id": "user", "dataset_version_id": "manual"}}
    nodes.append({"node_type_id": "core.logic.value", "parameters": payload})
    data = {"application": {"template": {"nodes": nodes}}, "versions": [], "runtimes": [], "triggers": []}
    deps = resources.portable_resources(svc, data)
    assert payload["value"] == {"customer_model_version_id": "user", "dataset_version_id": "manual"}
    keys = {row["kind"]: row["key"] for row in deps["refs-draft"]}
    assert set(keys) == {"runtime_id", "job_id", "dataset_id", "dataset_version_id"}
    rows, issues = resources.resolve_resources(svc, data, deps, {})
    assert issues and not next(r["selected"] for r in rows if r["kind"] == "runtime_id")
    svc.project = "b"
    mapping = {k: "b" + kind for kind, k in keys.items()}
    _, issues = resources.resolve_resources(svc, data, deps, {**mapping, keys["dataset_id"]: "wrong"})
    assert issues and nodes[0]["parameters"]["runtime_id"] == keys["runtime_id"]
    _, issues = resources.resolve_resources(svc, data, deps, mapping)
    assert not issues
    for node in nodes[:3]:
        assert all(v == "b" + k for k, v in node["parameters"].items())


def test_package_declared_nested_field_and_cloud(monkeypatch):
    """第三方插件可声明嵌套资源字段，点云引用保留固定摘要。"""
    registry = SimpleNamespace(get_catalog_snapshot=lambda: SimpleNamespace(node_definitions=[
        SimpleNamespace(node_type_id="custom.test", parameter_schema={"properties": {
            "jobs": {"items": {"x-amvar-resource": "job_id"}},
            "channels": {"items": {"properties": {"source": {"x-amvar-resource": "job_id"}}}}
        }})
    ]))
    svc = SimpleNamespace(project="a", versions=SimpleNamespace(node_catalog_registry=registry))
    ref = {"project_id": "a", "resource_id": "cloud", "version": 1, "sha256": "digest", "kind": "point-cloud"}
    params = {"jobs": ["job"], "channels": [{"source": "job", "runtime_id": "free"}]}
    data = {"application": {"template": {"nodes": [
        {"node_type_id": "custom.test", "parameters": params},
        {"node_type_id": "custom.metrology3d.read-cloud",
         "parameters": {"source": {"kind": "asset", "reference": ref}}},
    ]}}, "versions": [], "triggers": [], "runtimes": []}
    monkeypatch.setattr(resources, "candidates", lambda *_: {
        "job_id": {"job": {"identity": "a", "name": "job", "contract": "job"}},
        "point-cloud": {"cloud@1": {"identity": "a", "name": "cloud", "contract": "digest"}},
    })
    resources.portable_resources(svc, data)
    assert ref["resource_id"].startswith("ref-") and ref["sha256"] == "digest"
    assert params["channels"][0]["source"].startswith("ref-")
    assert params["jobs"] == [params["channels"][0]["source"]]
    assert params["channels"][0]["runtime_id"] == "free"


def test_package_rejects_non_string_reference_in_array():
    """错误资源应能定位到数组元素，不得携带源项目内部对象。"""
    node = {"node_id": "n", "node_type_id": "custom.read", "parameters": {"jobs": [{"id": "local"}]}}
    schemas = {"custom.read": {"properties": {"jobs": {"items": {"x-amvar-resource": "job_id"}}}}}
    with pytest.raises(InvalidRequestError, match=r"n\.jobs\[0\]"):
        resources._walk({"nodes": [node]}, None, schemas, scope="draft")


def test_package_rejects_unmapped_old_runtime():
    """含源实例裸主键的旧包必须要求重新导出。"""
    node = {"node_type_id": "custom.amvar.system.workflow.invoke", "parameters": {"runtime_id": "old"}}
    data = {"application": {"nodes": [node]}, "versions": [], "runtimes": [], "triggers": []}
    with pytest.raises(InvalidRequestError):
        resources.resolve_resources(SimpleNamespace(versions=SimpleNamespace()), data, {"refs-draft": []}, {})
