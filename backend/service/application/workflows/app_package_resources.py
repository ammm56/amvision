"""应用包的节点外部引用。按结构化字段替换，避免全局替换用户文本。"""

from backend.contracts.workflows.devices import DEVICE_PREFIX
from backend.service.application.errors import InvalidRequestError

from .app_package_archive import digest
from .documents.measurement_resources import MeasurementResourceService
from .runtime.policies import serialize_execution_policy_snapshot

FIELDS = (
    "deployment_instance_id",
    "model_version_id",
    "model_build_id",
    "dataset_version_id",
    "execution_policy_id",
    "rule_id",
)
FIXED = {"planar-calibration", "localization-template", "point-cloud"}


def _walk(value, replace):
    """仅遍历契约定义的引用，固定计量资源作为整体迁移。"""
    if isinstance(value, list):
        for item in value:
            _walk(item, replace)
    if not isinstance(value, dict):
        return
    if str(value.get("node_type_id", "")).startswith(DEVICE_PREFIX):
        parameters = value.get("parameters", {})
        if parameters.get("device_id"):
            parameters["device_id"] = replace("project_device", parameters["device_id"], None)
        return
    if {
        "project_id",
        "resource_id",
        "kind",
        "version",
        "sha256",
    } <= value.keys() and value["kind"] in FIXED:
        value.update(replace(value["kind"], value["resource_id"], value))
        return
    for field, item in value.items():
        kind = next((k for k in FIELDS if field.endswith(k)), None)
        if kind and isinstance(item, str) and item:
            value[field] = replace(kind, item, None)
        else:
            _walk(item, replace)


def groups(data):
    """范围与包内引用的键保持一致。"""
    yield "draft", data["application"]
    for group in ("versions", "runtimes", "triggers"):
        for item in data[group]:
            yield item["key"], item


def _model_shape(model, version):
    """部署的任务类型和模型版本声明的输入、输出及类别必须一致。"""
    return {
        "task": model.task_type,
        **{
            k: v
            for obj in (model, version)
            if obj
            for k, v in obj.metadata.items()
            if k
            in (
                "input_shape",
                "output_shape",
                "input_schema",
                "output_schema",
                "class_names",
                "classes",
                "input_type",
                "output_type",
                "keypoint_names",
            )
        },
    }


def candidates(service, kinds):
    """只列出当前项目可绑定的资源，目标匹配不依赖源主键。"""
    project = service.project
    results = {kind: {} for kind in kinds}

    def add(kind, key, name, shape, value=None):
        results[kind][key] = {
            "name": name,
            "identity": digest([kind, key, shape]),
            "contract": digest(shape),
            "value": value or key,
        }

    if "project_device" in kinds:
        from .project_runtime.catalog import ProjectDeviceCatalog

        for device in ProjectDeviceCatalog(service.versions.dataset_storage).list_devices(project):
            # 仅匹配逻辑通道和能力。端点、序列号、站号、地址、占用状态均归现场，不随包迁移。
            shape = [
                device["driver"],
                sorted((p["key"], sorted(p["actions"]), p["unit"], p["freshness_ms"],
                        p["parameters"].get("count", 1), p["parameters"].get("area"))
                       for p in device["channels"]),
            ]
            key = device["device_id"]
            add("project_device", key, device["name"], shape)
            results["project_device"][key]["identity"] = digest([project, key, shape, device["revision"]])

    with service.versions._open_unit_of_work() as unit:
        if "deployment_instance_id" in kinds:
            for row in unit.deployments.list_deployment_instances(project):
                model = unit.models.get_model(row.model_id)
                version = unit.models.get_model_version(row.model_version_id)
                if (
                    model
                    and version
                    and model.project_id in (None, project)
                    and row.status not in ("deleted", "failed", "disabled")
                ):
                    add(
                        "deployment_instance_id",
                        row.deployment_instance_id,
                        row.display_name or model.model_name,
                        _model_shape(model, version),
                    )
        if "dataset_version_id" in kinds:
            for row in unit.datasets.list_project_dataset_version_summaries(project):
                add(
                    "dataset_version_id",
                    row.dataset_version_id,
                    f"{row.dataset_id} v{row.version_number}",
                    row.task_type,
                )
        if {"model_version_id", "model_build_id"} & kinds:
            for model in unit.models.list_models():
                if model.project_id not in (None, project):
                    continue
                if "model_version_id" in kinds:
                    for row in unit.models.list_model_versions(model.model_id):
                        add(
                            "model_version_id",
                            row.model_version_id,
                            f"{model.model_name} v{row.version_number}",
                            _model_shape(model, row),
                        )
                if "model_build_id" in kinds:
                    for row in unit.models.list_model_builds(model.model_id):
                        add(
                            "model_build_id",
                            row.model_build_id,
                            f"{model.model_name} · {row.build_format}",
                            [model.task_type, row.build_format],
                        )
    if "execution_policy_id" in kinds:
        for policy in service.runtime.list_execution_policies(project_id=project):
            shape = serialize_execution_policy_snapshot(policy)
            for field in (
                "execution_policy_id",
                "project_id",
                "display_name",
                "created_by",
                "updated_at",
                "created_at",
                "metadata",
            ):
                shape.pop(field, None)
            add(
                "execution_policy_id",
                policy.execution_policy_id,
                policy.display_name,
                shape,
            )
    if kinds & FIXED:
        policy = service.versions.point_cloud_policy
        assets = MeasurementResourceService(
            service.versions.dataset_storage,
            cloud_policy=policy.assets() if policy else None,
        )
        for asset in assets.list_versions(project_id=project):
            ref = asset.reference
            if ref.kind in kinds:
                add(
                    ref.kind,
                    f"{ref.resource_id}@{ref.version}",
                    f"{asset.name} v{ref.version}",
                    ref.sha256,
                    ref.model_dump(mode="json"),
                )
    return results


def portable_resources(service, data):
    """对每个作用域声明依赖，避免按选择裁剪时携带无关项。"""
    refs = {}
    originals = {}
    for group, value in groups(data):
        records = {}

        def substitute(kind, source, ref, records=records):
            raw = f"{source}@{ref['version']}" if ref else source
            key = "ref-" + digest([kind, raw])[:24]
            originals[key] = raw
            records[key] = {"key": key, "kind": kind}
            return {"resource_id": key, "project_id": "package"} if ref else key

        _walk(value, substitute)
        refs["refs-" + group] = list(records.values())
    flat = [row for rows in refs.values() for row in rows]
    if flat:
        available = candidates(service, {row["kind"] for row in flat})
        for row in flat:
            match = available[row["kind"]].get(originals[row["key"]])
            if row["kind"] == "rule_id":
                # 当前发布清单保留规则引用，但没有独立规则仓库可以核验可用性。
                row.update(
                    name="外部规则 " + row["key"][-8:],
                    identity=digest(originals[row["key"]]),
                    contract=digest("rule_id"),
                )
                continue
            if not match:
                raise InvalidRequestError(
                    f"缺少可迁移的资源或尚未注册匹配方式 {row['kind']}"
                )
            row.update({k: match[k] for k in ("name", "contract", "identity")})
    return refs


def resolve_resources(service, data, dependencies, mappings):
    """返回可选项和待处理问题，后端再次确认所选资源仍具备相同契约。"""
    issues, rows, matches = [], {}, {}
    required = {}
    for group, value in groups(data):
        specs = {item["key"]: item for item in dependencies["refs-" + group]}

        def collect(kind, key, ref, specs=specs):
            if (
                key not in specs
                or specs[key]["kind"] != kind
                or required.setdefault(key, specs[key]) != specs[key]
            ):
                raise InvalidRequestError("应用包资源引用不一致")
            return ref or key

        _walk(value, collect)
    if not required:
        return [], issues
    options = candidates(service, {row["kind"] for row in required.values()})
    for key, spec in required.items():
        valid = {
            k: v
            for k, v in options[spec["kind"]].items()
            if v["contract"] == spec["contract"]
        }
        exact = [k for k, v in valid.items() if v["identity"] == spec["identity"]]
        selected = mappings.get(key, exact[0] if len(exact) == 1 else "")
        rows[key] = {
            **spec,
            "selected": selected,
            "options": [{"value": k, "label": v["name"]} for k, v in valid.items()],
        }
        if selected not in valid:
            message = (
                "目标环境未提供外部规则核验，无法导入该规则"
                if spec["kind"] == "rule_id"
                else f"请匹配目标资源 {spec['name']}"
            )
            issues.append({"key": key, "message": message})
        else:
            matches[key] = valid[selected]["value"]
    if not issues:
        for _, value in groups(data):
            _walk(value, lambda kind, key, ref: matches[key])
    return list(rows.values()), issues
