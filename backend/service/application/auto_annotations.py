"""固定自动标注配置和样本范围，提交任务并管理候选状态。"""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import func, select

from backend.contracts.annotations import AnnotationObject, Draft, Rules
from backend.contracts.auto_annotations import (
    MAX_BATCH_SAMPLES,
    MAX_TRIAL_SAMPLES,
    AutoAnnotationDecision,
)
from backend.service.application.annotations import AnnotationService, digest
from backend.service.application.auth.permissions import scope_granted
from backend.service.application.auto_annotation_deployments import (
    AutoAnnotationDeployments,
)
from backend.service.application.auto_annotation_workflows import (
    AutoAnnotationWorkflows,
)
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceConflictError,
    ResourceNotFoundError,
)
from backend.service.domain.annotations import validate_draft
from backend.service.domain.auto_annotation_metrics import evaluate_run_against_reference
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationApplicationRecord as Application,
    AutoAnnotationRunRecord as Run,
    AutoAnnotationSampleRecord as Result,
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
    """映射 Task 与实际样本结局，区分部分成功与所有成功。"""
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
    raw_percent = 100 if terminal else task.progress_json.get(
        "percent", int(100 * done / total) if total else 0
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
        "apply_mode": run.config.get("apply_mode", "review_candidates"),
        "score_threshold": run.config["score_threshold"],
        "category_mapping": run.config["mapping"],
        "zero_candidates": summary.get("zero_candidates", 0),
        "candidate_counts": summary.get(
            "candidate_counts",
            {"total": 0, "pending": 0, "accepted": 0, "rejected": 0, "stale": 0},
        ),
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


def insert_result(repo, run_id, sample, *, reuse=None):
    """登记固定样本身份；同一结果对象只存一次。"""
    repo.session.add(
        Result(
            run_id=run_id,
            sample_id=sample.id,
            ordinal=sample.ordinal,
            image_digest=sample.image_digest,
            draft_revision=sample.revision,
            state="succeeded" if reuse else "queued",
            attempts=0,
            elapsed_ms=reuse.elapsed_ms if reuse else None,
            result_run_id=(reuse.result_run_id or reuse.run_id) if reuse else None,
            candidates=[],
        )
    )


class AutoAnnotationService:
    """可从浏览器或 worker 使用的自动标注应用服务。"""

    def __init__(self, factory, storage):
        """共享标注任务体系和部署/Workflow 解析服务。"""
        self.factory = factory
        self.annotation = AnnotationService(factory, storage)
        self.deployments = AutoAnnotationDeployments(factory, storage)
        self.workflows = AutoAnnotationWorkflows(factory, storage)

    def start(self, job, body, actor, owner_id, grant, *, workflow_owner_id=None):
        """固定版本、映射、试跑及样本修订，并原子提交至 Outbox。"""
        request_digest = digest(body.model_dump(mode="json"))
        run_id, existing = self._existing(
            job["id"], body.request_id, actor, request_digest
        )
        if existing:
            return existing
        categories = {c["id"] for c in job["rules"]["categories"] if c["enabled"]}
        if body.source_kind == "workflow-app":
            source, _ = self.workflows.resolve(job, body.workflow_runtime_id)
            if not workflow_owner_id or not source["ready"]:
                raise ResourceConflictError("Workflow 应用未启动，请先在应用页手动启动")
            if source["revision"] != body.source_revision:
                raise ResourceConflictError("Workflow 应用版本或运行配置已变化，请重新选择")
            if body.image_input not in {item["binding_id"] for item in source["image_inputs"]}:
                raise InvalidRequestError("所选图像输入不在当前 Workflow 应用公开接口中")
            if body.output_binding not in {item["binding_id"] for item in source["outputs"]}:
                raise InvalidRequestError("所选输出结果不在当前 Workflow 应用公开接口中")
            declared_text = {item["binding_id"] for item in source["text_inputs"]}
            if not set(body.text_inputs) <= declared_text:
                raise InvalidRequestError("包含未声明的 Workflow 文本或提示输入")
            if (
                any(
                    category is not None and category not in categories
                    for category in body.category_mapping.values()
                )
                or all(category is None for category in body.category_mapping.values())
            ):
                raise InvalidRequestError("请至少为一个输出类别映射启用中的标注类别")
            config = {
                "source": source,
                "input_source": published_input_source(job),
                "rules_revision": body.expected_rules_revision,
                "image_input": body.image_input,
                "text_inputs": dict(body.text_inputs),
                "output_binding": body.output_binding,
                "category_field": body.category_field,
                "mapping": {
                    str(key): target for key, target in body.category_mapping.items()
                },
                "score_threshold": body.score_threshold,
                "apply_mode": body.apply_mode,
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
        else:
            source, _ = self.deployments.resolve(job, body.deployment_instance_id)
            if not owner_id or not source["ready"]:
                raise ResourceConflictError("先启动部署的异步推理通道")
            if source["revision"] != body.source_revision:
                raise ResourceConflictError("模型部署已更新，请重新选择")
            if (
                set(body.category_mapping) != set(range(len(source["labels"])))
                or any(
                    category is not None and category not in categories
                    for category in body.category_mapping.values()
                )
                or all(category is None for category in body.category_mapping.values())
            ):
                raise InvalidRequestError("请为所有模型类别指定启用类别或明确忽略")
            config = {
                "source": source,
                "input_source": published_input_source(job),
                "rules_revision": body.expected_rules_revision,
                "mapping": {
                    str(key): target for key, target in body.category_mapping.items()
                },
                "score_threshold": body.score_threshold,
                "apply_mode": body.apply_mode,
                "owner_id": owner_id,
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

        def register(repo, domain, run):
            current = domain.job(job["id"])
            self._check_job(current, run)
            ceiling = MAX_TRIAL_SAMPLES if body.mode == "trial" else MAX_BATCH_SAMPLES
            sample_rows = repo.scope(
                job["id"],
                selected=body.sample_ids,
                unannotated_only=body.unannotated_only,
                limit=ceiling if body.mode == "trial" else ceiling + 1,
            )
            if (
                not sample_rows
                or len(sample_rows) > ceiling
                or (body.sample_ids and len(sample_rows) != len(body.sample_ids))
            ):
                raise InvalidRequestError("没有符合范围的样本，或所选样本不可用")
            reusable = {}
            if body.trial_run_id:
                trial = repo.run(job["id"], body.trial_run_id)
                if (
                    trial.mode != "trial"
                    or trial.config_digest != run.config_digest
                    or repo.task(trial).state != "succeeded"
                    or repo.counts(trial.id).get("failed")
                ):
                    raise ResourceConflictError("批量运行需要同配置的成功试跑")
                reusable = {item.sample_id: item for item in repo.results(trial.id)}
                for item in reusable.values():
                    if not self.current_sample(
                        domain.sample(job["id"], item.sample_id), item
                    ):
                        raise ResourceConflictError("试跑样本草稿已修改，请重新试跑")
            for sample in sample_rows:
                insert_result(repo, run.id, sample, reuse=reusable.get(sample.id))

        return self._submit(
            job,
            run_id,
            actor,
            request_digest,
            config,
            config_digest,
            body.mode,
            body.trial_run_id,
            register,
        )

    def retry(self, job, parent_id, body, actor, grant, *, principal_scopes=None):
        """复制原运行固定配置，仅派发明确要求的失败或未完成样本。"""
        request_digest = digest(
            {"parent_id": parent_id, **body.model_dump(mode="json")}
        )
        run_id, existing = self._existing(
            job["id"], body.request_id, actor, request_digest
        )
        if existing:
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
            self.workflows.verify(job, config["source"])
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
                    raise ResourceConflictError("原运行样本草稿有修改，请创建新运行")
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
        """请求去重的边界为作业，其他用户不可重用发起请求。"""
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
        """数据库登记若失败，Task 及 Outbox 同时回滚。"""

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
        return self.get(job["id"], run_id)

    @staticmethod
    def _check_job(job, run):
        """输入来源和语义规则的任何变化使旧运行失效。"""
        AnnotationService.require_available(job)
        AnnotationService.require_rules(job, run.config["rules_revision"])
        if run.config["input_source"] != published_input_source(job):
            raise ResourceConflictError("标注作业来源快照已变化")

    @staticmethod
    def current_sample(sample, item, *, allow_owned_append=False):
        """比较固定修订；同一结果可识别上一笔由自己追加的草稿修订。"""
        revision = item.draft_revision
        if allow_owned_append and item.applied_revision is not None:
            revision = item.applied_revision
        return (
            sample["image_digest"] == item.image_digest
            and sample["revision"] == revision
        )

    def _run_extra(self, repo, domain, job_id, run, job=None):
        """汇总运行响应所需的零候选及候选状态计数。"""
        current_job = job or domain.job(job_id)
        stale_rules = current_job["rules_revision"] != run.config["rules_revision"]
        zero_candidates, candidate_counts = repo.candidate_summary(
            run, stale_job_rules=stale_rules
        )
        return {
            "zero_candidates": zero_candidates,
            "candidate_counts": candidate_counts,
        }

    def get(self, job_id, run_id):
        """读取任务和持久化结果汇总。"""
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
        """返回作业下按时间排列的运行。"""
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

    def _serialize_sample_row(self, repo, domain, job_id, job, task, run, row):
        """序列化单个样本结果并实时反映候选失效状态。"""
        sample = domain.sample(job_id, row.sample_id)
        origin = repo.candidate_result(run, row)
        stale = job["rules_revision"] != run.config["rules_revision"] or (
            not self.current_sample(sample, origin, allow_owned_append=True)
        )
        candidates = [
            {**item, "state": "stale"}
            if stale and item["state"] == "pending"
            else item
            for item in origin.candidates
        ]
        scores = [
            float(item["score"])
            for item in candidates
            if isinstance(item.get("score"), (int, float))
            and not isinstance(item.get("score"), bool)
        ]
        state = row.state
        if state not in TERMINAL_RESULT_STATES and task.state == "cancelled":
            state = "cancelled"
        elif state == "running" and task.state not in ACTIVE_TASK_STATES:
            state = "queued"
        return {
            "sample_id": row.sample_id,
            "file_name": sample["file_name"],
            "ordinal": row.ordinal,
            "width": sample["width"],
            "height": sample["height"],
            "draft": sample["draft"],
            "state": state,
            "revision": sample["revision"],
            "input_revision": row.draft_revision,
            "image_digest": row.image_digest,
            "attempts": row.attempts,
            "elapsed_ms": row.elapsed_ms,
            "error": row.error,
            "error_code": row.error_code,
            "candidates": candidates,
            "min_score": min(scores) if scores else None,
            "reused_from": row.result_run_id,
        }

    def _collect_reference_samples(self, repo, domain, job_id: str, run, rows) -> list[dict]:
        """筛选已复核且未跳过的成功样本，作为参考真值与对应候选输入。"""
        evaluated: list[dict] = []
        for row in rows:
            if row.state != "succeeded":
                continue
            sample = domain.sample(job_id, row.sample_id)
            draft = sample.get("draft") or {}
            if sample.get("status") != "approved" or draft.get("disposition") == "skipped":
                continue
            origin = repo.candidate_result(run, row)
            evaluated.append(
                {
                    "sample_id": row.sample_id,
                    "gt_objects": list(draft.get("objects") or []),
                    "candidates": list(origin.candidates or []),
                }
            )
        return evaluated

    def evaluate_run(self, job_id: str, run_id: str, *, iou_threshold: float = 0.5) -> dict:
        """基于作业内已复核参考样本计算单次自动标注运行的量化指标。"""
        if not (0.05 <= iou_threshold <= 0.99):
            raise InvalidRequestError("IoU 阈值必须在 0.05 至 0.99 之间")
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            job = domain.job(job_id)
            rows = repo.results(run_id)
            evaluated_samples = self._collect_reference_samples(repo, domain, job_id, run, rows)
            return evaluate_run_against_reference(
                job,
                evaluated_samples,
                total_run_samples=len(rows),
                iou_threshold=iou_threshold,
            )

    def sample_results(
        self,
        job_id,
        run_id,
        offset,
        limit,
        *,
        state_filter: str = "",
        sort: str = "ordinal",
    ):
        """返回分页结果，支持按状态筛选与按序号/低置信度/候选数量排序。"""
        normalized_filter = (state_filter or "").strip()
        allowed_filters = {
            "",
            "all",
            "succeeded",
            "failed",
            "unfinished",
            "zero_candidates",
            "pending",
        }
        if normalized_filter not in allowed_filters:
            raise InvalidRequestError("不支持的样本筛选条件")
        normalized_sort = (sort or "ordinal").strip()
        allowed_sorts = {"ordinal", "lowest_confidence", "most_candidates"}
        if normalized_sort not in allowed_sorts:
            raise InvalidRequestError("不支持的样本排序方式")
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            task, job = repo.task(run), domain.job(job_id)
            counts = repo.counts(run_id)
            if (
                normalized_sort == "ordinal"
                and normalized_filter in {"", "all", "succeeded", "failed", "unfinished"}
            ):
                states_map = {
                    "succeeded": ("succeeded",),
                    "failed": ("failed",),
                    "unfinished": ("queued", "running"),
                }
                states = states_map.get(normalized_filter)
                if normalized_filter in {"", "all"}:
                    total = sum(counts.values())
                elif normalized_filter == "unfinished":
                    total = counts.get("queued", 0) + counts.get("running", 0)
                else:
                    total = counts.get(normalized_filter, 0)
                items = [
                    self._serialize_sample_row(repo, domain, job_id, job, task, run, row)
                    for row in repo.results(
                        run_id, states=states, offset=offset, limit=limit
                    )
                ]
                return {"items": items, "total": total}
            matched = []
            for row in repo.results(run_id):
                serialized = self._serialize_sample_row(
                    repo, domain, job_id, job, task, run, row
                )
                if normalized_filter == "succeeded" and serialized["state"] != "succeeded":
                    continue
                if normalized_filter == "failed" and serialized["state"] != "failed":
                    continue
                if (
                    normalized_filter == "unfinished"
                    and serialized["state"] not in {"queued", "running"}
                ):
                    continue
                if normalized_filter == "zero_candidates" and not (
                    serialized["state"] == "succeeded" and not serialized["candidates"]
                ):
                    continue
                if normalized_filter == "pending" and not any(
                    item["state"] == "pending" for item in serialized["candidates"]
                ):
                    continue
                matched.append(serialized)
            if normalized_sort == "lowest_confidence":
                matched.sort(
                    key=lambda item: (
                        0 if item["min_score"] is not None else 1,
                        item["min_score"] if item["min_score"] is not None else 2.0,
                        item["ordinal"],
                        item["sample_id"],
                    )
                )
            elif normalized_sort == "most_candidates":
                matched.sort(
                    key=lambda item: (
                        -len(item["candidates"]),
                        item["ordinal"],
                        item["sample_id"],
                    )
                )
            else:
                matched.sort(key=lambda item: (item["ordinal"], item["sample_id"]))
            return {
                "items": matched[offset : offset + limit],
                "total": len(matched),
            }

    def cancel(self, job_id, run_id, actor):
        """利用 Task 取消撤销后续派发，不清除已持久化的样本结果。"""
        with annotation_transaction(self.factory) as domain:
            run = AutoAnnotationRepository(domain.session).run(job_id, run_id)
            task_id = run.task_id
        self.annotation.jobs.tasks.cancel_task(task_id, cancelled_by=actor)
        return self.get(job_id, run_id)

    def decide(self, job_id, run_id, sample_id, body, actor):
        """在同事务内写入候选决策和追加草稿，保护已审核或修改过的样本。"""
        receipt = "auto:" + digest([run_id, sample_id, body.request_id])
        signature = digest(body.model_dump(mode="json"))
        with annotation_transaction(self.factory) as domain:
            domain.lock_job(job_id)
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            previous = domain.receipt(job_id, receipt)
            if previous:
                if (
                    previous["actor"] != actor
                    or previous["payload"]["signature"] != signature
                ):
                    raise ResourceConflictError("该候选审阅请求身份已被使用")
                return previous["payload"]["result"]
            job, sample = domain.job(job_id), domain.sample(job_id, sample_id)
            origin = repo.candidate_result(run, repo.result(run, sample_id))
            candidates = {item["id"]: item for item in origin.candidates}
            if not set(body.candidate_ids) <= candidates.keys():
                raise InvalidRequestError("有候选不属于该样本")
            decided = "accepted" if body.action == "accept" else "rejected"
            selected = [candidates[key] for key in body.candidate_ids]
            if all(item["state"] == decided for item in selected):
                return {"revision": sample["revision"], "state": decided}
            if any(item["state"] != "pending" for item in selected):
                raise ResourceConflictError("候选已有处理结果")
            revision = sample["revision"]
            before_revision = revision
            applied_object_ids: list[str] = []
            if body.action == "accept":
                self._check_job(job, run)
                if (
                    revision != body.expected_revision
                    or not self.current_sample(sample, origin, allow_owned_append=True)
                    or sample["status"] not in {"unannotated", "draft", "returned"}
                    or sample["draft"]["disposition"] != "normal"
                ):
                    raise ResourceConflictError("样本草稿已更新，不能应用旧候选")
                draft = Draft.model_validate(sample["draft"])
                new_objects = [
                    AnnotationObject.model_validate(item["object"]) for item in selected
                ]
                applied_object_ids = [obj.id for obj in new_objects]
                draft.objects.extend(new_objects)
                # 重新验证完整草稿以应用总对象数及单标签限制。
                if len(draft.objects) > 10000:
                    raise InvalidRequestError("应用后草稿对象超过 10000 个")
                validate_draft(
                    draft,
                    job["task_type"],
                    Rules.model_validate(job["rules"]),
                    sample["width"],
                    sample["height"],
                )
                domain.cas_job(job_id, job["revision"])
                domain.update_sample(
                    job_id,
                    sample_id,
                    revision,
                    draft=draft.model_dump(mode="json"),
                    status="draft",
                    review={},
                )
                revision += 1
                origin.applied_revision = revision
                repo.session.add(
                    Application(
                        id=uuid4().hex,
                        job_id=job_id,
                        run_id=run_id,
                        sample_id=sample_id,
                        mode="manual_accept",
                        candidate_ids=list(body.candidate_ids),
                        object_ids=applied_object_ids,
                        before_revision=before_revision,
                        after_revision=revision,
                        reverted_by_application_id=None,
                        actor=actor,
                        created_at=now(),
                    )
                )
            origin.candidates = [
                {**item, "state": decided} if item["id"] in body.candidate_ids else item
                for item in origin.candidates
            ]
            result = {"revision": revision, "state": decided}
            domain.event(
                job_id,
                f"auto_annotation.{decided}",
                actor,
                {
                    "run_id": run_id,
                    "sample_id": sample_id,
                    "candidate_ids": body.candidate_ids,
                    "result": result,
                    "signature": signature,
                },
                receipt,
            )
            return result

    def bulk_decide(self, job_id, run_id, body, actor):
        """按运行或筛选范围逐样本提交候选决策；单样本冲突不阻断其余样本。"""
        bulk_receipt = "auto-bulk:" + digest([run_id, body.request_id])[:40]
        signature = digest(body.model_dump(mode="json"))
        plan = []
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            repo.run(job_id, run_id)
            previous = domain.receipt(job_id, bulk_receipt)
            if previous:
                if (
                    previous["actor"] != actor
                    or previous["payload"]["signature"] != signature
                ):
                    raise ResourceConflictError("该批量审阅请求身份已被使用")
                return previous["payload"]["result"]
            run = repo.run(job_id, run_id)
            selected_set = set(body.sample_ids) if body.sample_ids else None
            for row in repo.results(run_id):
                if selected_set is not None and row.sample_id not in selected_set:
                    continue
                sample = domain.sample(job_id, row.sample_id)
                origin = repo.candidate_result(run, row)
                matched_ids = []
                if row.state == "succeeded":
                    for item in origin.candidates or []:
                        if item.get("state") != "pending":
                            continue
                        if (
                            body.category_id is not None
                            and item.get("object", {}).get("category_id")
                            != body.category_id
                        ):
                            continue
                        if body.min_score is not None:
                            score = item.get("score")
                            if score is None or score < body.min_score:
                                continue
                        matched_ids.append(item["id"])
                plan.append(
                    (
                        row.sample_id,
                        sample["file_name"],
                        sample["revision"],
                        matched_ids,
                    )
                )
        items = []
        succeeded_samples = 0
        conflicted_samples = 0
        failed_samples = 0
        skipped_samples = 0
        applied_candidates = 0
        for sample_id, file_name, sample_revision, matched_ids in plan:
            if not matched_ids:
                skipped_samples += 1
                items.append(
                    {
                        "sample_id": sample_id,
                        "file_name": file_name,
                        "status": "skipped",
                        "candidate_count": 0,
                        "error": None,
                    }
                )
                continue
            single_body = AutoAnnotationDecision(
                request_id="bulk:" + digest([body.request_id, sample_id])[:40],
                expected_revision=sample_revision,
                candidate_ids=matched_ids,
                action=body.action,
            )
            try:
                self.decide(job_id, run_id, sample_id, single_body, actor)
                succeeded_samples += 1
                applied_candidates += len(matched_ids)
                items.append(
                    {
                        "sample_id": sample_id,
                        "file_name": file_name,
                        "status": "succeeded",
                        "candidate_count": len(matched_ids),
                        "error": None,
                    }
                )
            except ResourceConflictError as exc:
                conflicted_samples += 1
                items.append(
                    {
                        "sample_id": sample_id,
                        "file_name": file_name,
                        "status": "conflict",
                        "candidate_count": len(matched_ids),
                        "error": exc.message,
                    }
                )
            except InvalidRequestError as exc:
                failed_samples += 1
                items.append(
                    {
                        "sample_id": sample_id,
                        "file_name": file_name,
                        "status": "failed",
                        "candidate_count": len(matched_ids),
                        "error": exc.message,
                    }
                )
        summary = {
            "action": body.action,
            "processed_samples": len(plan),
            "succeeded_samples": succeeded_samples,
            "conflicted_samples": conflicted_samples,
            "failed_samples": failed_samples,
            "skipped_samples": skipped_samples,
            "applied_candidates": applied_candidates,
            "items": items,
        }
        with annotation_transaction(self.factory) as domain:
            previous = domain.receipt(job_id, bulk_receipt)
            if previous:
                return previous["payload"]["result"]
            domain.event(
                job_id,
                f"auto_annotation.bulk_{body.action}",
                actor,
                {
                    "run_id": run_id,
                    "result": summary,
                    "signature": signature,
                },
                bulk_receipt,
            )
        return summary

    def auto_apply_sample(self, job_id: str, run_id: str, sample_id: str, actor: str) -> dict:
        """按规则把单样本待审候选自动写入草稿（不自动通过复核），保护已有修改。"""
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            job = domain.job(job_id)
            sample = domain.sample(job_id, sample_id)
            item = repo.result(run, sample_id)
            origin = repo.candidate_result(run, item)
            pending = [c for c in (origin.candidates or []) if c.get("state") == "pending"]
            if not pending:
                return {"status": "skipped", "applied": 0}
            try:
                self._check_job(job, run)
                if (
                    not self.current_sample(sample, origin, allow_owned_append=True)
                    or sample["status"] not in {"unannotated", "draft", "returned"}
                    or sample["draft"]["disposition"] != "normal"
                ):
                    raise ResourceConflictError("样本草稿已更新或当前状态不允许自动写入")
                draft = Draft.model_validate(sample["draft"])
                new_objects = [
                    AnnotationObject.model_validate(c["object"]) for c in pending
                ]
                if len(draft.objects) + len(new_objects) > 10000:
                    raise InvalidRequestError("应用后草稿对象超过 10000 个")
                draft.objects.extend(new_objects)
                validate_draft(
                    draft,
                    job["task_type"],
                    Rules.model_validate(job["rules"]),
                    sample["width"],
                    sample["height"],
                )
            except (ResourceConflictError, InvalidRequestError) as exc:
                item.error_code = "auto_write_draft_conflict"
                item.error = f"推理成功但未自动写草稿（{exc.message}），候选已保留待审阅"[:1024]
                return {"status": "conflict", "applied": 0}

            before_revision = int(sample["revision"])
            candidate_ids = [str(c["id"]) for c in pending]
            object_ids = [obj.id for obj in new_objects]
            domain.cas_job(job_id, job["revision"])
            domain.update_sample(
                job_id,
                sample_id,
                before_revision,
                draft=draft.model_dump(mode="json"),
                status="draft",
                review={},
            )
            after_revision = before_revision + 1
            origin.applied_revision = after_revision
            item.applied_revision = after_revision
            origin.candidates = [
                {**c, "state": "accepted"} if c.get("id") in set(candidate_ids) else c
                for c in (origin.candidates or [])
            ]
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
                    "candidate_ids": candidate_ids,
                },
            )
            return {"status": "applied", "applied": len(pending)}

    def list_applications(self, job_id: str, run_id: str, offset: int, limit: int) -> dict:
        """分页读取一次自动标注运行的草稿写入及补偿撤销历史。"""
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            repo.run(job_id, run_id)
            where = (Application.job_id == job_id, Application.run_id == run_id)
            total = domain.session.scalar(
                select(func.count()).select_from(Application).where(*where)
            ) or 0
            rows = list(
                domain.session.scalars(
                    select(Application)
                    .where(*where)
                    .order_by(Application.created_at.desc(), Application.id.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            sample_ids = list({row.sample_id for row in rows})
            file_names: dict[str, str] = {}
            if sample_ids:
                from backend.service.infrastructure.persistence.annotation_orm import (
                    AnnotationSampleRecord,
                )

                for sid, fname in domain.session.execute(
                    select(AnnotationSampleRecord.id, AnnotationSampleRecord.file_name).where(
                        AnnotationSampleRecord.job_id == job_id,
                        AnnotationSampleRecord.id.in_(sample_ids),
                    )
                ):
                    file_names[sid] = fname
            return {
                "items": [
                    {
                        **record_dict(row),
                        "file_name": file_names.get(row.sample_id, row.sample_id),
                    }
                    for row in rows
                ],
                "total": int(total),
                "offset": offset,
                "limit": limit,
            }

    def undo_application(
        self, job_id: str, run_id: str, application_id: str, body, actor: str
    ) -> dict:
        """以补偿修订撤销一次未经历后续人工改动的自动标注写入。"""
        receipt = "auto-undo:" + digest([run_id, application_id, body.request_id])[:40]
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
                    raise ResourceConflictError("该撤销请求身份已被使用")
                return previous["payload"]["result"]
            app = domain.session.get(Application, application_id)
            if app is None or app.job_id != job_id or app.run_id != run_id:
                raise ResourceNotFoundError("找不到对应的草稿写入记录")
            if app.mode not in {"manual_accept", "auto_write"}:
                raise InvalidRequestError("补偿记录不能再次撤销")
            if app.reverted_by_application_id is not None:
                raise ResourceConflictError("该草稿写入记录已被撤销")

            job = domain.job(job_id)
            self._check_job(job, run)
            sample = domain.sample(job_id, app.sample_id)
            if (
                sample["status"] not in {"unannotated", "draft", "returned"}
                or sample["draft"]["disposition"] != "normal"
            ):
                raise ResourceConflictError("样本已提交复核或已审核，不能自动撤销")

            item = repo.result(run, app.sample_id)
            origin = repo.candidate_result(run, item)
            expected_by_id = {
                str(c["object"]["id"]): c["object"]
                for c in (origin.candidates or [])
                if c.get("id") in set(app.candidate_ids or [])
            }
            current_objects = list(sample["draft"].get("objects") or [])
            current_by_id = {str(obj["id"]): obj for obj in current_objects}
            target_object_ids = [str(oid) for oid in (app.object_ids or [])]
            for oid in target_object_ids:
                current_obj = current_by_id.get(oid)
                expected_obj = expected_by_id.get(oid)
                if current_obj is None or expected_obj is None or current_obj != expected_obj:
                    raise ResourceConflictError(
                        "该次写入的对象已被人工修改或删除，请在编辑器中手动处理"
                    )

            remaining = [
                obj for obj in current_objects if str(obj["id"]) not in set(target_object_ids)
            ]
            new_draft = Draft(
                **{
                    **sample["draft"],
                    "objects": remaining,
                }
            )
            validate_draft(
                new_draft,
                job["task_type"],
                Rules.model_validate(job["rules"]),
                sample["width"],
                sample["height"],
            )
            before_revision = int(sample["revision"])
            after_revision = before_revision + 1
            next_status = "draft" if remaining else "unannotated"
            domain.cas_job(job_id, job["revision"])
            domain.update_sample(
                job_id,
                app.sample_id,
                before_revision,
                draft=new_draft.model_dump(mode="json"),
                status=next_status,
                review={},
            )
            undo_id = uuid4().hex
            app.reverted_by_application_id = undo_id
            domain.session.add(
                Application(
                    id=undo_id,
                    job_id=job_id,
                    run_id=run_id,
                    sample_id=app.sample_id,
                    mode="undo",
                    candidate_ids=list(app.candidate_ids or []),
                    object_ids=target_object_ids,
                    before_revision=before_revision,
                    after_revision=after_revision,
                    reverted_by_application_id=None,
                    actor=actor,
                    created_at=now(),
                )
            )
            result = {
                "undo_application_id": undo_id,
                "reverted_application_id": app.id,
                "sample_id": app.sample_id,
                "before_revision": before_revision,
                "after_revision": after_revision,
                "removed_objects": len(target_object_ids),
            }
            domain.event(
                job_id,
                "auto_annotation.application_undone",
                actor,
                {
                    "run_id": run_id,
                    "application_id": app.id,
                    "result": result,
                    "signature": signature,
                },
                receipt,
            )
            return result

    def compare_runs(
        self,
        job_id: str,
        run_id: str,
        other_run_id: str,
        offset: int,
        limit: int,
        *,
        iou_threshold: float = 0.5,
    ) -> dict:
        """对齐两次自动标注运行在共同样本上的候选、耗时与参考集量化指标，提供视觉 A/B 对比。"""
        if not (0.05 <= iou_threshold <= 0.99):
            raise InvalidRequestError("IoU 阈值必须在 0.05 至 0.99 之间")
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            job = domain.job(job_id)
            left_run = repo.run(job_id, run_id)
            right_run = repo.run(job_id, other_run_id)
            left_task, right_task = repo.task(left_run), repo.task(right_run)
            left_summary = response(
                left_run,
                left_task,
                repo.counts(left_run.id),
                extra=self._run_extra(repo, domain, job_id, left_run, job),
            )
            right_summary = response(
                right_run,
                right_task,
                repo.counts(right_run.id),
                extra=self._run_extra(repo, domain, job_id, right_run, job),
            )
            left_rows = {row.sample_id: row for row in repo.results(left_run.id)}
            right_rows = {row.sample_id: row for row in repo.results(right_run.id)}
            shared_ids = sorted(
                set(left_rows) & set(right_rows),
                key=lambda sid: (left_rows[sid].ordinal, sid),
            )
            left_shared_rows = [left_rows[sid] for sid in shared_ids]
            right_shared_rows = [right_rows[sid] for sid in shared_ids]
            left_metrics = evaluate_run_against_reference(
                job,
                self._collect_reference_samples(repo, domain, job_id, left_run, left_shared_rows),
                total_run_samples=len(shared_ids),
                iou_threshold=iou_threshold,
            )
            right_metrics = evaluate_run_against_reference(
                job,
                self._collect_reference_samples(repo, domain, job_id, right_run, right_shared_rows),
                total_run_samples=len(shared_ids),
                iou_threshold=iou_threshold,
            )
            page_ids = shared_ids[offset : offset + limit]
            items = []
            for sid in page_ids:
                left_ser = self._serialize_sample_row(
                    repo, domain, job_id, job, left_task, left_run, left_rows[sid]
                )
                right_ser = self._serialize_sample_row(
                    repo, domain, job_id, job, right_task, right_run, right_rows[sid]
                )
                items.append(
                    {
                        "sample_id": sid,
                        "file_name": left_ser["file_name"],
                        "ordinal": left_ser["ordinal"],
                        "width": left_ser["width"],
                        "height": left_ser["height"],
                        "left": {
                            "state": left_ser["state"],
                            "elapsed_ms": left_ser["elapsed_ms"],
                            "error": left_ser["error"],
                            "candidates": left_ser["candidates"],
                        },
                        "right": {
                            "state": right_ser["state"],
                            "elapsed_ms": right_ser["elapsed_ms"],
                            "error": right_ser["error"],
                            "candidates": right_ser["candidates"],
                        },
                    }
                )
            return {
                "left_run": left_summary,
                "right_run": right_summary,
                "left_metrics": left_metrics,
                "right_metrics": right_metrics,
                "items": items,
                "total": len(shared_ids),
                "offset": offset,
                "limit": limit,
            }

    def sample_pending_candidates(self, job_id: str, sample_id: str) -> dict:
        """读取单样本在近期自动标注运行中生成的候选，按来源分组并实时标记失效状态。"""
        with annotation_transaction(self.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            job = domain.job(job_id)
            sample = domain.sample(job_id, sample_id)
            recent_runs = repo.runs(job_id, 0, 20)
            seen_origins: set[tuple[str, str]] = set()
            groups: list[dict] = []
            for run in recent_runs:
                row = domain.session.get(Result, (run.id, sample_id))
                if row is None:
                    continue
                origin = repo.candidate_result(run, row)
                origin_key = (origin.run_id, origin.sample_id)
                if origin_key in seen_origins:
                    continue
                seen_origins.add(origin_key)
                if not origin.candidates:
                    continue
                stale = job["rules_revision"] != run.config["rules_revision"] or (
                    not self.current_sample(sample, origin, allow_owned_append=True)
                )
                candidates = [
                    {**item, "state": "stale"}
                    if stale and item.get("state") == "pending"
                    else item
                    for item in origin.candidates
                ]
                pending_count = sum(
                    1 for item in candidates if item.get("state") == "pending"
                )
                source = dict(run.config.get("source") or {})
                groups.append(
                    {
                        "run_id": origin.run_id,
                        "mode": run.mode,
                        "source_kind": source.get("kind") or "deployment",
                        "source_name": source.get("name") or run.id,
                        "created_at": run.created_at,
                        "stale": stale,
                        "pending_count": pending_count,
                        "candidates": candidates,
                    }
                )
            return {
                "sample_id": sample_id,
                "sample_revision": sample["revision"],
                "rules_revision": job["rules_revision"],
                "groups": groups,
            }

    @staticmethod
    def list_templates(
        factory, project_id: str, *, task_type: str | None = None, offset: int = 0, limit: int = 50
    ) -> dict:
        """查询项目内自动标注配置模板。"""
        with annotation_transaction(factory) as domain:
            conditions = [Template.project_id == project_id]
            if task_type:
                conditions.append(Template.task_type == task_type)
            total = domain.session.scalar(
                select(func.count()).select_from(Template).where(*conditions)
            ) or 0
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
