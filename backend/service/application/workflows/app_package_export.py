"""从已保存应用和不可变发布快照生成配置包。"""

from backend.contracts.workflows.app_package import AppPackage, PackageTrigger
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)

from .app_package_archive import digest, encode, pack
from .app_package_resources import portable_resources


def node_dependencies(manifest):
    """仅保留发布所用的节点版本、指纹与传递依赖。"""
    return [
        {
            "kind": kind,
            "name": item[field],
            "version": item["version"],
            "sha256": item[hash_field],
        }
        for kind, group, field, hash_field in (
            ("node", "nodes", "node_type_id", "definition_sha256"),
            ("pack", "node_packs", "node_pack_id", "manifest_sha256"),
        )
        for item in manifest[group]
    ]


def _document(app, template):
    """移除项目绑定，将图与应用绑定到包内身份。"""
    app["application_id"] = "package-app"
    for payload in (app, template):
        metadata = payload.get("metadata", {})
        for key in (
            "project_id",
            "intended_saved_object_key",
            "application_id",
            "template_id",
            "workflow_runtime_id",
            "workflow_app_version_id",
            "trigger_source_id",
        ):
            metadata.pop(key, None)
    template["template_id"] = "package-template"
    app["template_ref"].update(
        template_id="package-template", source_kind="embedded", source_uri=None
    )
    return {
        "format_id": "amvision.workflow-app-document.v1",
        "application": app,
        "template": template,
    }


def summary(package):
    """用于导出范围与导入确认的轻量结构。"""
    return {
        "display_name": package.application.application.display_name,
        "versions": [
            {"key": v.key, "display_version": v.display_version}
            for v in package.versions
        ],
        "runtimes": [r.model_dump() for r in package.runtimes],
        "triggers": [t.model_dump() for t in package.triggers],
        # 抽屉只需要资源摘要，固定样本清单保留在 ZIP 内供导入服务核对。
        "dependencies": {
            key: [{k: v for k, v in row.items() if k != "export_scopes_v1"} for row in rows]
            for key, rows in package.dependencies.items()
        },
    }


class AppPackageExport:
    """依据稳定实例 revision 解析绑定版本，触发源只读取一次。"""

    def __init__(self, project, versions, runtime, triggers, *, zeromq_image_ref=False):
        self.project = project
        self.versions = versions
        self.runtime = runtime
        self.triggers = triggers
        self.zeromq_image_ref = zeromq_image_ref

    def collect(self, app_id):
        """预览和实际下载共用相同配置读取及指纹算法。"""
        project = self.project
        draft = self.versions.get_draft_snapshot(
            project_id=project, application_id=app_id
        )
        app = _document(
            draft.application.model_dump(mode="json"),
            draft.template.model_dump(mode="json"),
        )
        instances = sorted(
            self.runtime.list_workflow_app_runtimes(
                project_id=project, application_id=app_id
            ),
            key=lambda row: row.workflow_runtime_id,
        )
        releases = self.versions.list_versions(
            project_id=project, application_id=app_id
        )
        latest = max(
            (v for v in releases if v.state == "published"),
            key=lambda v: v.version_number,
            default=None,
        )
        selected = {latest.workflow_app_version_id} if latest else set()
        bindings = {}
        for instance in instances:
            revision = instance.desired_revision_id or instance.active_revision_id
            if (
                not revision
                or instance.observed_state in ("starting", "stopping")
                or (
                    instance.observed_state == "running"
                    and instance.active_revision_id != revision
                )
            ):
                raise ResourceConflictError(
                    "运行实例正在切换版本或缺少修订，请稍后刷新"
                )
            ref = self.runtime.get_workflow_runtime_revision(
                instance.workflow_runtime_id, revision
            )
            bindings[instance.workflow_runtime_id] = ref.workflow_app_version_id
            selected.add(ref.workflow_app_version_id)
        version_keys = {}
        versions = []
        dependencies = {"draft": node_dependencies(draft.dependencies)}
        for item in sorted(releases, key=lambda v: v.version_number):
            if item.workflow_app_version_id not in selected:
                continue
            detail = self.versions.get_version_detail(
                project_id=project,
                application_id=app_id,
                workflow_app_version_id=item.workflow_app_version_id,
            )
            key = f"version-{len(versions) + 1}"
            version_keys[item.workflow_app_version_id] = key
            dependencies[key] = node_dependencies(detail.dependencies)
            versions.append(
                {
                    "key": key,
                    "display_version": item.display_version,
                    "release_notes": item.release_notes,
                    "document": _document(detail.application, detail.template),
                    "contract": {**detail.contract, "application_id": "package-app"},
                }
            )
        if selected != set(version_keys):
            raise ResourceConflictError("运行实例的关联版本已变化，请刷新")
        runtimes = []
        runtime_keys = {}
        for index, item in enumerate(instances, 1):
            key = f"runtime-{index}"
            runtime_keys[item.workflow_runtime_id] = key
            runtimes.append(
                {
                    "key": key,
                    "version": version_keys[bindings[item.workflow_runtime_id]],
                    "display_name": item.display_name,
                    "request_timeout_seconds": item.request_timeout_seconds,
                    "heartbeat_interval_seconds": item.heartbeat_interval_seconds,
                    "heartbeat_timeout_seconds": item.heartbeat_timeout_seconds,
                    "execution_policy_id": (
                        item.metadata.get("execution_policy") or {}
                    ).get("execution_policy_id"),
                }
            )
        triggers = []
        source_ids = []
        if runtime_keys:
            for item in sorted(
                self.triggers.list_trigger_sources(project_id=project),
                key=lambda t: t.trigger_source_id,
            ):
                if item.workflow_runtime_id in runtime_keys:
                    source_ids.append((item.trigger_source_id, item.updated_at))
                    triggers.append(
                        dict(
                            key=f"trigger-{len(triggers) + 1}",
                            runtime=runtime_keys[item.workflow_runtime_id],
                            **{
                                name: getattr(item, name)
                                for name in PackageTrigger.model_fields
                                if name not in ("key", "runtime")
                            },
                        )
                    )
        raw = {
            "application": app,
            "versions": versions,
            "runtimes": runtimes,
            "triggers": triggers,
        }
        resources = portable_resources(self, raw)
        dependencies.update(resources)
        package = AppPackage.model_validate_json(
            encode({**raw, "dependencies": dependencies})
        )
        revision = digest(
            [
                package.model_dump(mode="json"),
                runtime_keys,
                bindings,
                source_ids,
                version_keys,
                [(r.desired_revision_id, r.revision_generation) for r in instances],
            ]
        )
        return (
            package,
            revision,
            version_keys[latest.workflow_app_version_id] if latest else None,
        )

    def preview(self, app_id):
        """仅展示配置摘要，不返回连接参数或图节点的私有数据。"""
        package, revision, latest = self.collect(app_id)
        result = summary(package)
        result["triggers"] = [
            {k: row[k] for k in ("key", "runtime", "display_name", "trigger_kind")}
            for row in result["triggers"]
        ]
        return {**result, "revision": revision, "latest_version": latest}

    def download(self, options):
        """过滤勾选范围并重排包内键，绝不把排除项的关联资源带入包中。"""
        package, revision, latest = self.collect(options.application_id)
        if options.revision != revision:
            raise ResourceConflictError("应用、实例或触发配置已变化，请重新预览")
        raw = package.model_dump(mode="json")
        deps = raw.pop("dependencies")
        for kind, keys in (
            ("runtimes", options.runtimes),
            ("triggers", options.triggers),
        ):
            if keys is not None:
                if not set(keys) <= {row["key"] for row in raw[kind]}:
                    raise InvalidRequestError("选择项不在当前应用内")
                raw[kind] = [row for row in raw[kind] if row["key"] in keys]
        used = {r["version"] for r in raw["runtimes"]}
        if latest:
            used.add(latest)
        raw["versions"] = [v for v in raw["versions"] if v["key"] in used]
        parents = {r["key"] for r in raw["runtimes"]}
        raw["triggers"] = [t for t in raw["triggers"] if t["runtime"] in parents]
        remap = {}
        scoped = {"draft": deps["draft"]}
        for kind in ("version", "runtime", "trigger"):
            for index, row in enumerate(raw[kind + "s"], 1):
                old = row["key"]
                row["key"] = remap[old] = f"{kind}-{index}"
                if kind == "version":
                    scoped[row["key"]] = deps[old]
                elif kind == "runtime":
                    row["version"] = remap[row["version"]]
                else:
                    row["runtime"] = remap[row["runtime"]]
                scoped["refs-" + row["key"]] = deps.get("refs-" + old, [])
        scoped["refs-draft"] = deps.get("refs-draft", [])
        output = pack(
            AppPackage.model_validate_json(encode({**raw, "dependencies": scoped}))
        )
        if self.collect(options.application_id)[1] != revision:
            raise ResourceConflictError("导出期间配置已变化，请重新预览")
        return output
