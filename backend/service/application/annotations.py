"""标注应用服务：权限在 API 边界，业务一致性在事务内。"""

from hashlib import sha256
import json
from uuid import uuid5, NAMESPACE_URL
from sqlalchemy.exc import IntegrityError
from backend.contracts.annotations import (
    ConvertToSemanticRequest,
    CreateJob,
    Draft,
    Rules,
    SaveDraft,
    Review,
    UpdateJob,
)
from backend.service.domain.annotations import validate_draft, validate_semantic_rules
from backend.service.domain.annotation_rules import rule_change, semantic_change
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    PermissionDeniedError,
    ServiceError,
)
from backend.service.application.tasks.task_service import (
    CreateTaskRequest,
    TaskQueueSubmission,
)
from backend.service.application.datasets.workspace_jobs import (
    DatasetWorkspaceJobs,
    WORKSPACE_QUEUE,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    AnnotationRepository,
    now,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationJobRecord,
)


def digest(value):
    """稳定 JSON 摘要用于配置和内容身份。"""
    return sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


class AnnotationService:
    """连接标注仓储与现有持久化任务系统。"""

    def __init__(self, factory, storage):
        self.factory = factory
        self.storage = storage
        self.jobs = DatasetWorkspaceJobs(factory, storage)

    def get(self, job_id):
        """读取作业与样本统计。"""
        with annotation_transaction(self.factory) as repo:
            job = repo.job(job_id)
            job["counts"] = repo.counts(job_id)
            if job["state"] == "preparing":
                job["preparation"] = repo.preparation(job_id, job["project_id"])
                if job["preparation"] and job["preparation"]["state"] in {
                    "failed",
                    "timed_out",
                    "cancelled",
                }:
                    job["state"] = "preparation_" + job["preparation"]["state"]
            return job

    def create(self, body: CreateJob, actor):
        """创建可重试的来源准备任务；耗时复制在 worker 执行。"""
        validate_semantic_rules(body.task_type, body.rules)
        if (
            body.source_kind == "dataset_version_snapshot"
            and body.expected_content_revision is None
        ):
            from backend.service.infrastructure.persistence.dataset_orm import (
                DatasetVersionRecord,
            )

            with self.factory.create_session() as session:
                source = session.get(DatasetVersionRecord, body.dataset_version_id)
                if source is None or source.project_id != body.project_id:
                    raise InvalidRequestError("来源版本不可用")
                body = body.model_copy(
                    update={
                        "expected_content_revision": source.metadata_json.get(
                            "content_revision", ""
                        )
                    }
                )
        job_id = (
            "ann-"
            + uuid5(
                NAMESPACE_URL, f"annotation:{body.project_id}:{body.request_id}"
            ).hex
        )
        spec = body.model_dump(mode="json")

        def register(unit):
            """作业和首次准备任务同时可见，避免未入队的孤立作业。"""
            repo = AnnotationRepository(unit.session)
            existing = repo.session.get(AnnotationJobRecord, job_id)
            if existing:
                if existing.source.get("request") != spec:
                    raise ResourceConflictError("该创建请求已经用于其他配置")
            else:
                repo.session.add(
                    AnnotationJobRecord(
                        id=job_id,
                        project_id=body.project_id,
                        name=body.name,
                        task_type=body.task_type,
                        state="preparing",
                        revision=1,
                        rules_revision=1,
                        rules=body.rules.model_dump(mode="json"),
                        source={"kind": body.source_kind, "request": spec},
                        created_by=actor,
                        created_at=now(),
                        updated_at=now(),
                    )
                )
                repo.session.flush()

        task = self.submit(
            job_id,
            "prepare",
            body.request_id,
            spec,
            actor,
            project_id=body.project_id,
            persist_submission=register,
        )
        return {"job_id": job_id, "task_id": task.task_id}

    def convert_to_semantic(self, job_id: str, body: ConvertToSemanticRequest, actor: str):
        """校验实例分割来源，登记衍生语义分割作业并提交异步栅格化任务。"""
        with annotation_transaction(self.factory) as repo:
            source_job = repo.job(job_id)
            self.require_available(source_job)
            if source_job["task_type"] != "segmentation":
                raise InvalidRequestError("仅实例分割作业支持显式转换为语义分割作业")
            if source_job["revision"] != body.expected_revision:
                raise ResourceConflictError("作业修订已变化，请刷新后重试")
            known_cat_ids = {c["id"] for c in source_job["rules"]["categories"]}
            if any(cid not in known_cat_ids for cid in body.category_priority):
                raise InvalidRequestError("类别优先级包含不存在的类别")

            if body.source_version_id:
                version = repo.version(job_id, body.source_version_id)
                raw_samples = version["snapshot"]["samples"]
            else:
                raw_samples = repo.all_samples(job_id)

            matched = [
                s for s in raw_samples if body.scope != "approved" or s.get("status") == "approved"
            ]
            if not matched:
                raise InvalidRequestError("当前选定范围内没有可转换的样本")

        target_rules = {
            "categories": source_job["rules"]["categories"],
            "keypoint_names": [],
            "skeleton": [],
            "instructions": source_job["rules"].get("instructions", ""),
        }
        validate_semantic_rules("semantic-segmentation", Rules.model_validate(target_rules))

        target_job_id = (
            "ann-"
            + uuid5(
                NAMESPACE_URL, f"annotation-convert-semantic:{job_id}:{body.request_id}"
            ).hex
        )
        spec = body.model_dump(mode="json")
        source_meta = {
            "kind": "instance_segmentation_conversion",
            "source_job_id": job_id,
            "source_job_name": source_job["name"],
            "source_version_id": body.source_version_id,
            "scope": body.scope,
            "category_priority": list(body.category_priority),
            "request": spec,
        }
        task_config = {
            "source_job_id": job_id,
            "source_version_id": body.source_version_id,
            "scope": body.scope,
            "category_priority": list(body.category_priority),
        }

        def register(unit):
            """目标语义作业和异步栅格化任务在同一事务可见，保证幂等身份唯一。"""
            repo = AnnotationRepository(unit.session)
            existing = repo.session.get(AnnotationJobRecord, target_job_id)
            if existing:
                if existing.source.get("request") != spec:
                    raise ResourceConflictError("该转换请求已经用于其他配置")
            else:
                repo.session.add(
                    AnnotationJobRecord(
                        id=target_job_id,
                        project_id=source_job["project_id"],
                        name=body.name,
                        task_type="semantic-segmentation",
                        state="preparing",
                        revision=1,
                        rules_revision=1,
                        rules=target_rules,
                        source=source_meta,
                        created_by=actor,
                        created_at=now(),
                        updated_at=now(),
                    )
                )
                repo.session.flush()

        task = self.submit(
            target_job_id,
            "convert_to_semantic",
            body.request_id,
            task_config,
            actor,
            project_id=source_job["project_id"],
            persist_submission=register,
        )
        return {"job_id": target_job_id, "task_id": task.task_id}

    def submit(
        self,
        job_id,
        operation,
        request_id,
        config,
        actor,
        *,
        project_id=None,
        persist_submission=None,
    ):
        """固定操作身份，复用已有 Outbox 和执行凭证。"""
        if project_id is None:
            project_id = self.get(job_id)["project_id"]
        task_id = self.task_id_for_operation(job_id, operation, request_id)
        request = CreateTaskRequest(
            task_id=task_id,
            project_id=project_id,
            task_kind="annotation-workspace",
            display_name={
                "prepare": "准备标注样本",
                "version": "保存标注版本",
                "restore": "恢复标注草稿",
                "publish": "生成数据集版本",
                "publication_preview": "检查标注发布范围",
                "auto_label": "自动标注",
                "handoff": "导出外部交接包",
                "convert_to_semantic": "实例转语义分割",
            }[operation],
            created_by=actor,
            task_spec={
                "job_id": job_id,
                "operation": operation,
                "config": config,
                "actor": actor,
            },
            queue_submission=TaskQueueSubmission(queue_name=WORKSPACE_QUEUE),
        )

        def register(unit):
            """同一作业串行登记写任务，检查和入队不可被另一恢复插入。"""
            if persist_submission is not None:
                persist_submission(unit)
            repo = AnnotationRepository(unit.session)
            repo.lock_job(job_id)
            if operation in {"publish", "publication_preview"} and config.get("expected_revision") != repo.job(job_id)["revision"]:
                raise ResourceConflictError("发布范围检查时作业已更新，请刷新后重试")
            if operation in {"prepare", "convert_to_semantic"} and repo.job(job_id)["state"] != "preparing":
                raise ResourceConflictError("样本已经准备完成，不能重新导入")
            if operation == "restore":
                blocked = repo.active_writers(job_id, project_id, excluding=task_id)
            else:
                blocked = repo.active_writers(
                    job_id,
                    project_id,
                    excluding=task_id,
                    operations={"restore", "prepare", "convert_to_semantic"}
                    if operation in {"prepare", "convert_to_semantic"}
                    else {"restore"},
                )
            if blocked:
                raise ResourceConflictError(
                    "正在写入、恢复或发布标注，请等待任务结束",
                    details={"task_ids": blocked},
                )

        try:
            return self.jobs.tasks.create_task(request, persist_submission=register)
        except (ServiceError, IntegrityError):
            # 唯一身份碰撞只返回完全相同的原请求，其他错误仍保留。
            with self.jobs.unit() as unit:
                existing = unit.tasks.get_task(task_id)
            if existing is None:
                raise
            if existing.task_spec != request.task_spec:
                raise ResourceConflictError("该请求身份已经用于其他配置")
            return existing

    @staticmethod
    def task_id_for_operation(job_id, operation, request_id):
        """从作业、操作、请求生成可提前关联的任务身份。"""
        return "task-" + uuid5(
            NAMESPACE_URL, f"annotation:{job_id}:{operation}:{request_id}"
        ).hex

    def update_job(self, job_id, body: UpdateJob, actor):
        """使用作业修订 CAS 更新作业名称并记录审计事件。"""
        with annotation_transaction(self.factory) as repo:
            repo.cas_job(job_id, body.expected_revision, name=body.name)
            repo.event(
                job_id,
                "job.updated",
                actor,
                {"name": body.name, "revision": body.expected_revision + 1},
            )
        return self.get(job_id)

    def delete_job(self, job_id, actor):
        """校验无在途后台任务后删除作业，不影响已物化数据集版本。"""
        with annotation_transaction(self.factory) as repo:
            deleted = repo.delete_job(job_id)
        prefix = f"projects/{deleted['project_id']}/annotations/{job_id}"
        delete_tree = getattr(self.storage, "delete_tree", None)
        if callable(delete_tree):
            try:
                delete_tree(prefix)
            except OSError:
                pass
        return {"deleted": True, "job_id": job_id}

    def save(self, job_id, sample_id, body: SaveDraft, actor, *, mask_content: bytes | None = None):
        """保存草稿并清除原审核；事务冲突不覆盖。"""
        with annotation_transaction(self.factory) as repo:
            job, sample = repo.job(job_id), repo.sample(job_id, sample_id)
            self.require_available(job)
            self.require_rules(job, body.expected_rules_revision)
            if sample["revision"] != body.expected_revision:
                raise ResourceConflictError("样本修订已变化")
            draft = body.draft
            if mask_content is not None or draft.semantic_mask is not None:
                if job["task_type"] != "semantic-segmentation":
                    raise InvalidRequestError("当前标注类型不接受语义掩膜")
                from backend.service.application.annotation_semantic_masks import (
                    checked_mask,
                    inspect_mask,
                    mask_key,
                )

                if mask_content is not None:
                    if draft.semantic_mask is not None:
                        raise InvalidRequestError("请提交掩膜文件或已有引用")
                    mask, _ = inspect_mask(mask_content, sample["width"], sample["height"])
                    draft = draft.model_copy(update={"semantic_mask": mask})
                elif draft.semantic_mask.model_dump(mode="json") != sample["draft"].get("semantic_mask"):
                    checked_mask(self.storage, sample, draft.semantic_mask)
            validate_draft(
                draft,
                job["task_type"],
                Rules.model_validate(job["rules"]),
                sample["width"],
                sample["height"],
            )
            if job["task_type"] == "segmentation" and draft.objects:
                from backend.service.application.annotation_instance_masks import instance_mask

                for obj in draft.objects:
                    instance_mask(obj, sample["width"], sample["height"])
            repo.cas_job(job_id, job["revision"])
            repo.update_sample(
                job_id,
                sample_id,
                body.expected_revision,
                draft=draft.model_dump(mode="json"),
                status="skipped" if draft.disposition == "skipped" else "draft",
                review={},
            )
            if mask_content is not None:
                self.storage.write_bytes_if_absent(mask_key(sample, mask.sha256), mask_content)
            repo.event(
                job_id,
                "draft.saved",
                actor,
                {"sample_id": sample_id, "revision": body.expected_revision + 1},
            )
        with annotation_transaction(self.factory) as repo:
            return repo.sample(job_id, sample_id)

    def review(self, job_id, sample_id, body: Review, actor):
        """提交、通过与退回分别审计，审核界面不修改几何。"""
        with annotation_transaction(self.factory) as repo:
            job, sample = repo.job(job_id), repo.sample(job_id, sample_id)
            self.require_available(job)
            self.require_rules(job, body.expected_rules_revision)
            if body.action == "submit":
                if sample["status"] not in {"draft", "returned"}:
                    raise InvalidRequestError("仅已保存草稿或退回样本可提交复核")
                validate_draft(
                    Draft.model_validate(sample["draft"]),
                    job["task_type"],
                    Rules.model_validate(job["rules"]),
                    sample["width"],
                    sample["height"],
                    complete=True,
                )
                status = "pending_review"
            else:
                if sample["status"] != "pending_review":
                    raise ResourceConflictError("样本不再处于待复核状态")
                if body.action == "return" and not body.reason:
                    raise InvalidRequestError("退回需要填写原因")
                status = "approved" if body.action == "approve" else "returned"
            repo.cas_job(job_id, job["revision"])
            review = {
                "actor": actor,
                "action": body.action,
                "revision": body.expected_revision,
                "rules_revision": job["rules_revision"],
                "reason": body.reason,
                "at": now(),
            }
            repo.update_sample(
                job_id, sample_id, body.expected_revision, status=status, review=review
            )
            repo.event(
                job_id,
                "review." + body.action,
                actor,
                {"sample_id": sample_id, **review},
            )
        with annotation_transaction(self.factory) as repo:
            return repo.sample(job_id, sample_id)

    def rules(
        self, job_id, body, actor, *, preview=False, can_manage=True, can_write=True
    ):
        """规则预览与变更；展示色不影响语义审核。"""
        with annotation_transaction(self.factory) as repo:
            job = repo.job(job_id)
            self.require_available(job)
            validate_semantic_rules(job["task_type"], body.rules)
            new_rules = body.rules.model_dump(mode="json")
            if job["task_type"] == "pose" and not body.rules.keypoint_names:
                raise InvalidRequestError("关键点作业必须保留固定点序")

            change = rule_change(job["rules"], new_rules)
            changed = semantic_change(change)
            if (changed and not can_manage) or (
                not changed and not (can_write or can_manage)
            ):
                raise PermissionDeniedError(
                    "语义规则变更需要管理权限，展示调整需要写权限"
                )
            affected = (
                repo.rule_impact(job_id, job["task_type"], change) if changed else []
            )
            count = len(affected)
            if preview:
                return {
                    "affected_samples": count,
                    "requires_confirmation": changed,
                    "revision": job["revision"],
                    "change": change,
                }
            signature = digest(body.model_dump(mode="json"))
            receipt = repo.receipt(job_id, body.request_id)
            if receipt:
                if receipt["payload"].get("signature") != signature:
                    raise ResourceConflictError("请求身份与原操作不一致")
                return job
            if changed and not body.confirm_invalidation:
                raise ResourceConflictError(
                    "规则变化需要确认重新复核范围", details={"affected_samples": count}
                )
            old_ids = {c["id"] for c in job["rules"]["categories"]}
            if not old_ids.issubset({c.id for c in body.rules.categories}):
                raise InvalidRequestError(
                    "已有类别不能直接删除，请先禁用并处理关联对象"
                )
            repo.cas_job(
                job_id,
                body.expected_revision,
                rules=new_rules,
                rules_revision=job["rules_revision"] + (1 if changed else 0),
            )
            repo.invalidate_samples(job_id, affected)
            if changed:
                self._mark_auto_candidates_stale(repo.session, job_id)
            repo.event(
                job_id,
                "rules.updated",
                actor,
                {"signature": signature, "affected_samples": count, "change": change},
                body.request_id,
            )
        return self.get(job_id)

    @staticmethod
    def _mark_auto_candidates_stale(session, job_id: str) -> None:
        """规则语义变更后，同步将该作业下未处理的自动标注候选标记为 stale。"""
        from sqlalchemy import select
        from backend.service.infrastructure.persistence.annotation_orm import (
            AutoAnnotationRunRecord,
            AutoAnnotationSampleRecord,
        )

        run_ids = list(
            session.scalars(
                select(AutoAnnotationRunRecord.id).where(
                    AutoAnnotationRunRecord.job_id == job_id
                )
            )
        )
        if not run_ids:
            return
        sample_rows = session.scalars(
            select(AutoAnnotationSampleRecord).where(
                AutoAnnotationSampleRecord.run_id.in_(run_ids)
            )
        )
        for row in sample_rows:
            if not row.candidates:
                continue
            if any(item.get("state") == "pending" for item in row.candidates):
                row.candidates = [
                    {**item, "state": "stale"} if item.get("state") == "pending" else item
                    for item in row.candidates
                ]

    def batch_review(self, job_id, body, actor, *, preview=False):
        """资格预览和提交使用相同修订检查，整批原子写入并审计。"""
        with annotation_transaction(self.factory) as repo:
            job = repo.job(job_id)
            self.require_available(job)
            signature = digest(body.model_dump(mode="json"))
            receipt = repo.receipt(job_id, body.request_id)
            if receipt and not preview:
                if receipt["payload"].get("signature") != signature:
                    raise ResourceConflictError("该请求身份已经用于其他复核配置")
                return receipt["payload"]["result"]
            self.require_rules(job, body.expected_rules_revision)
            eligible, rejected = [], []
            for target in body.samples:
                sample = repo.sample(job_id, target.sample_id)
                states = (
                    {"draft", "returned"}
                    if body.action == "submit"
                    else {"pending_review"}
                )
                reason = None
                if (
                    sample["revision"] != target.expected_revision
                    or sample["status"] not in states
                ):
                    reason = "修订变化或状态不符合当前操作"
                elif body.action == "submit":
                    try:
                        validate_draft(
                            Draft.model_validate(sample["draft"]),
                            job["task_type"],
                            Rules.model_validate(job["rules"]),
                            sample["width"],
                            sample["height"],
                            complete=True,
                        )
                    except InvalidRequestError as exc:
                        reason = str(exc)
                if reason:
                    rejected.append(
                        {
                            "sample_id": target.sample_id,
                            "reason": reason,
                        }
                    )
                else:
                    eligible.append(sample)
            result = {
                "eligible": len(eligible),
                "rejected": rejected,
                "total": len(body.samples),
            }
            if preview:
                return result
            if rejected:
                raise ResourceConflictError(
                    "部分样本不再符合复核条件，请重新选择", details=result
                )
            repo.cas_job(job_id, job["revision"])
            for sample in eligible:
                review = {
                    "actor": actor,
                    "action": body.action,
                    "revision": sample["revision"],
                    "rules_revision": job["rules_revision"],
                    "reason": body.reason,
                    "at": now(),
                }
                repo.update_sample(
                    job_id,
                    sample["id"],
                    sample["revision"],
                    status={
                        "submit": "pending_review",
                        "approve": "approved",
                        "return": "returned",
                    }[body.action],
                    review=review,
                )
                repo.event(
                    job_id,
                    "review." + body.action,
                    actor,
                    {"sample_id": sample["id"], **review},
                )
            repo.event(
                job_id,
                "review.batch",
                actor,
                {"signature": signature, "result": result},
                body.request_id,
            )
            return result

    @staticmethod
    def require_available(job):
        """准备未完成时禁止编辑。"""
        if job["state"] != "available":
            raise ResourceConflictError("标注样本尚未准备完成")

    @staticmethod
    def require_rules(job, expected):
        """旧规则下的操作必须重新确认。"""
        if job["rules_revision"] != expected:
            raise ResourceConflictError("类别与规则已变化，请刷新")
