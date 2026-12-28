"""目标项目的应用包预检及重建，任何预检都不启动实例或注册监听。"""

from uuid import uuid4

from pydantic import ValidationError

from backend.contracts.workflows.app_package import AppPackage
from backend.contracts.workflows.devices import DEVICE_PREFIX, DeviceReference
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ServiceError,
)
from backend.service.infrastructure.integrations.directory._directory_trigger_support import (
    check_trigger_directory,
    parse_directory_poll_trigger_config,
    parse_directory_watch_trigger_config,
)
from backend.service.infrastructure.integrations.modbus.plc_register_trigger_adapter import (
    validate_plc_trigger,
)

from .app_package_archive import check_config, digest, encode
from .app_package_export import AppPackageExport, node_dependencies, summary
from .app_package_resources import groups, resolve_resources
from .cloud_package import retarget_cloud_document
from .lifecycle_resource_keys import build_workflow_template_lifecycle_resource_key
from .runtime.app_runtimes import (
    WorkflowAppRuntimeCreateRequest,
    normalize_app_runtime_create_request,
)
from .trigger_sources.trigger_source_service import (
    WorkflowTriggerSourceCreateRequest,
    _find_trigger_contract_mapping_issues,
    _zeromq_bind_endpoints_conflict,
)


def trigger_request(row, project_id, runtime_id, revision_id, trigger_id):
    """禁用状态绑定目标修订，即使源实例正在运行也不启动。"""
    return WorkflowTriggerSourceCreateRequest(
        **row.model_dump(exclude={"key", "runtime"}),
        trigger_source_id=trigger_id,
        project_id=project_id,
        workflow_runtime_id=runtime_id,
        expected_runtime_revision_id=revision_id,
        enabled=False,
        metadata={},
    )


def _private_devices(raw, project, confirmed):
    """同一节点在草稿与各版中配置相同时只确认一次，保留各版持有组。"""
    devices = {}
    issues = []
    for scope, item in groups(raw):
        doc = item.get("document", item)
        for node in doc.get("template", {}).get("nodes", []):
            params = node.get("parameters", {})
            if not node["node_type_id"].startswith(DEVICE_PREFIX) or params.get("device_id"):
                continue
            location = f"{scope} / {node['node_id']}"
            try:
                original = DeviceReference.model_validate(params).private_settings()
            except ValueError as exc:
                raise InvalidRequestError(f"{location} 独立连接配置无效") from exc
            settings = original.model_dump(mode="json")
            key = digest([project, node["node_id"], settings])
            row = devices.setdefault(key, {"key": key, "locations": [], "settings": settings})
            row["locations"].append(location)
            if key in confirmed:
                target = confirmed[key]
                if target.driver != original.driver:
                    raise InvalidRequestError(f"{location} 不能更换设备驱动")
                update = target.model_dump(mode="json")
                check_config(update)
                params.update(update)
    if confirmed.keys() - devices.keys():
        raise InvalidRequestError("独立连接已变化，请重新核对")
    for key, row in devices.items():
        if key not in confirmed:
            issues.append({"key": key, "message": f"{row['locations'][0]} 请确认目标连接和点位"})
    return list(devices.values()), issues


class AppPackageService(AppPackageExport):
    """导入确认时再次使用与预览相同的检查，避免客户端绕开校验。"""

    def _check_trigger(self, row, contract, endpoints, device_routes=None):
        """复用触发创建、协议参数解析和资源占用规则，不打开连接。"""
        kind = row.trigger_kind
        if kind not in self.triggers.list_available_trigger_kinds():
            raise InvalidRequestError("目标环境未启用该协议或服务")
        request = self.triggers._normalize_create_request(
            trigger_request(row, self.project, "preview", None, row.key)
        )
        if kind == "local-shared-memory" and request.submit_mode != "sync":
            raise InvalidRequestError("本地共享内存仅支持同步提交")
        if (
            kind in ("directory-poll", "directory-watch")
            and request.submit_mode != "async"
        ):
            raise InvalidRequestError("目录触发仅支持异步提交")
        for binding, mapping in request.input_binding_mapping.items():
            if not isinstance(mapping, dict):
                continue
            source = mapping.get("source")
            has_source = isinstance(source, str) and bool(source.strip())
            if has_source and mapping.get("value") is not None:
                raise InvalidRequestError(f"输入 {binding} 不能同时指定来源和固定值")
            if (
                mapping.get("required", True)
                and not has_source
                and "value" not in mapping
            ):
                raise InvalidRequestError(f"输入 {binding} 缺少来源或固定值")
        from .input_contracts import contract_for_entry

        contract = contract_for_entry(contract, request.entry_id, request.trigger_kind)
        problems = _find_trigger_contract_mapping_issues(
            contract=contract,
            trigger_kind=kind,
            input_binding_mapping=request.input_binding_mapping,
            result_mapping=request.result_mapping,
            result_mode=request.result_mode,
        )
        if problems:
            raise InvalidRequestError(
                "输入输出映射不兼容 " + str(problems[0].get("binding_id", ""))
            )
        if kind == "zeromq-topic":
            if not self.zeromq_image_ref and any(
                item.get("payload_type_id") == "image-ref.v1"
                and item.get("binding_id") in request.input_binding_mapping
                for item in contract["inputs"]
            ):
                raise InvalidRequestError("ZeroMQ 图片引用需要运行中的本地缓冲服务")
            endpoint = request.transport_config["bind_endpoint"]
            if any(
                _zeromq_bind_endpoints_conflict(endpoint, other) for other in endpoints
            ):
                raise InvalidRequestError("包内多个触发入口使用了相同的监听地址")
            with self.versions._open_unit_of_work() as unit:
                self.triggers.validate_zeromq_binding(
                    unit_of_work=unit, request=request, existing_trigger_source_id=None
                )
            endpoints.append(endpoint)
        elif kind in ("directory-poll", "directory-watch"):
            directory = request.transport_config.get("directory_path")
            if not isinstance(directory, str) or directory.startswith(("\\\\", "//")):
                raise InvalidRequestError("请选择目标机器的本地目录")
            status, _ = check_trigger_directory(directory)
            if status != "available":
                raise InvalidRequestError(
                    "目标目录不存在、路径无效或当前服务无读取权限"
                )
            parse = (
                parse_directory_poll_trigger_config
                if kind == "directory-poll"
                else parse_directory_watch_trigger_config
            )
            parse(
                trigger_source=request,
                dataset_storage_root_dir=self.versions.dataset_storage.root_dir,
            )
        elif kind == "plc-register":
            validate_plc_trigger(request, device_routes)
        elif kind != "local-shared-memory":
            raise InvalidRequestError("此协议尚未支持应用迁移")

    def prepare(
        self,
        package,
        options=None,
        *,
        app_id="import-preview",
        template_id="template-preview",
    ):
        """重定向目标资源及模板，检查节点实现、契约和监听冲突。"""
        raw = package.model_dump(mode="json")
        check_config(raw)
        if options and options.triggers is not None:
            index = {t.key: t for t in package.triggers}
            keys = set()
            for row in options.triggers:
                src = index.get(row.key)
                if (
                    not src
                    or row.key in keys
                    or (src.runtime, src.trigger_kind)
                    != (row.runtime, row.trigger_kind)
                ):
                    raise InvalidRequestError("触发入口选择或绑定无效")
                keys.add(row.key)
            raw["triggers"] = [t.model_dump() for t in options.triggers]
            check_config(raw["triggers"])
        deps = raw.pop("dependencies")
        private, confirmations = _private_devices(
            raw, self.project, options.confirmed_devices if options else {}
        )
        try:
            resources, issues = resolve_resources(
                self, raw, deps, options.mappings if options else {}
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidRequestError("依赖清单无效") from exc
        # 部分触发取消后使用新的连续编号执行契约校验，仍用原键向页面报告问题。
        selected = [t["key"] for t in raw["triggers"]]
        for i, t in enumerate(raw["triggers"], 1):
            t["key"] = f"trigger-{i}"
        try:
            target = AppPackage.model_validate_json(
                encode({**raw, "dependencies": deps})
            )
        except ValidationError as exc:
            raise InvalidRequestError("资源映射后的应用包无效") from exc
        for key, row in zip(selected, target.triggers, strict=True):
            row.key = key
        name = (
            options.display_name
            if options
            else package.application.application.display_name
        ).strip()
        if not name:
            raise InvalidRequestError("应用名称不能为空")
        service = self.versions.workflow_json_service
        if not options and any(
            a.display_name == name
            for a in service.list_applications(project_id=self.project)
        ):
            name = name[:123] + " - 副本"
        ready = not issues
        issues.extend(confirmations)
        grants = {}
        documents = {}
        snapshots = {}
        device_routes = {}
        changes = []
        # 入口契约需要节点定义。先定位不可用的包，避免把缺包误报为契约生成失败。
        catalog = self.versions.node_catalog_registry.get_catalog_snapshot()
        available_packs = {item.node_pack_id for item in catalog.node_pack_manifests}
        for key, doc in [
            ("draft", target.application),
            *((v.key, v.document) for v in target.versions),
        ]:
            try:
                unavailable = [
                    f"{row['name']} {row['version']}"
                    for row in deps[key]
                    if row["kind"] == "pack" and row["name"] not in available_packs
                ]
                if unavailable:
                    raise InvalidRequestError(
                        f"节点包不可用：{'、'.join(unavailable)}。请在节点包页面检查安装和启用状态。"
                    )
                doc = retarget_cloud_document(
                    doc,
                    project_id=self.project,
                    application_id=app_id,
                    template_id=template_id,
                )
                if key == "draft":
                    doc = doc.model_copy(
                        update={
                            "application": doc.application.model_copy(
                                update={"display_name": name}
                            )
                        }
                    )
                documents[key] = doc
                snapshot = self.versions._build_snapshot(
                    application=doc.application, template=doc.template
                )
                snapshots[key] = snapshot
                current = node_dependencies(snapshot.dependencies)
                by_id = {(row["kind"], row["name"]): row for row in current}
                original = {(row["kind"], row["name"]): row for row in deps[key]}
                if len(original) != len(deps[key]) or original.keys() != by_id.keys():
                    raise InvalidRequestError("依赖清单与目标节点或节点包不一致")
                if key != "draft":
                    version = next(v for v in target.versions if v.key == key)
                    if {
                        **version.contract,
                        "application_id": app_id,
                    } != snapshot.contract:
                        raise InvalidRequestError("发布版本输入输出契约不一致")
                if ready:
                    from .project_runtime.catalog import validate_bindings
                    device_routes[key] = validate_bindings(
                        self.versions, self.project, app_id, doc.template, required_grants=grants
                    )
                    service.validate_application(
                        project_id=self.project,
                        application=doc.application,
                        template_override=doc.template,
                    )
                for identity, source in original.items():
                    local = by_id[identity]
                    if source != local:
                        changes.append(
                            {"scope": key, "source": source, "target": local}
                        )
            except (ServiceError, ValueError) as exc:
                missing = (
                    (exc.details or {}).get("node_type_ids", [])
                    if isinstance(exc, ServiceError)
                    else []
                )
                issues.append(
                    {
                        "key": key,
                        "message": exc.message
                        + (" · " + "、".join(missing) if missing else "")
                        if isinstance(exc, ServiceError)
                        else "应用文档校验失败",
                    }
                )
        change_id = digest(changes) if changes else None
        if change_id and (not options or options.accepted_node_changes != change_id):
            issues.append(
                {
                    "key": "nodes",
                    "message": "请核对节点版本和指纹差异，确认是否使用目标环境的节点。",
                }
            )
        endpoints = []
        contracts = {v.key: v.contract for v in target.versions}
        bindings = {r.key: contracts[r.version] for r in target.runtimes}
        source_routes = {r.key: device_routes.get(r.version) for r in target.runtimes}
        for runtime in target.runtimes:
            try:
                normalize_app_runtime_create_request(
                    WorkflowAppRuntimeCreateRequest(
                        project_id=self.project,
                        workflow_app_version_id=runtime.version,
                        **runtime.model_dump(exclude={"key", "version"}),
                    )
                )
            except ServiceError as exc:
                issues.append(
                    {
                        "key": runtime.key,
                        "message": f"{runtime.display_name} · {exc.message}",
                    }
                )
        for row in target.triggers:
            try:
                self._check_trigger(row, bindings[row.runtime], endpoints, source_routes[row.runtime])
            except (
                ServiceError,
                ValueError,
                OSError,
                TypeError,
                KeyError,
                AttributeError,
            ) as exc:
                issues.append(
                    {
                        "key": row.key,
                        "message": exc.message
                        if isinstance(exc, ServiceError)
                        else "协议配置或目录无效",
                    }
                )
        for grant in grants.values():
            issues.append({"key": "devices", "message":
                f"{grant['name']} / {grant['channel']} 尚未授权目标应用"})
        result = {
            **summary(package),
            "target_application_id": app_id if app_id != "import-preview" else None,
            "private_devices": private,
            "required_grants": list(grants.values()),
            "display_name": name,
            "resources": resources,
            "node_changes": changes,
            "node_change_id": change_id,
            "issues": issues,
        }
        return result, target, documents, snapshots

    def restore(self, prepared, record, actor):
        """每个实例只关联包内对应的不可变版本，草稿独立保存。"""
        app_id = record["application_id"]
        template_id = record["template_id"]
        _, target, documents, snapshots = prepared
        doc = documents["draft"]
        service = self.versions.workflow_json_service
        lifecycle = self.versions.application_lifecycle
        key = build_workflow_template_lifecycle_resource_key(
            template_id=template_id, template_version=doc.template.template_version
        )
        with (
            lifecycle.operation(
                project_id=self.project,
                application_id=app_id,
                operation="saving",
                allow_deleted=True,
                deleted_on_success=False,
            ) as claim,
            lifecycle.operation(
                project_id=self.project,
                application_id=key,
                operation="saving",
                allow_deleted=True,
                deleted_on_success=None,
            ),
        ):
            service.save_application_bundle(
                project_id=self.project,
                application=doc.application,
                template=doc.template,
                operation_id=claim.operation_id,
                actor_id=actor,
            )
        versions = {}
        for item in target.versions:
            with lifecycle.operation(
                project_id=self.project,
                application_id=app_id,
                operation="publishing",
                deleted_on_success=None,
            ):
                version = self.versions._publish_snapshot(
                    project_id=self.project,
                    application_id=app_id,
                    snapshot=snapshots[item.key],
                    release_notes=item.release_notes,
                    display_version=item.display_version,
                    created_by=actor,
                    duplicate_behavior="allow",
                )
                versions[item.key] = version.workflow_app_version_id
        runtimes = {}
        for item in target.runtimes:
            request = WorkflowAppRuntimeCreateRequest(
                project_id=self.project,
                workflow_app_version_id=versions[item.version],
                **item.model_dump(exclude={"key", "version"}),
            )
            created = self.runtime.create_workflow_app_runtime(
                request, created_by=actor
            )
            rt = self.runtime.get_workflow_app_runtime(created.workflow_runtime_id)
            revision = self.runtime.get_workflow_runtime_revision(
                rt.workflow_runtime_id, rt.desired_revision_id
            )
            if (
                revision.workflow_app_version_id != versions[item.version]
                or rt.desired_state != "stopped"
                or rt.observed_state != "stopped"
            ):
                raise ResourceConflictError("运行实例绑定核对失败")
            runtimes[item.key] = rt
        triggers = {}
        for item in target.triggers:
            rt = runtimes[item.runtime]
            new_id = "trigger-" + uuid4().hex
            request = trigger_request(
                item,
                self.project,
                rt.workflow_runtime_id,
                rt.desired_revision_id,
                new_id,
            )
            self.triggers.create_trigger_source(request, created_by=actor)
            saved = self.triggers.get_trigger_source(new_id)
            if (
                saved.enabled
                or saved.workflow_runtime_id != rt.workflow_runtime_id
                or saved.observed_state != "stopped"
            ):
                raise ResourceConflictError("触发入口绑定核对失败")
            triggers[item.key] = new_id
        return {
            "versions": versions,
            "runtimes": {k: r.workflow_runtime_id for k, r in runtimes.items()},
            "triggers": triggers,
        }
