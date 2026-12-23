"""应用包的节点外部引用。按结构化字段替换，避免全局替换用户文本。"""

from backend.contracts.workflows.devices import DEVICE_PREFIX
from backend.service.application.errors import InvalidRequestError

from .app_package_archive import digest
from .documents.measurement_resources import MeasurementResourceService
from .runtime.policies import serialize_execution_policy_snapshot

# 仅遍历图契约允许的位置。普通 JSON 即使包含资源同名键也保持原值。
FIELDS = ("deployment_instance_id", "model_version_id", "model_build_id",
          "dataset_version_id", "execution_policy_id", "rule_id")
SYSTEM_FIELDS = {key: key for key in (*FIELDS, "job_id", "dataset_id", "dataset_export_id", "runtime_id")}
SYSTEM_FIELDS.update(version_id="annotation_version_id", source_model_version_id="model_version_id",
                     warm_start_model_version_id="model_version_id")
FIXED = {"planar-calibration", "localization-template", "point-cloud"}


def _schemas(service):
    """从本次安装的目录读取第三方节点参数声明，忽略应用文档自带的任意声明。"""
    registry = getattr(service.versions, "node_catalog_registry", None)
    if not registry:
        return {}
    return {n.node_type_id: n.parameter_schema for n in registry.get_catalog_snapshot().node_definitions}


def _walk(value, replace, schemas, *, scope, project=None, parents=None):
    """导出和导入共用同一遍历，按节点核对组合引用的从属关系。"""
    from backend.contracts.workflows.node_roles import system_action

    def resource(kind, raw, path):
        """不允许声明的资源以整个对象或数字形式绕过重绑。"""
        if kind not in SYSTEM_FIELDS.values() and kind != "project_device":
            raise InvalidRequestError(f"{path} 未知资源类型 {kind}")
        if raw is None or raw == "":
            return raw
        if not isinstance(raw, str):
            raise InvalidRequestError(f"{path} 应为资源标识")
        return replace(kind, raw, None)

    def field(obj, key, kind):
        if not isinstance(obj, dict):
            return
        raw = obj.get(key)
        if isinstance(raw, str) and raw:
            obj[key] = replace(kind, raw, None)

    def parameters(obj, schema, fields, location):
        """允许 SDK 在 properties 和数组 items 声明 x-amvar-resource。"""
        if not isinstance(obj, dict):
            return
        properties = schema.get("properties", {})
        linked = {}
        for key, raw in obj.items():
            spec = properties.get(key, {})
            if not isinstance(spec, dict):
                spec = {}
            kind = fields.get(key) or spec.get("x-amvar-resource")
            if kind:
                obj[key] = resource(kind, raw, f"{location}.{key}")
                if obj[key]:
                    linked[kind] = obj[key]
            elif isinstance(raw, dict):
                if ({"project_id", "resource_id", "kind", "version", "sha256"} <= raw.keys()
                        and raw["kind"] in FIXED and key in ("calibration_resource", "template_resource")):
                    raw.update(replace(raw["kind"], raw["resource_id"], raw))
                elif "properties" in spec:
                    parameters(raw, spec, {}, f"{location}.{key}")
            elif isinstance(raw, list) and "items" in spec:
                item_schema = spec["items"]
                if not isinstance(item_schema, dict):
                    continue
                for i, item in enumerate(raw):
                    path = f"{location}.{key}[{i}]"
                    if "x-amvar-resource" in item_schema:
                        raw[i] = resource(item_schema["x-amvar-resource"], item, path)
                    else:
                        parameters(item, item_schema, {}, path)
        if parents is not None and linked:
            parents.append((location, linked))

    if scope.startswith("runtime-"):
        field(value, "execution_policy_id", "execution_policy_id")
        return
    if scope.startswith("trigger-"):
        return
    doc = value.get("document", value)
    template = doc.get("template", doc)
    for item in (doc.get("application", {}), template):
        for key in FIELDS:
            field(item.get("metadata", {}), key, key)
    for binding in doc.get("application", {}).get("bindings", []):
        for item in (binding.get("config", {}), binding.get("metadata", {})):
            for key in FIELDS:
                field(item, key, key)
                field(item.get("dependency"), key, key)
    for node in template.get("nodes", []):
        name = node["node_type_id"]
        location = f"{scope} / {node.get('node_id', name)}"
        params = node.get("parameters", {})
        schema = schemas.get(name, {})
        fields = {}
        if system_action(name):
            fields = SYSTEM_FIELDS
            for key in ("task_id", "input_file_id"):
                if params.get(key):
                    raise InvalidRequestError(f"{location}.{key} 引用本机历史记录，请移除固定值或改用运行输入")
            if params.get("project_id"):
                if params["project_id"] != project:
                    raise InvalidRequestError(f"{location}.project_id 与所属项目不符，请清空后重新导出")
                params.pop("project_id")
        elif name.startswith(DEVICE_PREFIX):
            fields = {"device_id": "project_device"}
        elif name.startswith("core."):
            fields = {k: k for k in FIELDS if k in schema.get("properties", {})}
        if name in ("custom.metrology3d.read-cloud", "custom.metrology3d.save-cloud", "custom.metrology3d.export-cloud"):
            asset = params.get("target" if name.endswith("save-cloud") else "source")
            if isinstance(asset, dict) and asset.get("kind") in ("asset", "new-version"):
                ref = asset.get("reference")
                if isinstance(ref, dict) and ref.get("kind") == "point-cloud":
                    ref.update(replace("point-cloud", ref["resource_id"], ref))
        parameters(params, schema, fields, location)
    contract = value.get("contract", {})
    if not isinstance(contract, dict):
        raise InvalidRequestError(f"{scope} 的发布契约无效")
    for route in contract.get("entry_routes_v2", []):
        if not isinstance(route, dict):
            raise InvalidRequestError(f"{scope} 的入口契约无效")
        for model in route.get("models", []):
            field(model, "deployment_instance_id", "deployment_instance_id")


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

    def add(kind, key, name, shape, value=None, *, parents=None):
        results[kind][key] = {
            "name": name,
            "parents": parents or {},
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
        if "runtime_id" in kinds:
            repo = unit.workflow_runtime
            for runtime in repo.list_workflow_app_runtimes(project):
                revision_id = runtime.desired_revision_id
                if not revision_id or runtime.observed_state in ("starting", "stopping") or (
                    runtime.observed_state == "running" and revision_id != runtime.active_revision_id
                ):
                    continue
                revision = repo.get_workflow_runtime_revision(revision_id)
                version = revision and repo.get_workflow_app_version(revision.workflow_app_version_id)
                if not version or version.project_id != project or version.application_id != runtime.application_id:
                    continue
                contract = service.versions.dataset_storage.read_json(version.contract_snapshot_object_key)
                routes = contract.get("entry_routes_v2", [])
                if routes and not any(r["kind"] == "invoke" for r in routes):
                    continue
                shape = {k: contract.get(k, []) for k in ("inputs", "outputs")}
                shape["invoke"] = [(r["inputs"], r["outputs"]) for r in routes if r["kind"] == "invoke"]
                add("runtime_id", runtime.workflow_runtime_id,
                    f"{runtime.display_name} · {version.display_version}", shape)
                results["runtime_id"][runtime.workflow_runtime_id]["selection"] = digest(
                    [project, runtime.workflow_runtime_id, revision_id, version.content_fingerprint])
        if {"job_id", "annotation_version_id"} & kinds:
            from backend.service.infrastructure.persistence.annotation_repository import (
                AnnotationRepository,
            )

            annotations = AnnotationRepository(unit.session)
            for job in annotations.list_jobs(project, limit=None)["items"]:
                if "job_id" in kinds:
                    add("job_id", job["id"], job["name"], job["task_type"])
                if "annotation_version_id" in kinds:
                    for version in annotations.versions(job["id"]):
                        add("annotation_version_id", version["id"], f"{job['name']} v{version['number']}",
                            job["task_type"], parents={"job_id": job["id"]})
        if "dataset_id" in kinds:
            for item in unit.dataset_catalog.list(project, limit=None)["items"]:
                add("dataset_id", item["dataset_id"], item["display_name"], item["task_type"])
        if "dataset_export_id" in kinds:
            for export in unit.dataset_exports.list_dataset_exports_by_project(project):
                if export.status == "completed":
                    add("dataset_export_id", export.dataset_export_id,
                        f"{export.dataset_id} · {export.format_id} · {export.created_at}",
                        [export.task_type, export.format_id, export.category_names],
                        parents={"dataset_id": export.dataset_id, "dataset_version_id": export.dataset_version_id})
        if "dataset_version_id" in kinds:
            for row in unit.datasets.list_project_dataset_version_summaries(project):
                add(
                    "dataset_version_id",
                    row.dataset_version_id,
                    f"{row.dataset_id} v{row.version_number}",
                    row.task_type,
                    parents={"dataset_id": row.dataset_id},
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
                            [model.task_type, row.build_format, row.runtime_backend, row.runtime_precision],
                            parents={"model_version_id": row.source_model_version_id},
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
    schemas = _schemas(service)
    for group, value in groups(data):
        records = {}

        def substitute(kind, source, ref, records=records):
            raw = f"{source}@{ref['version']}" if ref else source
            key = "ref-" + digest([kind, raw])[:24]
            originals[key] = raw
            records[key] = {"key": key, "kind": kind}
            return {"resource_id": key, "project_id": "package"} if ref else key

        _walk(value, substitute, schemas, scope=group, project=service.project)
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
    chosen = {}
    related = []
    schemas = _schemas(service)
    for group, value in groups(data):
        specs = {item["key"]: item for item in dependencies["refs-" + group]}

        seen = set()

        def collect(kind, key, ref, specs=specs, seen=seen, group=group):
            seen.add(key)
            if (
                key not in specs
                or specs[key]["kind"] != kind
                or required.setdefault(key, specs[key]) != specs[key]
            ):
                raise InvalidRequestError(f"{group} 的 {kind} 资源引用不一致，请核对节点包并重新导出")
            return ref or key

        _walk(value, collect, schemas, scope=group, parents=related)
        if seen != set(specs) or len(specs) != len(dependencies["refs-" + group]):
            raise InvalidRequestError(f"{group} 中存在无法识别的资源，请核对节点包并重新导出")
    if not required:
        return [], issues
    options = candidates(service, {row["kind"] for row in required.values()})
    for key, spec in required.items():
        valid = {
            v.get("selection", k): v
            for k, v in options[spec["kind"]].items()
            if v["contract"] == spec["contract"]
        }
        exact = [k for k, v in valid.items() if v["identity"] == spec["identity"]]
        selected = mappings.get(key, exact[0] if len(exact) == 1 and spec["kind"] != "runtime_id" else "")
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
            chosen[key] = valid[selected]
            matches[key] = valid[selected]["value"]
    if not issues:
        for location, linked in related:
            for kind, key in linked.items():
                candidate = chosen[key]
                for parent, expected in candidate.get("parents", {}).items():
                    if parent in linked and matches[linked[parent]] != expected:
                        issues.append({"key": key, "message": f"{location} 的 {kind} 与所选 {parent} 不匹配"})
    if not issues:
        for group, value in groups(data):
            _walk(value, lambda kind, key, ref: matches[key], schemas, scope=group)
    return list(rows.values()), issues
