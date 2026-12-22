"""按同一受管目录复核工作流。只读盘点与单一来源的新版本发布分开。"""

from collections import Counter, defaultdict
from pathlib import Path

from jsonschema import ValidationError as SchemaError
from pydantic import ValidationError

from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
    validate_flow_application_bindings,
)
from backend.maintenance.workflow_presentation_migration import (
    migrate_presentation_connections,
)
from backend.maintenance.workflow_sdk_migration import (
    prepare_workflow_candidate,
    validate_static_parameters,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.nodes.node_pack_snapshot import Pointer
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ServiceError,
)
from backend.service.application.workflows.app_version_service import (
    WorkflowAppVersionService,
    _compare_contracts,
    require_current_execution_identity,
)
from backend.service.application.workflows.documents.measurement_resources import (
    MeasurementResourceService,
)
from backend.service.application.workflows.documents.storage import (
    build_template_object_key,
    to_object_key,
)
from backend.service.application.workflows.execution.inputs import (
    validate_required_input_connections,
)
from backend.service.application.workflows.node_pack_execution import execution_lock
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.workflow_runtime_repository import (
    SqlAlchemyWorkflowRuntimeRepository,
)
from backend.service.infrastructure.persistence.workflow_trigger_source_repository import (
    SqlAlchemyWorkflowTriggerSourceRepository,
)


def _error(error):
    """报告位置与类别，避免复制含密码、图片或业务数据的参数值。"""
    if isinstance(error, SchemaError):
        return {
            "reason": "parameter_schema",
            "parameter_path": list(error.path),
            "rule": error.validator,
        }
    if isinstance(error, ValidationError):
        return {
            "reason": "document_schema",
            "paths": [
                list(item["loc"]) for item in error.errors(include_input=False)[:10]
            ],
        }
    if isinstance(error, ServiceError):
        details = error.details or {}
        return {
            "reason": details["reason"]
            if str(details.get("reason", "")).isidentifier()
            else error.code,
            **{
                key: details[key]
                for key in ("node_type_ids", "missing_required_inputs", "node_pack_ids")
                if key in details
            },
        }
    return {"reason": type(error).__name__}


class WorkflowSdkReview:
    """持有一次盘点的节点定义、依赖环境缓存与文件存储。禁止在热切换后继续使用。"""

    def __init__(self, versions: WorkflowAppVersionService):
        """从正式发布服务取得同一套文档校验、执行身份与资源策略。"""
        self.versions = versions
        self.documents = versions.workflow_json_service
        self.storage = versions.dataset_storage
        self.catalog, self.digests = self.documents.execution_snapshot
        if self.digests is None:
            raise InvalidRequestError("工作流迁移必须使用受管节点包安装库")
        self.loader = versions.node_catalog_registry.node_pack_loader
        self.generation = self.loader.generation
        self.schemas = {
            n.node_type_id: n.parameter_schema for n in self.catalog.node_definitions
        }
        self.scan = {}
        self.validators = {}
        policy = versions.point_cloud_policy
        self.resources = MeasurementResourceService(
            self.storage, cloud_policy=policy.assets() if policy else None
        )

    def check_generation(self):
        """拒绝混用不同授权代次的结果。"""
        pointer = Pointer.read(self.loader.custom_nodes_root_dir)
        if (
            not pointer
            or pointer.generation != self.generation
            or self.digests != self.loader.runtime_digests
        ):
            raise ResourceConflictError("盘点期间节点包发生变化，请重新盘点")

    def _template(self, data, project, row):
        """在副本上校验参数、端口、并行约束、必填连接和计量资源。"""
        candidate = prepare_workflow_candidate(
            data, self.schemas, validators=self.validators
        )
        template = WorkflowGraphTemplate.model_validate(candidate.document)
        row.update(
            template_id=template.template_id,
            template_version=template.template_version,
            removed=list(candidate.removed),
        )
        self.documents.validate_template(template)
        validate_static_parameters(template, self.catalog.node_definitions)
        validate_required_input_connections(
            template=template, node_definitions=self.catalog.node_definitions
        )
        self.resources.validate_template(template, project_id=project)
        return template

    def _snapshot(self, application, template, project, row):
        """在自动补齐绑定前核对原始接口，禁止静默移除不再存在的绑定。"""
        if application.application_id != row["application_id"]:
            raise ValueError("应用路径与内容身份不一致")
        if application.metadata.get("project_id") not in (None, "", project):
            raise ValueError("应用所属项目不一致")
        ref = application.template_ref
        if (ref.template_id, ref.template_version) != (
            template.template_id,
            template.template_version,
        ):
            raise ValueError("模板引用不一致")
        validate_flow_application_bindings(template=template, application=application)
        application = application.model_copy(
            update={"metadata": {**application.metadata, "project_id": project}}
        )
        self.documents.validate_application(
            project_id=project, application=application, template_override=template
        )
        snapshot = self.versions._build_snapshot(
            application=application, template=template, scan=self.scan
        )
        lock = snapshot.dependencies.get("execution_lock") or {}
        row.update(
            packages=sorted(lock.get("packages", {})),
            candidate=snapshot.content_fingerprint,
            contract=snapshot.contract_fingerprint,
        )
        return snapshot

    def version_candidate(self, version, row):
        """仅以指定发布的完整原件为输入，不用同名草稿替换生产配置。"""
        project = version.project_id
        detail = self.versions.get_version_detail(
            project_id=project,
            application_id=version.application_id,
            workflow_app_version_id=version.workflow_app_version_id,
        )
        row.update(
            source=version.content_fingerprint,
            number=version.version_number,
            state=version.state,
        )
        snapshot = self._bundle(detail.application, detail.template, project, row)
        template = snapshot.template
        comparison = _compare_contracts(detail.contract, snapshot.contract)
        row["breaking_changes"] = [
            {
                k: v
                for k, v in change.items()
                if k in ("kind", "binding_id", "direction", "field")
            }
            for change in comparison["breaking_changes"]
        ]
        row["contract_changed"] = (
            version.contract_fingerprint != snapshot.contract_fingerprint
        )
        # 生产契约比较默认只核对输入限制。输出结构变化也需要下游确认。
        outputs = {
            item["binding_id"]: item for item in detail.contract.get("outputs", [])
        }
        for item in snapshot.contract.get("outputs", []):
            old = outputs.get(item["binding_id"])
            if old and old.get("payload_schema") != item.get("payload_schema"):
                row["breaking_changes"].append(
                    {
                        "kind": "changed",
                        "direction": "outputs",
                        "binding_id": item["binding_id"],
                        "field": "payload_schema",
                    }
                )
        try:
            require_current_execution_identity(
                template=template,
                dependencies=detail.dependencies,
                node_catalog_registry=self.versions.node_catalog_registry,
                scan=self.scan,
            )
        except ResourceConflictError as error:
            row["identity"] = "changed"
            row["identity_reason"] = _error(error)
        else:
            row["identity"] = "current"
        if row["breaking_changes"]:
            row["status"] = "review_contract"
        elif (
            row["identity"] != "current"
            or row["removed"]
            or row["presentation_migrated"]
            or row["contract_changed"]
        ):
            row["status"] = "republish"
        else:
            row["status"] = "current"
        return snapshot

    def _bundle(self, application, template, project, row):
        """按应用和模板原件同步恢复旧显示连线。"""
        bundle = {"application": application, "template": template}
        migrated = migrate_presentation_connections(bundle)
        row["presentation_migrated"] = migrated != bundle
        return self._snapshot(
            FlowApplication.model_validate(migrated["application"]),
            self._template(migrated["template"], project, row),
            project,
            row,
        )

    def _document(self, path: Path, project: str, row: dict):
        """按正式目录定位草稿，孤立模板也要校验。"""
        key = to_object_key(dataset_storage=self.storage, path=path)
        payload = self.storage.read_json(key)
        if row["kind"] == "template":
            template = self._template(payload, project, row)
            if (
                build_template_object_key(
                    project_id=project,
                    template_id=template.template_id,
                    template_version=template.template_version,
                )
                != key
            ):
                raise ValueError("模板路径与内容身份不一致")
            lock = execution_lock(
                self.catalog,
                self.digests,
                {n.node_type_id for n in template.nodes},
                scan=self.scan,
            )
            row["packages"] = sorted((lock or {}).get("packages", {}))
        else:
            application = FlowApplication.model_validate(payload)
            ref = application.template_ref
            raw = self.storage.read_json(
                build_template_object_key(
                    project_id=project,
                    template_id=ref.template_id,
                    template_version=ref.template_version,
                )
            )
            self._bundle(payload, raw, project, row)
        row["status"] = (
            "edit" if row["removed"] or row.get("presentation_migrated") else "valid"
        )

    def migrate_version(self, source_id: str, *, expected_candidate: str | None = None):
        """预检指定发布。提供候选指纹时占用应用发布门，只新增或复用已验证的版本。"""
        with self.versions.session_factory.create_session() as session:
            source = SqlAlchemyWorkflowRuntimeRepository(
                session
            ).get_workflow_app_version(source_id)
        if not source or source.state != "published":
            raise InvalidRequestError("仅可从已发布版本迁移")
        scope = {
            "project_id": source.project_id,
            "application_id": source.application_id,
        }
        row = {
            "kind": "version",
            **scope,
            "version_id": source_id,
            "binding_changed": False,
        }
        self.check_generation()
        if expected_candidate is None:
            self.version_candidate(source, row)
            self.check_generation()
            return row
        with self.versions.application_lifecycle.operation(
            **scope,
            operation="publishing",
            deleted_on_success=False,
        ):
            current = self.versions.get_version(
                **scope,
                workflow_app_version_id=source_id,
                require_published=True,
            )
            self.scan = {}
            snapshot = self.version_candidate(current, row)
            self.check_generation()
            if row["status"] != "republish" or row["candidate"] != expected_candidate:
                raise ResourceConflictError("候选已变化、接口待复核或无需重新发布")
            # 来源是不可变版本，无需读取或保存可变草稿。正式发布服务持有依赖和计量资源锁。
            with self.versions.session_factory.create_session() as session:
                existing = SqlAlchemyWorkflowRuntimeRepository(
                    session
                ).get_published_workflow_app_version_by_fingerprint(
                    source.project_id,
                    source.application_id,
                    snapshot.content_fingerprint,
                )
            result = existing or self.versions._publish_snapshot(
                **scope,
                snapshot=snapshot,
                release_notes=f"节点 SDK 迁移，来源 {source_id}",
                display_version=None,
                created_by="maintenance",
                duplicate_behavior="reject",
            )
            detail = self.versions.get_version_detail(
                **scope, workflow_app_version_id=result.workflow_app_version_id
            )
            require_current_execution_identity(
                template=snapshot.template,
                dependencies=detail.dependencies,
                node_catalog_registry=self.versions.node_catalog_registry,
            )
            self.check_generation()
            row.update(
                result_version_id=result.workflow_app_version_id,
                created=existing is None,
            )
            return row

    def inventory(self):
        """逐项报告，坏文档不遮蔽其他应用。运行实例按实际和期望 revision 分别记录。"""
        rows, runtimes = [], []
        selected = defaultdict(list)
        with self.versions.session_factory.create_session() as session:
            repo = SqlAlchemyWorkflowRuntimeRepository(session)
            triggers = SqlAlchemyWorkflowTriggerSourceRepository(session)
            versions = [
                version
                for state in ("published", "archived")
                for version in repo.list_workflow_app_versions_by_state(state)
            ]
            by_id = {v.workflow_app_version_id: v for v in versions}
            for runtime in repo.list_all_workflow_app_runtimes():
                info = {
                    "runtime_id": runtime.workflow_runtime_id,
                    "project_id": runtime.project_id,
                    "application_id": runtime.application_id,
                    "desired": runtime.desired_state,
                    "observed": runtime.observed_state,
                    "generation": runtime.revision_generation,
                }
                info["trigger_sources"] = [
                    {
                        "id": item.trigger_source_id,
                        "enabled": item.enabled,
                        "state": item.observed_state,
                    }
                    for item in triggers.list_trigger_sources_by_runtime(
                        runtime.workflow_runtime_id
                    )
                ]
                info["active_runs"] = len(
                    repo.list_active_workflow_runs_for_runtime(
                        runtime.workflow_runtime_id
                    )
                )
                for label, revision in (
                    ("active", runtime.active_revision_id),
                    ("desired", runtime.desired_revision_id),
                ):
                    if not revision:
                        if label == "desired" or runtime.observed_state == "running":
                            info["error"] = "missing_revision"
                        continue
                    record = repo.get_workflow_runtime_revision(revision)
                    if (
                        not record
                        or record.workflow_runtime_id != runtime.workflow_runtime_id
                    ):
                        info["error"] = "missing_revision"
                        continue
                    info[label + "_version"] = record.workflow_app_version_id
                    target = by_id.get(record.workflow_app_version_id)
                    if not target or (target.project_id, target.application_id) != (
                        runtime.project_id,
                        runtime.application_id,
                    ):
                        info["error"] = "version_reference"
                    elif label == "desired" and target.state != "published":
                        info["error"] = "unpublished_version"
                    selected[record.workflow_app_version_id].append(
                        (runtime.workflow_runtime_id, label)
                    )
                runtimes.append(info)
        base = self.storage.resolve("workflows/projects")
        for kind, pattern in (
            ("template", "*/templates/*/versions/*/template.json"),
            ("draft", "*/applications/*/application.json"),
        ):
            for path in sorted(base.glob(pattern)):
                relative = path.relative_to(base)
                project = relative.parts[0]
                row = {"kind": kind, "project_id": project, "path": relative.as_posix()}
                if kind == "draft":
                    row["application_id"] = path.parent.name
                try:
                    self._document(path, project, row)
                except (
                    ServiceError,
                    ValueError,
                    OSError,
                    SchemaError,
                    KeyError,
                    TypeError,
                    AttributeError,
                ) as error:
                    row.update(status="blocked", **_error(error))
                rows.append(row)
        for version in versions:
            key = version.workflow_app_version_id
            row = {
                "kind": "version",
                "project_id": version.project_id,
                "application_id": version.application_id,
                "version_id": key,
                "selected": selected.get(key, []),
            }
            try:
                self.version_candidate(version, row)
            except (
                ServiceError,
                ValueError,
                OSError,
                SchemaError,
                KeyError,
                TypeError,
                AttributeError,
            ) as error:
                row.update(status="blocked", **_error(error))
            rows.append(row)
        statuses = {
            row["version_id"]: row["status"] for row in rows if row["kind"] == "version"
        }
        for info in runtimes:
            info["desired_status"] = statuses.get(info.get("desired_version"))
            if info["observed"] == "running":
                info["active_status"] = statuses.get(info.get("active_version"))
        from backend.service.application.node_pack_services.records import (
            Registry,
            load,
        )

        registry = load(
            self.loader.custom_nodes_root_dir
            / ".amvision-node-packs"
            / "services"
            / "instances.json",
            Registry,
        )
        services = [
            instance.status.model_dump(
                include={
                    "project_id",
                    "pack_id",
                    "service_id",
                    "instance_id",
                    "state",
                    "desired",
                }
            )
            for instance in (registry or Registry()).instances.values()
        ]
        self.check_generation()
        return {
            "services": services,
            "generation": self.generation,
            "packages": self.digests,
            "unavailable": sorted(self.loader.load_errors),
            "runtimes": runtimes,
            "items": rows,
            "counts": dict(Counter(f"{r['kind']}.{r['status']}" for r in rows)),
        }


def review_workflows(
    settings, *, source_version_id=None, expected_candidate=None, confirm=False
):
    """按服务配置读取现有库，禁止隐式初始化空安装库或扫描开发目录。"""
    if confirm and not (source_version_id and expected_candidate):
        raise InvalidRequestError("写入须指定来源版本和预检候选指纹")
    if expected_candidate is not None and not confirm:
        raise InvalidRequestError("候选指纹只用于确认发布")
    root = settings.custom_nodes.installation_root
    if not root or not Pointer.read(Path(root)):
        raise InvalidRequestError("未找到受管节点包安装库")
    loader = LocalNodePackLoader(root)
    loader.refresh()
    factory = SessionFactory(settings.to_database_settings())
    try:
        versions = WorkflowAppVersionService(
            session_factory=factory,
            dataset_storage=LocalDatasetStorage(settings.to_dataset_storage_settings()),
            node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
            point_cloud_policy=settings.workflow_runtime.point_cloud,
        )
        review = WorkflowSdkReview(versions)
        if source_version_id:
            return review.migrate_version(
                source_version_id, expected_candidate=expected_candidate
            )
        return review.inventory()
    finally:
        factory.engine.dispose()
