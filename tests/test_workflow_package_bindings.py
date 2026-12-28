"""应用包的资源边界、跨项目重绑和业务 JSON 保真。"""
from types import SimpleNamespace

import pytest

from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows import app_package_resources as resources


def test_device_selection_tracks_configuration_not_live_users(monkeypatch):
    """同名重建设备不能复用原端点的选择，启动其他共享实例不影响选择。"""
    from contextlib import nullcontext

    from backend.service.application.workflows.project_runtime.catalog import (
        ProjectDeviceCatalog,
    )

    device = {
        "device_id": "plc", "name": "PLC", "revision": 1, "driver": "modbus-tcp",
        "channels": [], "connection": {"port": 502}, "runtime_ids": [],
    }
    monkeypatch.setattr(ProjectDeviceCatalog, "list_devices", lambda *_: [device])
    svc = SimpleNamespace(project="project", versions=SimpleNamespace(
        dataset_storage=None, _open_unit_of_work=nullcontext))

    def selection():
        return resources.candidates(svc, {"project_device"})["project_device"]["plc"]["selection"]

    before = selection()
    device["runtime_ids"].append("reader")
    assert selection() == before
    device["connection"]["port"] = 503
    assert selection() != before


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("array", [False, True])
def test_every_declared_version_checks_its_parent(monkeypatch, reverse, array):
    """同层多个版本和数组都必须逐项核对，不能按遍历顺序覆盖。"""
    parent = {"type": "string", "x-amvar-resource": "dataset_id"}
    version = {"type": "string", "x-amvar-resource": "dataset_version_id"}
    values = ["b", "a"] if reverse else ["a", "b"]
    props = {"dataset": parent}
    params = {"dataset": "source"}
    if array:
        props["versions"] = {"type": "array", "items": version}
        params["versions"] = values
    else:
        for key in values:
            props[key] = version
            params[key] = key
    name = "custom.test.compare"
    monkeypatch.setattr(
        resources, "_schemas", lambda _: {name: {"properties": {"pairs": {"items": {"properties": props}}}}}
    )

    def choices(svc, _):
        def row(key, owner=None):
            return {
                "name": key,
                "value": key,
                "contract": "detection",
                "identity": key,
                "parents": {"dataset_id": owner} if owner else {},
            }

        return {
            "dataset_id": {"source": row("source"), "dst": row("dst")},
            "dataset_version_id": {
                "a": row("a", "source"),
                "b": row("b", "source"),
                "ok": row("ok", "dst"),
                "bad": row("bad", "other"),
            },
        }

    monkeypatch.setattr(resources, "candidates", choices)
    svc = SimpleNamespace(project="p")
    data = {
        "application": {
            "nodes": [{"node_type_id": name, "node_id": "compare", "parameters": {"pairs": [params]}}]
        },
        "versions": [],
        "runtimes": [],
        "triggers": [],
    }
    deps = resources.portable_resources(svc, data)
    ids = {r["name"]: r["key"] for r in deps["refs-draft"]}
    mapping = {ids["source"]: "dst", ids["a"]: "bad", ids["b"]: "ok"}
    _, issues = resources.resolve_resources(svc, data, deps, mapping)
    assert issues and issues[0]["key"] == ids["a"] and "pairs[0]" in issues[0]["message"]
    mapping[ids["a"]] = "ok"
    assert not resources.resolve_resources(svc, data, deps, mapping)[1]


@pytest.mark.parametrize(
    ("action", "field"),
    [
        ("model-conversion.submit", "source_model_version_id"),
        ("model-training.submit", "warm_start_model_version_id"),
        ("model-deployment.create", "model_version_id"),
        ("model-evaluation.submit", "model_version_id"),
    ],
)
def test_operation_excludes_wrong_family_and_warm_start_scale(action, field):
    """即使标签、输入输出完全相同，也要核对操作要求的模型系列与续训规模。"""
    from contextlib import nullcontext
    from dataclasses import replace

    model, version = model_pair("classification")
    unit = SimpleNamespace(
        models=SimpleNamespace(list_models=lambda: [model], list_model_versions=lambda _: [version]),
        model_files=SimpleNamespace(list_model_files=lambda **_: []),
    )
    svc = SimpleNamespace(
        project="p",
        versions=SimpleNamespace(dataset_storage=None, _open_unit_of_work=lambda: nullcontext(unit)),
    )
    params = {field: "v", "task_type": "classification", "model_type": "yolo11", "model_scale": "s"}
    data = {
        "application": {
            "nodes": [
                {"node_id": "model", "node_type_id": "custom.amvar.system." + action, "parameters": params}
            ]
        },
        "versions": [],
        "runtimes": [],
        "triggers": [],
    }
    deps = resources.portable_resources(svc, data)
    model = replace(model, model_type="yolov8")
    rows, issues = resources.resolve_resources(svc, data, deps, {})
    assert issues and not rows[0]["options"] and field in issues[0]["message"]
    if action == "model-training.submit":
        model = replace(model, model_type="yolo11", model_scale="l")
        rows, issues = resources.resolve_resources(svc, data, deps, {})
        assert issues and not rows[0]["options"]


def test_pretrained_weights_only_for_initialization(tmp_path):
    """没有推理类别表的预训练版本仍可用于初始化，提交时重新检查权重。"""
    from contextlib import nullcontext
    from dataclasses import replace

    model, version = model_pair("classification")
    model = replace(model, scope_kind="platform-base", project_id=None)
    version = replace(version, metadata={}, source_kind="pretrained-reference")
    weight = SimpleNamespace(file_type="yolo11-checkpoint", storage_uri="source.pt", metadata={})
    path = tmp_path / weight.storage_uri
    path.write_bytes(b"weight")
    unit = SimpleNamespace(
        models=SimpleNamespace(
            list_models=lambda: [model],
            list_model_versions=lambda _: [version],
            get_model=lambda _: model,
            get_model_version=lambda _: version,
        ),
        model_files=SimpleNamespace(list_model_files=lambda **_: [weight]),
    )
    svc = SimpleNamespace(
        project="p",
        versions=SimpleNamespace(
            dataset_storage=SimpleNamespace(resolve=tmp_path.joinpath),
            _open_unit_of_work=lambda: nullcontext(unit),
        ),
    )

    def check(action, field):
        params = {field: "v", "task_type": "classification", "model_type": "yolo11", "model_scale": "s"}
        node = {"node_type_id": "custom.amvar.system." + action, "node_id": "use", "parameters": params}
        data = {"application": {"nodes": [node]}, "versions": [], "runtimes": [], "triggers": []}
        deps = resources.portable_resources(svc, data)
        return resources.resolve_resources(svc, data, deps, {})[1]

    assert not check("model-training.submit", "warm_start_model_version_id")
    assert check("model-conversion.submit", "source_model_version_id")
    path.unlink()
    assert "权重" in check("model-training.submit", "warm_start_model_version_id")[0]["message"]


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
    ref = {"project_id": "a", "resource_id": "cloud", "version": 1, "sha256": "a" * 64, "kind": "point-cloud"}
    params = {"jobs": ["job"], "channels": [{"source": "job", "runtime_id": "free"}]}
    data = {"application": {"template": {"nodes": [
        {"node_type_id": "custom.test", "parameters": params},
        {"node_type_id": "custom.metrology3d.read-cloud",
         "parameters": {"source": {"kind": "asset", "reference": ref}}},
    ]}}, "versions": [], "triggers": [], "runtimes": []}
    monkeypatch.setattr(resources, "candidates", lambda *_: {
        "job_id": {"job": {"identity": "a", "name": "job", "contract": "job"}},
        "point-cloud": {"cloud@1": {"identity": "a", "name": "cloud", "contract": resources.digest("a" * 64)}},
    })
    resources.portable_resources(svc, data)
    assert ref["resource_id"].startswith("ref-") and ref["sha256"] == "a" * 64
    assert params["channels"][0]["source"].startswith("ref-")
    assert params["jobs"] == [params["channels"][0]["source"]]
    assert params["channels"][0]["runtime_id"] == "free"


def test_third_party_resource_across_projects_and_versions(monkeypatch):
    """同一资源跨草稿和两个版本只选择一次。未声明的同名业务字段逐字保留。"""
    from copy import deepcopy

    schema = {"properties": {"links": {"items": {"items": {"x-amvar-resource": "job_id"}}}}}
    definition = SimpleNamespace(node_type_id="third.chart", parameter_schema=schema)
    registry = SimpleNamespace(get_catalog_snapshot=lambda: SimpleNamespace(node_definitions=[definition]))
    service = SimpleNamespace(project="one", versions=SimpleNamespace(node_catalog_registry=registry))
    business = {"customer_model_version_id": "user", "job_id": "one", "calibration_resource": {"kind": "point-cloud"}}
    params = {"links": [["one"], [], ["one", "one"]], "data": deepcopy(business)}
    doc = {"template": {"nodes": [{"node_id": "view", "node_type_id": "third.chart", "parameters": params}]}}
    versions = [{"key": f"version-{v}", "document": deepcopy(doc)} for v in (1, 2)]
    data = {"application": doc, "versions": versions, "runtimes": [], "triggers": []}
    monkeypatch.setattr(resources, "candidates", lambda s, _: {"job_id": {s.project: {
        "identity": s.project, "name": "project job", "contract": "job", "value": s.project,
    }}})
    deps = resources.portable_resources(service, data)
    service.project = "two"
    choices, issues = resources.resolve_resources(service, data, deps, {})
    assert len(choices) == 1 and "draft / view.links[0][0]" in issues[0]["message"]
    key = choices[0]["key"]
    assert params["links"][0][0] == key
    _, issues = resources.resolve_resources(service, data, deps, {key: "two"})
    assert not issues
    for item in [doc, *(v["document"] for v in versions)]:
        assert item["template"]["nodes"][0]["parameters"] == {"links": [["two"], [], ["two", "two"]], "data": business}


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


def test_declared_matrix_and_unrelated_business_json():
    """只重绑声明位置，其他节点的同名业务对象不得当作计量资源。"""
    from copy import deepcopy

    from backend.service.application.workflows.documents.measurement_resources import (
        collect_measurement_references,
    )

    schema = {"matrix": {"items": {"items": {"x-amvar-resource": "job_id"}}}}
    obj = {"project_id": "p", "resource_id": "r", "kind": "localization-template", "version": 1, "sha256": "a" * 64}
    params = {"matrix": [["one", "two"], [], ["one"]], "template_resource": deepcopy(obj)}
    node = {"node_type_id": "custom.other", "parameters": params}
    resources._walk({"nodes": [node]}, lambda kind, s, ref: {"project_id": "wrong"} if ref else "new-" + s,
                    {"custom.other": {"properties": schema}}, scope="draft")
    assert params == {"matrix": [["new-one", "new-two"], [], ["new-one"]], "template_resource": obj}
    assert not collect_measurement_references(SimpleNamespace(nodes=[SimpleNamespace(**node)]))


@pytest.mark.parametrize("spec,value", [
    ({"oneOf": [{"x-amvar-resource": "job_id"}]}, "id"),
    ({"items": {"items": {"x-amvar-resource": "job_id"}}}, ["id"]),
    ({"properties": {"job": {"x-amvar-resource": "job_id"}}}, "id"),
])
def test_invalid_resource_declaration_path(spec, value):
    """不支持的资源声明或值形状必须能定位到字段。"""
    node = {"node_id": "n", "node_type_id": "custom.other", "parameters": {"nested": value}}
    with pytest.raises(InvalidRequestError, match=r"draft / n\.nested"):
        resources._walk({"nodes": [node]}, None, {"custom.other": {"properties": {"nested": spec}}}, scope="draft")


def model_pair(task, size=224, labels=("a", "b", "c"), keypoints=None):
    """使用真实运行时输入定义构造模型及版本。"""
    from backend.service.domain.models.model_input_spec import (
        SpatialSize,
        build_yolo_model_input_spec,
    )
    from backend.service.domain.models.model_records import Model, ModelVersion

    spec = build_yolo_model_input_spec(spatial_size=SpatialSize(width=size, height=size), task_type=task)
    metadata = {"model_input_spec": spec.to_payload(), "input_size": spec.spatial_size.to_payload(),
                "category_names": list(labels), "kpt_shape": keypoints}
    return Model("m", "p", "name", "yolo11", task, "s"), ModelVersion("v", "m", "training-output", metadata=metadata)


@pytest.mark.parametrize("task,changes", [
    ("classification", {"labels": ("b", "a", "c")}),
    ("obb", {"size": 128, "labels": ("a",)}),
    ("anomaly", {"size": 640}),
    ("pose", {"keypoints": [17, 3]}),
])
def test_model_contract_matches_runtime(task, changes):
    """不能只比任务名或类别数。"""
    base = model_pair(task, keypoints=[21, 3] if task == "pose" else None)
    assert resources._model_shape(*base) != resources._model_shape(*model_pair(task, **changes))


@pytest.mark.parametrize("missing", ["category_names", "model_input_spec", "kpt_shape"])
def test_model_contract_rejects_missing_fields(missing):
    """模型名称和模型级元数据不能代替版本契约。"""
    model, version = model_pair("pose", keypoints=[21, 3])
    model.metadata.update(version.metadata)
    del version.metadata[missing]
    with pytest.raises(InvalidRequestError):
        resources._model_shape(model, version)


def test_model_build_checks_source_and_dynamic_input():
    """动态输入必须覆盖该模型的实际输入，且必须来自同一版本。"""
    model, version = model_pair("classification")
    profile = {"min_shape": [1, 3, 128, 128], "max_shape": [1, 3, 256, 256]}
    build = SimpleNamespace(model_id="m", source_model_version_id="v",
                            metadata={**version.metadata, "input_tensor": {"shape": [1, 3, -1, -1]},
                                      "optimization_profiles": [{"inputs": [profile]}]})
    assert resources._model_shape(model, version, build) == resources._model_shape(model, version)
    profile["max_shape"] = [1, 3, 128, 128]
    with pytest.raises(InvalidRequestError, match="动态"):
        resources._model_shape(model, version, build)
    build.source_model_version_id = "another"
    with pytest.raises(InvalidRequestError, match="归属"):
        resources._model_shape(model, version, build)


def test_input_cannot_override_rebound_deployment():
    """迁移后，即使调用方携带旧部署 ID，也不能绕过静态准入。"""
    from backend.nodes.core_nodes.model.deployment.deployment_classification import (
        CORE_NODE_SPEC,
    )
    from backend.nodes.core_nodes.support.service.parameters import (
        overlay_parameters_from_object_input,
    )
    from backend.service.application.workflows.execution.contracts import (
        WorkflowNodeExecutionRequest,
    )

    payload = {"deployment_instance_id": "source", "top_k": 2}
    request = WorkflowNodeExecutionRequest(
        node_id="model", node_definition=CORE_NODE_SPEC.node_definition,
        parameters={"deployment_instance_id": "target"}, input_values={"request": {"value": payload}},
    )
    with pytest.raises(InvalidRequestError, match="部署"):
        overlay_parameters_from_object_input(request)
    payload["deployment_instance_id"] = "target"
    assert overlay_parameters_from_object_input(request).parameters["top_k"] == 2


def test_deployment_rebind_invalidates_preview_even_with_same_labels():
    """切版后相同部署 ID 和相同类别也不能沿用预检时的选择。"""
    from contextlib import nullcontext
    from dataclasses import replace

    model, version = model_pair("classification")
    deploy = SimpleNamespace(model_id="m", deployment_instance_id="d", model_build_id=None,
                             model_version_id="v", display_name="target", status="running")
    unit = SimpleNamespace(
        deployments=SimpleNamespace(list_deployment_instances=lambda _: [deploy]),
        models=SimpleNamespace(get_model=lambda _: model, get_model_version=lambda v: replace(version, model_version_id=v)),
        model_files=SimpleNamespace(list_model_files=lambda **kw: []),
    )
    svc = SimpleNamespace(project="p", versions=SimpleNamespace(dataset_storage=None, _open_unit_of_work=lambda: nullcontext(unit)))
    params = {"deployment_instance_id": "d"}
    data = {"application": {"nodes": [{"node_type_id": "custom.amvar.system.model-inference.submit",
                                      "parameters": params}]}, "versions": [], "runtimes": [], "triggers": []}
    deps = resources.portable_resources(svc, data)
    key = params["deployment_instance_id"]
    old = deps["refs-draft"][0]["identity"]
    deploy.model_version_id = "v2"
    rows, issues = resources.resolve_resources(svc, data, deps, {key: old})
    assert issues and rows[0]["selected"] == "" and params["deployment_instance_id"] == key
    _, issues = resources.resolve_resources(svc, data, deps, {key: rows[0]["options"][0]["value"]})
    assert not issues and params["deployment_instance_id"] == "d"
