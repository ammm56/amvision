"""全自动标注任务提交、直写样本、整批撤销及 5 图无落库预览服务。"""

from __future__ import annotations

from copy import deepcopy
from time import perf_counter
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import func, select

from backend.contracts.annotations import AnnotationObject, Draft, Rules
from backend.contracts.auto_annotations import (
    MAX_BATCH_SAMPLES,
    MAX_PREVIEW_SAMPLES,
    AutoAnnotationPreviewRequest,
    AutoAnnotationUndoRun,
)
from backend.service.application.annotations import AnnotationService, digest
from backend.service.application.auth.permissions import scope_granted
from backend.service.application.auto_annotation_deployments import (
    AutoAnnotationDeployments,
    normalize_candidates,
    predict_published_sample,
)
from backend.service.application.auto_annotation_workflows import (
    AutoAnnotationWorkflows,
    _guess_media_type,
    encode_workflow_text_input_binding,
    materialize_annotation_workflow_result,
    normalize_workflow_candidates,
)
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceError,
)
from backend.service.application.workflows.execution_cleanup import (
    WORKFLOW_EXECUTION_CLEANUP_ITEMS_KEY,
    WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
)
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
)
from backend.service.domain.annotations import resolve_sample_status, validate_draft
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationApplicationRecord as Application,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationRunRecord as Run,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationSampleRecord as Result,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationTemplateRecord as Template,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    AnnotationRepository,
    annotation_transaction,
    now,
    record_dict,
)
from backend.service.infrastructure.persistence.auto_annotation_repository import (
    AutoAnnotationRepository,
)
from backend.service.infrastructure.persistence.local_auth_orm import (
    LocalAuthSessionRecord,
    LocalAuthUserRecord,
    LocalAuthUserTokenRecord,
)

RUN_SCOPES = ("annotations:read", "annotations:run")
ACTIVE_TASK_STATES = {"queued", "running", "paused"}
TERMINAL_RESULT_STATES = {"succeeded", "failed"}


def required_source_scope(source_kind: str) -> str:
    """根据自动标注来源返回所需资源读取权限。"""
    return "workflows:read" if source_kind == "workflow-app" else "models:read"


def check_run_actor(session, run, project_id):
    """后台重查本地用户角色与凭据撤销状态；静态配置用户已在入口校验。"""
    grant = run.config["grant"]
    credential_type = grant.get("kind")
    if credential_type not in {"session", "user-token"}:
        return
    source_kind = str((run.config.get("source") or {}).get("kind") or "deployment")
    required_scopes = (*RUN_SCOPES, required_source_scope(source_kind))
    user = session.get(LocalAuthUserRecord, run.created_by)
    credential_class = (
        LocalAuthSessionRecord
        if credential_type == "session"
        else LocalAuthUserTokenRecord
    )
    credential = session.get(credential_class, grant.get("id"))
    if (
        user is None
        or not user.is_active
        or (user.project_ids_json and project_id not in user.project_ids_json)
        or not all(scope_granted(user.scopes_json, scope) for scope in required_scopes)
        or credential is None
        or credential.revoked_at
        or credential.user_id != run.created_by
    ):
        raise PermissionDeniedError("自动标注运行权限已撤销")


def published_input_source(job):
    """历史只保存来源身份和内容 revision，排除内部对象存储路径。"""
    return {
        key: value
        for key, value in job["source"].items()
        if key not in {"manifest_key", "request"}
    }


def response(run, task, counts, *, extra=None):
    """映射 Task 与样本写入汇总。"""
    status = task.state
    if (status == "succeeded" and counts.get("failed")) or (
        status in {"failed", "timed_out"} and counts.get("succeeded")
    ):
        status = "partial"
    elif status == "running" and task.progress_json.get("stage") == "waiting":
        status = "waiting"
    elif status == "timed_out":
        status = "failed"
    total = sum(counts.values())
    done = counts.get("succeeded", 0) + counts.get("failed", 0)
    terminal = status in {"succeeded", "partial", "failed", "cancelled"}
    raw_percent = (
        100
        if terminal
        else task.progress_json.get("percent", int(100 * done / total) if total else 0)
    )
    summary = extra or {}
    payload = {
        "id": run.id,
        "job_id": run.job_id,
        "task_id": run.task_id,
        "mode": run.mode,
        "parent_id": run.parent_id,
        "state": status,
        "stage": task.progress_json.get("stage") or status,
        "percent": raw_percent,
        "source": run.config["source"],
        "input_source": run.config["input_source"],
        "config_digest": run.config_digest,
        "created_at": run.created_at,
        "created_by": run.created_by,
        "error": task.error_message,
        "write_strategy": run.config.get("write_strategy", "unannotated_only"),
        "score_threshold": run.config["score_threshold"],
        "category_mapping": run.config["mapping"],
        "zero_candidates": summary.get("zero_candidates", 0),
        "applied_samples": summary.get("applied_samples", 0),
        "applied_objects": summary.get("applied_objects", 0),
        "reverted": summary.get("reverted", False),
        "counts": {
            "total": total,
            "succeeded": counts.get("succeeded", 0),
            "failed": counts.get("failed", 0),
            "cancelled": total - done if status == "cancelled" else 0,
            "unfinished": total - done if status != "cancelled" else 0,
        },
    }
    if (run.config.get("source") or {}).get("kind") == "workflow-app":
        payload["image_input"] = run.config.get("image_input")
        payload["text_inputs"] = dict(run.config.get("text_inputs") or {})
        payload["output_binding"] = run.config.get("output_binding")
        payload["category_field"] = run.config.get("category_field") or "class_name"
    return payload


def insert_result(repo, run_id, sample):
    """登记本次自动标注运行的固定样本列表。"""
    repo.session.add(
        Result(
            run_id=run_id,
            sample_id=sample.id,
            ordinal=sample.ordinal,
            image_digest=sample.image_digest,
            draft_revision=sample.revision,
            state="queued",
            attempts=0,
            elapsed_ms=None,
            result_run_id=None,
            candidates=[],
        )
    )


class AutoAnnotationService:
    """全自动批量直写、整批撤销与 5 图同步无落库预览服务。"""

    def __init__(self, factory, storage, *, on_queued=None):
        self.on_queued = on_queued
        self.factory = factory
        self.annotation = AnnotationService(factory, storage)
        self.deployments = AutoAnnotationDeployments(factory, storage)
        self.workflows = AutoAnnotationWorkflows(factory, storage)
        self.storage = storage

    def _validate_run_config(
        self,
        job: dict,
        *,
        source_kind: str,
        deployment_instance_id: str | None,
        workflow_runtime_id: str | None,
        source_revision: str,
        image_input: str | None,
        text_inputs: dict[str, str],
        output_binding: str | None,
        category_field: str,
        category_mapping: dict,
        score_threshold: float | None,
        write_strategy: str,
        rules_revision: int,
        owner_id: str | None,
        grant: dict,
        workflow_owner_id: str | None,
        require_async_owner: bool = True,
    ) -> tuple[dict, str]:
        """校验部署或 Workflow 应用来源及类别映射并构造运行/预览配置。"""
        categories = {c["id"] for c in job["rules"]["categories"] if c["enabled"]}
        if source_kind == "workflow-app":
            source, _ = self.workflows.resolve(job, workflow_runtime_id)
            if (require_async_owner and not workflow_owner_id) or not source["ready"]:
                raise ResourceConflictError("Workflow 应用未启动，请先在应用页手动启动")
            if source["revision"] != source_revision:
                raise ResourceConflictError(
                    "Workflow 应用版本或运行配置已变化，请重新选择"
                )
            self.workflows.validate_bindings(source, image_input, output_binding, text_inputs)
            if (
                any(
                    category is not None and category not in categories
                    for category in category_mapping.values()
                )
                or all(category is None for category in category_mapping.values())
            ):
                raise InvalidRequestError("请至少为一个输出类别映射启用中的标注类别")
            config = {
                "source": source,
                "input_source": published_input_source(job),
                "rules_revision": rules_revision,
                "image_input": image_input,
                "text_inputs": dict(text_inputs),
                "output_binding": output_binding,
                "category_field": category_field,
                "mapping": {str(key): target for key, target in category_mapping.items()},
                "score_threshold": score_threshold,
                "write_strategy": write_strategy,
                "owner_id": owner_id,
                "workflow_owner_id": workflow_owner_id,
                "grant": grant,
            }
            config_digest = digest(
                {
                    **{
                        key: config[key]
                        for key in (
                            "input_source",
                            "rules_revision",
                            "image_input",
                            "text_inputs",
                            "output_binding",
                            "category_field",
                            "mapping",
                            "score_threshold",
                        )
                    },
                    "workflow_runtime_id": source["workflow_runtime_id"],
                    "revision": source["revision"],
                }
            )
            return config, config_digest

        source, _ = self.deployments.resolve(job, deployment_instance_id)
        if require_async_owner:
            if not owner_id or not source["ready"]:
                raise ResourceConflictError("请先在部署页启动模型部署（同步或异步推理通道均可）")
        elif not source["ready"]:
            raise ResourceConflictError("所选模型部署尚未启动，请先在部署页启动同步或异步通道")
        if source["revision"] != source_revision:
            raise ResourceConflictError("模型部署已更新，请重新选择")
        normalized_mapping = {str(key): target for key, target in category_mapping.items()}
        if job["task_type"] == "anomaly" and "0" not in normalized_mapping and "1" in normalized_mapping:
            normalized_mapping["0"] = None
        int_keys = {int(key) for key in normalized_mapping}
        if (
            int_keys != set(range(len(source["labels"])))
            or any(
                category is not None and category not in categories
                for category in normalized_mapping.values()
            )
            or all(category is None for category in normalized_mapping.values())
        ):
            raise InvalidRequestError("请为所有模型类别指定启用类别或明确忽略")
        config = {
            "source": source,
            "input_source": published_input_source(job),
            "rules_revision": rules_revision,
            "mapping": normalized_mapping,
            "score_threshold": 0.3 if score_threshold is None else float(score_threshold),
            "write_strategy": write_strategy,
            "owner_id": owner_id,
            "annotation_gateway_owner_id": workflow_owner_id or owner_id,
            "grant": grant,
        }
        config_digest = digest(
            {
                **{
                    key: config[key]
                    for key in (
                        "input_source",
                        "rules_revision",
                        "mapping",
                        "score_threshold",
                    )
                },
                "deployment": source["deployment_instance_id"],
                "revision": source["revision"],
            }
        )
        return config, config_digest

    def start(self, job, body, actor, owner_id, grant, *, workflow_owner_id=None):
        """固定来源、映射与样本范围并直接提交全自动批量标注任务。"""
        request_digest = digest(body.model_dump(mode="json"))
        run_id, existing = self._existing(
            job["id"], body.request_id, actor, request_digest
        )
        if existing:
            return existing
        config, config_digest = self._validate_run_config(
            job,
            source_kind=body.source_kind,
            deployment_instance_id=getattr(body, "deployment_instance_id", None),
            workflow_runtime_id=getattr(body, "workflow_runtime_id", None),
            source_revision=body.source_revision,
            image_input=getattr(body, "image_input", None),
            text_inputs=dict(getattr(body, "text_inputs", {}) or {}),
            output_binding=getattr(body, "output_binding", None),
            category_field=getattr(body, "category_field", "class_name"),
            category_mapping=body.category_mapping,
            score_threshold=body.score_threshold,
            write_strategy=body.write_strategy,
            rules_revision=body.expected_rules_revision,
            owner_id=owner_id,
            grant=grant,
            workflow_owner_id=workflow_owner_id,
            require_async_owner=True,
        )

        def register(repo, domain, run):
            current = domain.job(job["id"])
            self._check_job(current, run)
            sample_rows = repo.scope(
                job["id"],
                selected=body.sample_ids,
                unannotated_only=(body.write_strategy == "unannotated_only"),
                limit=MAX_BATCH_SAMPLES + 1,
            )
            if not sample_rows or len(sample_rows) > MAX_BATCH_SAMPLES:
                raise InvalidRequestError("没有符合范围的样本，或所选样本不可用")
            for sample in sample_rows:
                insert_result(repo, run.id, sample)

        return self._submit(
            job,
            run_id,
            actor,
            request_digest,
            config,
            config_digest,
            "batch",
            None,
            register,
        )

    def infer_single_sample_sync(
        self,
        *,
        job: dict,
        sample: dict,
        config: dict,
        actor: str,
        published_gateway,
        workflow_runtime_service,
    ) -> tuple[list[dict], int]:
        """对单张样本同步执行部署或 Workflow 推理并返回规范化候选与耗时。"""
        source = config["source"]
        started = perf_counter()
        if source.get("kind") == "workflow-app":
            if workflow_runtime_service is None:
                raise ServiceError(
                    "Workflow 运行时服务尚未就绪",
                    code="workflow_runtime_unavailable",
                    status_code=503,
                )
            runtime = self.workflows.verify(job, source)
            path = self.storage.resolve(sample["image_key"])
            if not path.is_file():
                raise ResourceNotFoundError(f"找不到样本图片：{sample['file_name']}")
            media_type = _guess_media_type(path)
            upload_root = (
                f"workflows/runtime-inputs/{job['project_id']}/"
                f"{runtime.workflow_runtime_id}/sync-{uuid4().hex}"
            )
            receipt = self.storage.write_immutable_object(
                object_prefix=upload_root,
                content=path.read_bytes(),
                media_type=media_type,
                extension=path.suffix.lstrip(".") or None,
            )
            text_payload_types = {
                str(item["binding_id"]): str(item.get("payload_type_id") or "")
                for item in (source.get("text_inputs") or [])
                if isinstance(item, dict) and item.get("binding_id")
            }
            input_bindings = {
                key: encode_workflow_text_input_binding(
                    val, text_payload_types.get(key)
                )
                for key, val in (config.get("text_inputs") or {}).items()
            }
            input_bindings[str(config["image_input"])] = {
                "transport_kind": "storage",
                "object_key": receipt.metadata.object_key,
                "media_type": media_type,
                "width": int(sample["width"]),
                "height": int(sample["height"]),
            }
            invoke_request = WorkflowRuntimeInvokeRequest(
                input_bindings=input_bindings,
                execution_metadata={
                    "created_by": actor,
                    "annotation_sync_job_id": job["id"],
                    "annotation_sync_sample_id": sample["id"],
                    WORKFLOW_EXECUTION_CLEANUP_ITEMS_KEY: [
                        {
                            "resource_kind": WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
                            "resource_id": upload_root,
                            "metadata": {},
                        }
                    ],
                },
                expected_app_version_id=source.get("workflow_app_version_id"),
                expected_runtime_generation=source.get("generation"),
                expected_worker_instance_id=source.get("worker_epoch"),
            )
            invoke_result = workflow_runtime_service.invoke_workflow_app_runtime_with_response(
                runtime.workflow_runtime_id,
                invoke_request,
                created_by=actor,
                execution_acquisition_mode="reject",
            )
            outputs = materialize_annotation_workflow_result(
                invoke_result,
                expected_size=(int(sample["width"]), int(sample["height"])),
                dataset_storage=self.storage,
            )
            candidates = normalize_workflow_candidates(
                outputs, run_id="sync", sample=sample, config=config, job=job
            )
        else:
            if published_gateway is None:
                raise ServiceError(
                    "同步模型推理网关尚未初始化",
                    code="published_inference_gateway_unavailable",
                    status_code=503,
                )
            chosen_runtime_mode = (
                "sync"
                if source.get("sync_ready")
                else ("async" if source.get("async_ready") else "sync")
            )
            raw = predict_published_sample(
                published_gateway,
                task_type=job["task_type"],
                deployment_id=source["deployment_instance_id"],
                image_key=sample["image_key"],
                score_threshold=float(config["score_threshold"]),
                runtime_mode=chosen_runtime_mode,
            )
            candidates = normalize_candidates(
                raw, run_id="sync", sample=sample, config=config, job=job
            )
        elapsed_ms = round((perf_counter() - started) * 1000)
        return candidates, elapsed_ms

    def preview_samples(
        self,
        job: dict,
        body: AutoAnnotationPreviewRequest,
        *,
        actor: str,
        published_gateway,
        workflow_runtime_service,
    ) -> dict:
        """对最多 5 张图片运行只读同步自动标注预览，绝不写入数据库或创建任务。"""
        with annotation_transaction(self.factory) as domain:
            current_job = domain.job(job["id"])
            AnnotationService.require_available(current_job)
            AnnotationService.require_rules(current_job, body.expected_rules_revision)
            if body.sample_ids:
                selected_samples = [
                    domain.sample(job["id"], sid)
                    for sid in body.sample_ids[:MAX_PREVIEW_SAMPLES]
                ]
            else:
                unannotated = domain.samples(
                    job["id"], status="unannotated", offset=0, limit=MAX_PREVIEW_SAMPLES
                )["items"]
                selected_samples = list(unannotated)
                if len(selected_samples) < MAX_PREVIEW_SAMPLES:
                    seen = {s["id"] for s in selected_samples}
                    extra_page = domain.samples(
                        job["id"], status="annotated", offset=0, limit=MAX_PREVIEW_SAMPLES
                    )["items"]
                    for item in extra_page:
                        if item["id"] not in seen:
                            selected_samples.append(item)
                        if len(selected_samples) >= MAX_PREVIEW_SAMPLES:
                            break
        if not selected_samples:
            raise InvalidRequestError("没有可供预览的非跳过样本")

        config, _ = self._validate_run_config(
            current_job,
            source_kind=body.source_kind,
            deployment_instance_id=body.deployment_instance_id,
            workflow_runtime_id=body.workflow_runtime_id,
            source_revision=body.source_revision,
            image_input=body.image_input,
            text_inputs=dict(body.text_inputs),
            output_binding=body.output_binding,
            category_field=body.category_field,
            category_mapping=body.category_mapping,
            score_threshold=body.score_threshold,
            write_strategy="overwrite",
            rules_revision=body.expected_rules_revision,
            owner_id=None,
            grant={"kind": "user", "id": actor},
            workflow_owner_id=None,
            require_async_owner=False,
        )

        items: list[dict] = []
        for sample in selected_samples:
            try:
                candidates, elapsed_ms = self.infer_single_sample_sync(
                    job=current_job,
                    sample=sample,
                    config=config,
                    actor=actor,
                    published_gateway=published_gateway,
                    workflow_runtime_service=workflow_runtime_service,
                )
                object_candidates = [c for c in candidates if c.get("object") is not None]
                preview_entry: dict = {
                    "sample_id": sample["id"],
                    "file_name": sample["file_name"],
                    "draft_revision": sample["revision"],
                    "width": sample["width"],
                    "height": sample["height"],
                    "objects": [c["object"] for c in object_candidates],
                    "scores": [c.get("score") for c in object_candidates],
                    "elapsed_ms": elapsed_ms,
                    "error": None,
                }
                if current_job["task_type"] == "anomaly" and candidates:
                    first = candidates[0]
                    preview_entry["is_anomalous"] = bool(first.get("is_anomalous"))
                    preview_entry["verdict"] = str(
                        first.get("verdict")
                        or ("anomaly" if first.get("is_anomalous") else "normal")
                    )
                    preview_entry["anomaly_score"] = first.get("anomaly_score")
                    preview_entry["decision_threshold"] = first.get("decision_threshold")
                items.append(preview_entry)
            except ServiceError as exc:
                items.append(
                    {
                        "sample_id": sample["id"],
                        "file_name": sample["file_name"],
                        "draft_revision": sample["revision"],
                        "width": sample["width"],
                        "height": sample["height"],
                        "objects": [],
                        "scores": [],
                        "elapsed_ms": 0,
                        "error": exc.message,
                    }
                )
        return {
            "sample_count": len(items),
            "rules_revision": current_job["rules_revision"],
            "source_revision": body.source_revision,
            "items": items,
            "warnings": [],
        }

    def retry(self, job, parent_id, body, actor, grant, *, principal_scopes=None):
        """复制原运行固定配置，仅重新运行失败或未完成样本。"""
        request_digest = digest(
            {"parent_id": parent_id, **body.model_dump(mode="json")}
        )
        run_id, existing = self._existing(
            job["id"], body.request_id, actor, request_digest
        )
        if existing:
            source_kind = existing["source"]["kind"]
            if principal_scopes is not None and not scope_granted(principal_scopes, required_source_scope(source_kind)):
                raise PermissionDeniedError("缺少重试该自动标注来源所需的权限")
            return existing
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            parent = repo.run(job["id"], parent_id)
            if repo.task(parent).state in ACTIVE_TASK_STATES:
                raise ResourceConflictError("运行仍在执行")
            config, config_digest = (
                {**parent.config, "grant": grant},
                parent.config_digest,
            )
            mode = parent.mode
        source_kind = str((config.get("source") or {}).get("kind") or "deployment")
        if principal_scopes is not None and not scope_granted(
            principal_scopes, required_source_scope(source_kind)
        ):
            raise PermissionDeniedError("缺少重试该自动标注来源所需的权限")
        if source_kind == "workflow-app":
            self.workflows.verify(job, config["source"], config=config)
        else:
            self.deployments.verify(job, config["source"])

        def register(repo, domain, run):
            self._check_job(domain.job(job["id"]), run)
            states = ("failed",) if body.scope == "failed" else ("queued", "running")
            rows = repo.results(parent_id, states=states)
            if not rows:
                raise InvalidRequestError("没有符合重试条件的样本")
            for item in rows:
                sample = domain.sample(job["id"], item.sample_id)
                if not self.current_sample(sample, item):
                    raise ResourceConflictError("原运行样本草稿有修改，请重新创建运行")
                repo.session.add(
                    Result(
                        run_id=run.id,
                        sample_id=item.sample_id,
                        ordinal=item.ordinal,
                        image_digest=item.image_digest,
                        draft_revision=item.draft_revision,
                        state="queued",
                        attempts=0,
                        candidates=[],
                    )
                )

        return self._submit(
            job,
            run_id,
            actor,
            request_digest,
            config,
            config_digest,
            mode,
            parent_id,
            register,
        )

    def _existing(self, job_id, request_id, actor, request_digest):
        """请求去重边界为作业，其他用户不可重用请求身份。"""
        run_id = "auto-" + uuid5(NAMESPACE_URL, f"{job_id}:{request_id}").hex
        with annotation_transaction(self.factory) as domain:
            existing = domain.session.get(Run, run_id)
            if existing is None:
                return run_id, None
            if (
                existing.created_by != actor
                or existing.request_digest != request_digest
            ):
                raise ResourceConflictError("该运行请求身份已被使用")
        return run_id, self.get(job_id, run_id)

    def _submit(
        self,
        job,
        run_id,
        actor,
        request_digest,
        config,
        config_digest,
        mode,
        parent_id,
        register,
    ):
        """数据库登记失败时与 Task / Outbox 一起回滚。"""

        def persist(unit):
            domain = AnnotationRepository(unit.session)
            domain.lock_job(job["id"])
            run = Run(
                id=run_id,
                job_id=job["id"],
                task_id=task_id,
                request_digest=request_digest,
                config_digest=config_digest,
                config=config,
                mode=mode,
                parent_id=parent_id,
                created_by=actor,
                created_at=now(),
            )
            unit.session.add(run)
            unit.session.flush()
            register(AutoAnnotationRepository(unit.session), domain, run)
            domain.event(job["id"], "auto_annotation.queued", actor, {"run_id": run_id})

        operation = "auto_label"
        task_id = self.annotation.task_id_for_operation(job["id"], operation, run_id)
        self.annotation.submit(
            job["id"],
            operation,
            run_id,
            {"run_id": run_id, "request_digest": request_digest},
            actor,
            project_id=job["project_id"],
            persist_submission=persist,
        )
        # 只有新任务提交成功后才准备转发器。重复请求直接返回已有结果。
        if self.on_queued is not None:
            self.on_queued(job["task_type"], config["source"])
        return self.get(job["id"], run_id)

    @staticmethod
    def _check_job(job, run):
        """输入来源和语义规则变更后使既有配置失效。"""
        AnnotationService.require_available(job)
        AnnotationService.require_rules(job, run.config["rules_revision"])
        if run.config["input_source"] != published_input_source(job):
            raise ResourceConflictError("标注作业来源快照已变化")

    @staticmethod
    def current_sample(sample, item, *, allow_owned_append=False):
        """比对样本图摘要与修订。"""
        revision = item.draft_revision
        if allow_owned_append and item.applied_revision is not None:
            revision = item.applied_revision
        return (
            sample["image_digest"] == item.image_digest
            and sample["revision"] == revision
        )

    def _run_extra(self, repo, domain, job_id, run, job=None):
        """汇总运行响应所需的零结果、写入及撤销状态。"""
        current_job = job or domain.job(job_id)
        stale_rules = current_job["rules_revision"] != run.config["rules_revision"]
        zero_candidates, counts_summary = repo.candidate_summary(
            run, stale_job_rules=stale_rules
        )
        active_apps = (
            domain.session.scalar(
                select(func.count())
                .select_from(Application)
                .where(
                    Application.job_id == job_id,
                    Application.run_id == run.id,
                    Application.mode == "auto_write",
                    Application.reverted_by_application_id.is_(None),
                )
            )
            or 0
        )
        total_apps = (
            domain.session.scalar(
                select(func.count())
                .select_from(Application)
                .where(
                    Application.job_id == job_id,
                    Application.run_id == run.id,
                    Application.mode == "auto_write",
                )
            )
            or 0
        )
        return {
            "zero_candidates": zero_candidates,
            "applied_samples": counts_summary["applied_samples"],
            "applied_objects": counts_summary["applied_objects"],
            "reverted": total_apps > 0 and active_apps == 0,
        }

    def get(self, job_id, run_id):
        """读取单次自动标注运行与样本汇总。"""
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            job = domain.job(job_id)
            return response(
                run,
                repo.task(run),
                repo.counts(run.id),
                extra=self._run_extra(repo, domain, job_id, run, job),
            )

    def list(self, job_id, offset, limit):
        """分页列出作业内自动标注运行历史。"""
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            job = domain.job(job_id)
            return [
                response(
                    run,
                    repo.task(run),
                    repo.counts(run.id),
                    extra=self._run_extra(repo, domain, job_id, run, job),
                )
                for run in repo.runs(job_id, offset, limit)
            ]

    def cancel(self, job_id, run_id, actor):
        """取消在途自动标注任务。"""
        with annotation_transaction(self.factory) as domain:
            run = AutoAnnotationRepository(domain.session).run(job_id, run_id)
            task_id = run.task_id
        self.annotation.jobs.tasks.cancel_task(task_id, cancelled_by=actor)
        return self.get(job_id, run_id)

    def auto_apply_sample(self, job_id: str, run_id: str, sample_id: str, actor: str) -> dict:
        """按 write_strategy 将模型结果直接写入样本（保留撤销前快照）。"""
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            return self.apply_sample_result(domain, repo, run, repo.result(run, sample_id), actor)

    def apply_sample_result(self, domain: AnnotationRepository, repo: AutoAnnotationRepository,
                            run: Run, item: Result, actor: str) -> dict:
        """在调用方事务内校验固定修订、写入样本并登记可撤回记录。"""
        if item.applied_revision is not None:
            return {"status": "already_applied", "applied": 0}
        job_id, run_id, sample_id = run.job_id, run.id, item.sample_id
        job = domain.job(job_id)
        sample = domain.sample(job_id, sample_id)
        candidates = list(item.candidates or [])
        if not candidates:
            return {"status": "empty", "applied": 0}

        write_strategy = (run.config or {}).get("write_strategy", "unannotated_only")
        try:
            self._check_job(job, run)
            if sample["status"] == "skipped":
                raise ResourceConflictError("样本已标记跳过")
            if write_strategy == "unannotated_only" and sample["status"] != "unannotated":
                raise ResourceConflictError("样本已有人工标注（仅未标注策略不覆盖）")
            if not self.current_sample(sample, item):
                raise ResourceConflictError("样本修订在推理期间发生变化")
            if job["task_type"] == "anomaly":
                inferred_is_anomalous = any(bool(c.get("is_anomalous")) for c in candidates)
                new_objects = (
                    [
                        AnnotationObject.model_validate(c["object"])
                        for c in candidates
                        if c.get("object") is not None
                    ]
                    if inferred_is_anomalous
                    else []
                )
                next_draft = Draft(
                    objects=new_objects,
                    disposition="normal",
                    reason="",
                    is_anomalous=inferred_is_anomalous,
                )
            else:
                new_objects = [
                    AnnotationObject.model_validate(c["object"])
                    for c in candidates
                    if c.get("object") is not None
                ]
                if job["task_type"] == "classification":
                    new_objects = new_objects[:1]
                next_draft = Draft(
                    objects=new_objects,
                    disposition="normal",
                    reason="",
                    is_anomalous=None,
                )
            validate_draft(
                next_draft,
                job["task_type"],
                Rules.model_validate(job["rules"]),
                sample["width"],
                sample["height"],
            )
        except (ResourceConflictError, InvalidRequestError) as exc:
            item.error_code = "auto_write_skipped"
            item.error = f"跳过直接写入（{exc.message}）"[:1024]
            return {"status": "conflict", "applied": 0}

        before_revision = int(sample["revision"])
        before_draft = deepcopy(sample["draft"])
        before_status = str(sample["status"])
        next_status = resolve_sample_status(next_draft, job["task_type"])
        next_source = "auto" if next_status == "annotated" else "none"
        candidate_ids = [str(c["id"]) for c in candidates]
        object_ids = [obj.id for obj in new_objects]

        domain.cas_job(job_id, job["revision"])
        domain.update_sample(
            job_id,
            sample_id,
            before_revision,
            draft=next_draft.model_dump(mode="json"),
            status=next_status,
            annotation_source=next_source,
        )
        after_revision = before_revision + 1
        item.applied_revision = after_revision
        item.candidates = [{**c, "state": "accepted"} for c in candidates]
        app_id = uuid4().hex
        repo.session.add(
            Application(
                id=app_id,
                job_id=job_id,
                run_id=run_id,
                sample_id=sample_id,
                mode="auto_write",
                candidate_ids=candidate_ids,
                object_ids=object_ids,
                before_revision=before_revision,
                after_revision=after_revision,
                before_draft=before_draft,
                before_status=before_status,
                before_annotation_source=sample["annotation_source"],
                reverted_by_application_id=None,
                actor=actor,
                created_at=now(),
            )
        )
        domain.event(
            job_id,
            "auto_annotation.auto_written",
            actor,
            {
                "run_id": run_id,
                "sample_id": sample_id,
                "application_id": app_id,
                "object_count": len(object_ids),
            },
        )
        return {"status": "applied", "applied": len(object_ids)}

    def undo_run(
        self, job_id: str, run_id: str, body: AutoAnnotationUndoRun, actor: str
    ) -> dict:
        """按批次一键撤销尚未经历后续人工修改的所有自动/传播写入。"""
        receipt = "auto-run-undo:" + digest([run_id, body.request_id])[:40]
        signature = digest(body.model_dump(mode="json"))
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            previous = domain.receipt(job_id, receipt)
            if previous:
                if (
                    previous["actor"] != actor
                    or previous["payload"]["signature"] != signature
                ):
                    raise ResourceConflictError("该整批撤销请求身份已被使用")
                return previous["payload"]["result"]

            job = domain.job(job_id)
            AnnotationService.require_available(job)
            apps = list(
                domain.session.scalars(
                    select(Application).where(
                        Application.job_id == job_id,
                        Application.run_id == run_id,
                        Application.mode == "auto_write",
                        Application.reverted_by_application_id.is_(None),
                    )
                )
            )
            if not apps:
                result = {
                    "run_id": run_id,
                    "reverted_samples": 0,
                    "skipped_modified_samples": 0,
                    "total_applications": 0,
                }
                domain.event(
                    job_id,
                    "auto_annotation.run_undone",
                    actor,
                    {"run_id": run_id, "result": result, "signature": signature},
                    receipt,
                )
                return result

            domain.cas_job(job_id, job["revision"])
            reverted = 0
            skipped_modified = 0
            for app in apps:
                sample = domain.sample(job_id, app.sample_id)
                if sample["revision"] != app.after_revision:
                    skipped_modified += 1
                    continue
                restored_draft = (
                    deepcopy(app.before_draft)
                    if app.before_draft is not None
                    else Draft().model_dump(mode="json")
                )
                restored_status = str(
                    app.before_status
                    or resolve_sample_status(restored_draft, job["task_type"])
                )
                restored_source = app.before_annotation_source
                if restored_source is None:
                    # 旧批次未保存来源时，沿用既有恢复行为。
                    restored_source = "manual" if restored_status == "annotated" else "none"
                before_revision = int(sample["revision"])
                after_revision = before_revision + 1
                domain.update_sample(
                    job_id,
                    app.sample_id,
                    before_revision,
                    draft=restored_draft,
                    status=restored_status,
                    annotation_source=restored_source,
                )
                undo_id = uuid4().hex
                app.reverted_by_application_id = undo_id
                domain.session.add(
                    Application(
                        id=undo_id,
                        job_id=job_id,
                        run_id=run.id,
                        sample_id=app.sample_id,
                        mode="undo",
                        candidate_ids=list(app.candidate_ids or []),
                        object_ids=list(app.object_ids or []),
                        before_revision=before_revision,
                        after_revision=after_revision,
                        before_draft=deepcopy(sample["draft"]),
                        before_status=str(sample["status"]),
                        before_annotation_source=sample["annotation_source"],
                        reverted_by_application_id=None,
                        actor=actor,
                        created_at=now(),
                    )
                )
                reverted += 1

            result = {
                "run_id": run_id,
                "reverted_samples": reverted,
                "skipped_modified_samples": skipped_modified,
                "total_applications": len(apps),
            }
            domain.event(
                job_id,
                "auto_annotation.run_undone",
                actor,
                {"run_id": run_id, "result": result, "signature": signature},
                receipt,
            )
            return result

    @staticmethod
    def list_templates(
        factory,
        project_id: str,
        *,
        task_type: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> dict:
        """查询项目内自动标注配置模板。"""
        with annotation_transaction(factory) as domain:
            conditions = [Template.project_id == project_id]
            if task_type:
                conditions.append(Template.task_type == task_type)
            total = (
                domain.session.scalar(
                    select(func.count()).select_from(Template).where(*conditions)
                )
                or 0
            )
            rows = list(
                domain.session.scalars(
                    select(Template)
                    .where(*conditions)
                    .order_by(Template.updated_at.desc(), Template.name.asc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            return {
                "items": [record_dict(row) for row in rows],
                "total": int(total),
                "offset": offset,
                "limit": limit,
            }

    @staticmethod
    def create_template(factory, body, actor: str) -> dict:
        """保存项目内自动标注配置模板（同项目同名同类型不可重复）。"""
        with annotation_transaction(factory) as domain:
            existing = domain.session.scalar(
                select(Template).where(
                    Template.project_id == body.project_id,
                    Template.task_type == body.task_type,
                    Template.name == body.name,
                )
            )
            if existing is not None:
                raise ResourceConflictError("当前项目与任务类型下已存在同名配置模板")
            stamp = now()
            row = Template(
                id=uuid4().hex,
                project_id=body.project_id,
                task_type=body.task_type,
                name=body.name,
                source_kind=body.source_kind,
                config=dict(body.config),
                created_by=actor,
                created_at=stamp,
                updated_at=stamp,
            )
            domain.session.add(row)
            return record_dict(row)

    @staticmethod
    def delete_template(factory, template_id: str, *, visible_project_ids=()) -> dict:
        """删除项目内不再需要的自动标注模板；不影响已执行历史运行。"""
        with annotation_transaction(factory) as domain:
            row = domain.session.get(Template, template_id)
            if row is None or (
                visible_project_ids and row.project_id not in visible_project_ids
            ):
                raise ResourceNotFoundError("找不到指定的自动标注模板")
            domain.session.delete(row)
            return {"deleted": True, "template_id": template_id}
