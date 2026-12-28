"""应用包的节点外部引用。按结构化字段替换，避免全局替换用户文本。"""

from copy import deepcopy

from backend.contracts.workflows.app_package import DatasetExportScopeV1
from backend.contracts.workflows.devices import DEVICE_PREFIX
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.domain.models.model_records import PLATFORM_BASE_MODEL_SCOPE

from .app_package_archive import digest
from .documents.measurement_resources import (
    MEASUREMENT_FIELDS,
    MeasurementResourceService,
)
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


def _walk(value, replace, schemas, *, scope, project=None, parents=None, locations=None, exports=None, uses=None):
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
        key = replace(kind, raw, None)
        if locations is not None:
            locations.setdefault(key, path)
        return key

    def field(obj, key, kind):
        if not isinstance(obj, dict):
            return
        raw = obj.get(key)
        if isinstance(raw, str) and raw:
            obj[key] = replace(kind, raw, None)

    def declared(spec):
        """未声明资源的业务对象不解析，避免将其中的同名键当作引用。"""
        if isinstance(spec, list):
            return any(declared(s) for s in spec)
        return isinstance(spec, dict) and ("x-amvar-resource" in spec or any(declared(s) for s in spec.values()))

    def parameters(raw, spec, location, fields=None, siblings=None):
        """每层只按已安装的 properties 和 items 递归，拒绝歧义声明。"""
        if not fields and not declared(spec):
            return raw
        if not isinstance(spec, dict) or any(
            declared(v) for k, v in spec.items() if k not in ("properties", "items")
        ):
            raise InvalidRequestError(f"{location} 资源声明仅支持 properties 和 items")
        if "x-amvar-resource" in spec:
            kind = spec["x-amvar-resource"]
            key = resource(kind, raw, location)
            if parents is not None and siblings is not None and key:
                siblings.append((kind, key, location))
            return key
        if raw is None:
            return raw
        if "items" in spec:
            if not isinstance(raw, list) or not isinstance(spec["items"], dict):
                raise InvalidRequestError(f"{location} 应为资源数组")
            for i, item in enumerate(raw):
                raw[i] = parameters(item, spec["items"], f"{location}[{i}]", siblings=siblings)
            return raw
        if not isinstance(raw, dict):
            raise InvalidRequestError(f"{location} 应为资源对象")
        # 同层的多个版本可以共用父项。数组中的独立对象各自确定父项。
        linked = []
        for key, item in raw.items():
            child = spec.get("properties", {}).get(key, {})
            path = f"{location}.{key}"
            if fields and key in fields:
                child = {"x-amvar-resource": fields[key]}
            raw[key] = parameters(item, child, path, siblings=linked)
        if parents is not None and linked:
            parents.append(linked)
        return raw

    def fixed(ref, kind, path):
        """固定资源在导出时核对来源，导入时只接受包内引用。"""
        from amvar_node_sdk.cloud.contracts.metrology import ResourceReference

        try:
            parsed = ResourceReference.model_validate(ref)
        except ValueError as exc:
            raise InvalidRequestError(f"{path} 固定资源引用无效") from exc
        if parsed.kind != kind or parsed.project_id != (project or "package"):
            raise InvalidRequestError(f"{path} 固定资源类型或项目不匹配")
        ref.update(replace(kind, parsed.resource_id, ref))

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
        if action := system_action(name):
            fields = SYSTEM_FIELDS
            if params.get("dataset_export_manifest_key"):
                if not params.get("dataset_export_id"):
                    raise InvalidRequestError(f"{location}.dataset_export_manifest_key 请改用数据集导出记录或运行输入")
                params.pop("dataset_export_manifest_key")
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
                fixed(asset.get("reference"), "point-cloud", f"{location}.reference")
        if name in MEASUREMENT_FIELDS:
            key, kind = MEASUREMENT_FIELDS[name]
            if params.get(key) is not None:
                fixed(params[key], kind, f"{location}.{key}")
        parameters(params, schema, location, fields)
        if uses is not None and action == "model-recalibration.submit":
            for field_name in ("model_version_id", "dataset_version_id"):
                if params.get(field_name):
                    uses.setdefault(params[field_name], []).append((
                        f"{location}.{field_name}", field_name, {**params, "task_type": "anomaly"}
                    ))
        elif uses is not None and action:
            for field_name, kind in SYSTEM_FIELDS.items():
                if kind in ("model_version_id", "model_build_id", "deployment_instance_id") and params.get(field_name):
                    uses.setdefault(params[field_name], []).append((f"{location}.{field_name}", field_name, params))
        if exports is not None and action == "dataset-export.submit":
            if params.get("output_object_prefix"):
                raise InvalidRequestError(f"{location}.output_object_prefix 请清空固定输出目录，使用目标项目的导出路径")
            if params.get("dataset_version_id"):
                exports.append((location, node["node_id"], params))
            elif params.get("category_names") or any(params.get(k) is not None for k in ("source_category_ids", "selection")):
                raise InvalidRequestError(f"{location}.dataset_version_id 固定样本或类别须指定数据集版本")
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


def _model_shape(model, version, build=None, *, storage=None, labels_file=None):
    """与推理共用版本契约。固定输入按完整规格比较，动态构建仍需支持该输入。"""
    from backend.service.application.runtime.targets.runtime_target import (
        resolve_labels,
        resolve_model_config,
        resolve_model_input_spec,
    )

    if not version or version.model_id != model.model_id or build and (
        build.model_id != model.model_id or build.source_model_version_id != version.model_version_id
    ):
        raise InvalidRequestError("模型、版本和构建的归属不一致")
    meta = version.metadata
    spec = resolve_model_input_spec(
        model_type=model.model_type, model_version_metadata=meta,
        model_build_metadata=build.metadata if build else None,
    )
    if spec is None:
        raise InvalidRequestError("模型未提供可验证的输入规格")
    labels = resolve_labels(dataset_storage=storage, model_version_metadata=meta,
                            model_version_id=version.model_version_id, labels_file=labels_file,
                            task_type=model.task_type)
    config = resolve_model_config(meta)
    if model.task_type == "pose" and not config.get("kpt_shape"):
        raise InvalidRequestError("姿态模型缺少有效的关键点规格")
    shape = {"task": model.task_type, "input": spec.to_payload(), "labels": labels, **config}
    for source in (meta, build.metadata if build else {}):
        if source.get("input_size", spec.spatial_size.to_payload()) != spec.spatial_size.to_payload():
            raise InvalidRequestError("模型输入尺寸与输入契约不一致")
        for key in ("input_schema", "output_schema", "output_shape", "output_type", "keypoint_names"):
            if key in source:
                shape[key] = source[key]
    if build and (profiles := build.metadata.get("optimization_profiles")):
        try:
            fits = any(
                all(low <= size <= high for low, size, high in zip(
                    item["min_shape"], spec.tensor_shape, item["max_shape"], strict=True
                ))
                for profile in profiles for item in profile["inputs"]
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidRequestError("动态构建的输入范围无效") from exc
        if not fits:
            raise InvalidRequestError("动态构建不支持模型的输入尺寸")
    return shape


def candidates(service, kinds):
    """只列出当前项目可绑定的资源，目标匹配不依赖源主键。"""
    project = service.project
    results = {kind: {} for kind in kinds}

    def add(kind, key, name, shape, value=None, *, parents=None):
        results[kind][key] = {
            "name": name,
            "parents": parents or {},
            "identity": digest([project, kind, key, shape] if kind.startswith("dataset_") else [kind, key, shape]),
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
            # 绑定用户确认过的端点和点位。删除后同名重建可复用修订号，运行中的占用变化则不影响配置。
            choice = results["project_device"][key]
            config = {k: v for k, v in device.items() if k != "runtime_ids"}
            choice["selection"] = choice["identity"] = digest([project, key, config])

    with service.versions._open_unit_of_work() as unit:
        def add_model(kind, key, name, model, version, build=None):
            """目标令牌绑定当前版本和构建，切换同规格模型也必须重新选择。"""
            if not version or model.project_id not in (None, project):
                return
            files = unit.model_files.list_model_files(model_version_id=version.model_version_id)
            if model.scope_kind == PLATFORM_BASE_MODEL_SCOPE:
                # 预置权重没有项目类别表，只能作为训练初始化来源。
                if kind != "model_version_id" or not any(f.file_type.endswith("checkpoint") for f in files):
                    return
                shape = {"initialization": [model.task_type, model.model_type, model.model_scale]}
                title = f"{name} · {model.model_type} {model.model_scale} · 预训练"
            else:
                labels = next((f for f in files if f.file_type == f"{model.model_type}-label-map"), None)
                try:
                    shape = _model_shape(model, version, build, storage=service.versions.dataset_storage, labels_file=labels)
                except (InvalidRequestError, ResourceNotFoundError):
                    return
                size = shape["input"]["spatial_size"]
                title = f"{name} · {size['width']}×{size['height']} · {len(shape['labels'])} 类"
            if kind == "model_build_id":
                shape["build"] = [build.build_format, build.runtime_backend, build.runtime_precision]
            parents = {}
            if kind != "model_version_id":
                parents["model_version_id"] = version.model_version_id
            if kind == "deployment_instance_id":
                parents["model_build_id"] = build.model_build_id if build else None
            add(kind, key, title, shape, parents=parents)
            choice = results[kind][key]
            choice["model"] = model
            choice["build"] = build
            choice["selection"] = choice["identity"] = digest([
                project, kind, key, choice["contract"], model.model_type, model.model_scale,
                version.model_version_id, version.file_ids,
                build.model_build_id if build else None, build.file_ids if build else None,
            ])

        if "deployment_instance_id" in kinds:
            for row in unit.deployments.list_deployment_instances(project):
                if row.status in ("deleted", "failed", "disabled"):
                    continue
                model = unit.models.get_model(row.model_id)
                build = unit.models.get_model_build(row.model_build_id) if row.model_build_id else None
                if not model or row.model_build_id and not build:
                    continue
                add_model("deployment_instance_id", row.deployment_instance_id, row.display_name or model.model_name,
                          model, unit.models.get_model_version(row.model_version_id), build)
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
        dataset_names = {}
        if kinds & {"dataset_id", "dataset_version_id", "dataset_export_id"}:
            for item in unit.dataset_catalog.list(project, limit=None)["items"]:
                dataset_names[item["dataset_id"]] = item["display_name"]
                if "dataset_id" in kinds:
                    add("dataset_id", item["dataset_id"], item["display_name"], item["task_type"])
        if "dataset_export_id" in kinds:
            for export in unit.dataset_exports.list_dataset_exports_by_project(project):
                if export.status == "completed":
                    add("dataset_export_id", export.dataset_export_id,
                        f"{dataset_names.get(export.dataset_id, export.dataset_id)} · {export.format_id} · {export.created_at}",
                        [export.task_type, export.format_id, export.category_names],
                        parents={"dataset_id": export.dataset_id, "dataset_version_id": export.dataset_version_id})
        if "dataset_version_id" in kinds:
            for row in unit.datasets.list_project_dataset_version_summaries(project):
                add(
                    "dataset_version_id",
                    row.dataset_version_id,
                    f"{dataset_names.get(row.dataset_id, row.dataset_id)} v{row.version_number}",
                    row.task_type,
                    parents={"dataset_id": row.dataset_id},
                )
        if {"model_version_id", "model_build_id"} & kinds:
            for model in unit.models.list_models():
                if model.project_id not in (None, project):
                    continue
                if "model_version_id" in kinds:
                    for row in unit.models.list_model_versions(model.model_id):
                        add_model("model_version_id", row.model_version_id,
                                  f"{model.model_name} v{row.version_number}", model, row)
                if "model_build_id" in kinds:
                    for row in unit.models.list_model_builds(model.model_id):
                        add_model("model_build_id", row.model_build_id, f"{model.model_name} · {row.build_format}",
                                  model, unit.models.get_model_version(row.source_model_version_id), row)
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
    checksums = {}
    locations = {}
    schemas = _schemas(service)
    for group, value in groups(data):
        records = {}

        def substitute(kind, source, ref, records=records):
            raw = f"{source}@{ref['version']}" if ref else source
            key = "ref-" + digest([kind, raw])[:24]
            if ref and checksums.setdefault(key, ref["sha256"]) != ref["sha256"]:
                raise InvalidRequestError("同一固定资源版本存在不同摘要")
            originals[key] = raw
            records[key] = {"key": key, "kind": kind}
            return {"resource_id": key, "project_id": "package"} if ref else key

        exports = []
        _walk(value, substitute, schemas, scope=group, project=service.project, locations=locations, exports=exports)
        for location, node_id, params in exports:
            from .app_package_datasets import check_dataset_export

            local = deepcopy(params)
            for field in ("dataset_id", "dataset_version_id"):
                if local.get(field):
                    local[field] = originals[local[field]]
            scope = check_dataset_export(service, location, node_id, local)
            if scope.samples:
                params["selection"] = local["selection"]
            records[params["dataset_version_id"]].setdefault("export_scopes_v1", []).append(scope.model_dump())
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
            if match and row["key"] in checksums and match["contract"] != digest(checksums[row["key"]]):
                raise InvalidRequestError("固定资源摘要与当前版本不一致")
            if not match:
                raise InvalidRequestError(
                    f"{locations.get(row['key'], row['kind'])} 缺少可迁移的资源或契约无效，请核对来源与规格"
                )
            row.update({k: match[k] for k in ("name", "contract", "identity")})
    return refs


def resolve_resources(service, data, dependencies, mappings):
    """返回可选项和待处理问题，后端再次确认所选资源仍具备相同契约。"""
    issues, rows, matches = [], {}, {}
    required = {}
    chosen = {}
    related = []
    uses = {}
    checks = []
    locations = {}
    schemas = _schemas(service)
    for group, value in groups(data):
        specs = {item["key"]: item.copy() for item in dependencies["refs-" + group]}
        scopes = {}
        for key, spec in specs.items():
            for item in spec.pop("export_scopes_v1", []):
                scope = DatasetExportScopeV1.model_validate(item)
                if (key, scope.node_id) in scopes:
                    raise InvalidRequestError(f"{group} 数据集导出范围重复")
                scopes[key, scope.node_id] = scope

        seen = set()

        def collect(kind, key, ref, specs=specs, seen=seen, group=group):
            seen.add(key)
            if (
                key not in specs
                or specs[key]["kind"] != kind
                or ref and digest(ref["sha256"]) != specs[key]["contract"]
                or required.setdefault(key, specs[key]) != specs[key]
            ):
                raise InvalidRequestError(f"{group} 的 {kind} 资源引用不一致，请核对节点包并重新导出")
            return ref or key

        exports = []
        _walk(value, collect, schemas, scope=group, parents=related, locations=locations, exports=exports, uses=uses)
        for location, node_id, params in exports:
            key = params["dataset_version_id"]
            scope = scopes.pop((key, node_id), None)
            if scope is None:
                raise InvalidRequestError(f"{location}.dataset_version_id 缺少导出范围，请重新导出应用")
            checks.append((key, location, params, scope))
        if scopes:
            raise InvalidRequestError(f"{group} 数据集导出范围与节点不匹配")
        if seen != set(specs) or len(specs) != len(dependencies["refs-" + group]):
            raise InvalidRequestError(f"{group} 中存在无法识别的资源，请核对节点包并重新导出")
    if not required:
        return [], issues
    options = candidates(service, {row["kind"] for row in required.values()})
    from .app_package_models import compatible, validate_targets

    for key, spec in required.items():
        valid = {
            v.get("selection", k): v
            for k, v in options[spec["kind"]].items()
            if v["contract"] == spec["contract"]
            and compatible(v, uses.get(key, ()))
        }
        exact = [k for k, v in valid.items() if v["identity"] == spec["identity"]]
        selected = mappings.get(key, exact[0] if len(exact) == 1 and spec["kind"] != "runtime_id" else "")
        rows[key] = {
            **spec,
            "selected": selected,
            "options": [{"value": k, "label": v["name"]} for k, v in valid.items()],
        }
        if selected not in valid:
            rows[key]["selected"] = ""
            if spec["kind"] == "rule_id":
                message = "目标环境未提供外部规则核验，无法导入该规则"
            elif not valid and spec["kind"] in {"deployment_instance_id", "model_version_id", "model_build_id"}:
                message = "未找到契约一致的目标，请核对模型系列、规格、输入、预处理、类别顺序、关键点、输出及运行框架"
            elif selected:
                message = "目标已变更或不可用，请重新选择"
            else:
                message = f"请匹配目标资源 {spec['name']}"
            if key in locations:
                message = f"{locations[key]} · {message}"
            issues.append({"key": key, "message": message})
        else:
            chosen[key] = valid[selected]
            matches[key] = valid[selected]["value"]
    if not issues:
        for linked in related:
            owners = {}
            for kind, key, _ in linked:
                owners.setdefault(kind, set()).add(matches[key])
            for kind, key, location in linked:
                candidate = chosen[key]
                for parent, expected in candidate.get("parents", {}).items():
                    if parent in owners and owners[parent] != {expected}:
                        issues.append({"key": key, "message": f"{location} 的 {kind} 与所选 {parent} 不匹配"})
    if not issues and uses:
        issues.extend(validate_targets(service, uses, matches, chosen))
    changes = []
    if not issues:
        for key, location, params, scope in checks:
            from .app_package_datasets import check_dataset_export

            local = deepcopy(params)
            for field in ("dataset_id", "dataset_version_id"):
                if local.get(field):
                    local[field] = matches[local[field]]
            try:
                check_dataset_export(service, location, scope.node_id, local, scope)
            except InvalidRequestError as exc:
                issues.append({"key": key, "message": f"{exc}，请重新选择目标版本或修改源图"})
            else:
                changes.append((params, {k: local[k] for k in ("selection", "source_category_ids") if k in local}))
    if not issues:
        for group, value in groups(data):
            _walk(value, lambda kind, key, ref: matches[key], schemas, scope=group)
        for params, local in changes:
            params.update(local)
    return list(rows.values()), issues
