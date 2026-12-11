"""标注仓储：跨数据库 CAS、分页与原子审计。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import case, func, select, update

from backend.contracts.annotations import Draft
from backend.service.application.errors import (
    ResourceConflictError,
    ResourceNotFoundError,
)
from backend.service.domain.annotations import resolve_sample_status
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationEventRecord as Event,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationJobRecord as Job,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationSampleRecord as Sample,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationVersionRecord as Version,
)


def now():
    """使用 UTC ISO 时间。"""
    return datetime.now(UTC).isoformat()


def record_dict(record):
    """返回脱离 Session 的字段副本。"""
    return {
        column.name: getattr(record, column.name) for column in record.__table__.columns
    }


class AnnotationRepository:
    """一个仓储实例绑定一个事务。"""

    def __init__(self, session):
        self.session = session

    def job(self, job_id):
        """读取作业，不存在统一 404。"""
        row = self.session.get(Job, job_id)
        if row is None:
            raise ResourceNotFoundError("找不到标注作业")
        return record_dict(row)

    def list_jobs(self, project_id, q="", offset=0, limit=20, *, task_type=None, state=None):
        """先按项目、名称、类型及最近准备结果筛选，再分页。"""
        from backend.service.infrastructure.persistence.task_orm import (
            TaskRecordEntity as Task,
        )

        preparation_state = (
            select(Task.state)
            .where(Task.project_id == Job.project_id, Task.task_kind == "annotation-workspace",
                   Task.task_spec_json["job_id"].as_string() == Job.id,
                   Task.task_spec_json["operation"].as_string().in_(("prepare", "convert_to_semantic")))
            .order_by(Task.created_at.desc(), Task.task_id.desc())
            .limit(1).correlate(Job).scalar_subquery()
        )
        displayed_state = case((Job.state != "preparing", Job.state), else_=case(
            {"failed": "preparation_failed", "cancelled": "preparation_cancelled",
             "timed_out": "preparation_timed_out"}, value=preparation_state, else_="preparing"
        ))
        conditions = [Job.project_id == project_id]
        if task_type:
            conditions.append(Job.task_type == task_type)
        if state:
            conditions.append(displayed_state == state)
        if q:
            conditions.append(Job.name.contains(q, autoescape=True))
        total = self.session.scalar(
            select(func.count()).select_from(Job).where(*conditions)
        )
        rows = self.session.execute(
            select(Job, displayed_state)
            .where(*conditions)
            .order_by(Job.updated_at.desc(), Job.id)
            .offset(offset)
            .limit(limit)
        ).all()
        items = []
        counts = {}
        negatives = {}
        if rows:
            negative = case(((Sample.status == "annotated") &
                             (Sample.draft["disposition"].as_string() == "negative"), 1), else_=0)
            for job_id, status, count, negative_count in self.session.execute(
                select(Sample.job_id, Sample.status, func.count(), func.sum(negative))
                .where(Sample.job_id.in_([row.id for row, _ in rows]))
                .group_by(Sample.job_id, Sample.status)
            ):
                counts.setdefault(job_id, {})[status] = count
                if status == "annotated":
                    negatives[job_id] = int(negative_count)
        preparing_ids = [row.id for row, _ in rows if row.state == "preparing"]
        preparations = {}
        if preparing_ids:
            task_job = Task.task_spec_json["job_id"].as_string()
            ranked = select(
                task_job.label("job_id"), Task.task_id, Task.state,
                Task.progress_json, Task.error_message,
                func.row_number().over(partition_by=task_job,
                    order_by=(Task.created_at.desc(), Task.task_id.desc())).label("position"),
            ).where(Task.project_id == project_id, Task.task_kind == "annotation-workspace",
                    task_job.in_(preparing_ids),
                    Task.task_spec_json["operation"].as_string().in_(("prepare", "convert_to_semantic"))).subquery()
            for task in self.session.execute(select(ranked).where(ranked.c.position == 1)):
                preparations[task.job_id] = {"task_id": task.task_id, "state": task.state,
                    "progress": task.progress_json or {}, "error": task.error_message}
        for row, current_state in rows:
            item = record_dict(row)
            item.update(state=current_state, counts=counts.get(row.id, {}),
                        annotated_negative_count=negatives.get(row.id, 0))
            if row.id in preparations:
                item["preparation"] = preparations[row.id]
            items.append(item)
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def counts(self, job_id):
        """互斥状态计数不混入运行进度。"""
        return dict(
            self.session.execute(
                select(Sample.status, func.count())
                .where(Sample.job_id == job_id)
                .group_by(Sample.status)
            ).all()
        )

    def samples(
        self,
        job_id,
        status="",
        offset=0,
        limit=40,
        *,
        q="",
        sort="ordinal_asc",
        annotation_source="",
    ):
        """样本按稳定顺序分页；支持状态、来源、文件名筛选与排序切换。"""
        where = [Sample.job_id == job_id]
        if status:
            where.append(Sample.status == status)
        if annotation_source:
            where.append(Sample.annotation_source == annotation_source)
        if q:
            where.append(Sample.file_name.contains(q, autoescape=True))
        order_map = {
            "ordinal_asc": (Sample.ordinal.asc(),),
            "ordinal_desc": (Sample.ordinal.desc(),),
            "name_asc": (Sample.file_name.asc(), Sample.ordinal.asc()),
            "name_desc": (Sample.file_name.desc(), Sample.ordinal.asc()),
            "status": (Sample.status.asc(), Sample.ordinal.asc()),
        }
        order_by = order_map.get(sort, (Sample.ordinal.asc(),))
        total = self.session.scalar(
            select(func.count()).select_from(Sample).where(*where)
        )
        rows = self.session.scalars(
            select(Sample)
            .where(*where)
            .order_by(*order_by)
            .offset(offset)
            .limit(limit)
        )
        return {
            "items": [record_dict(r) for r in rows],
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    def all_samples(self, job_id):
        """按顺序读取作业下全部样本，用于只读质量检查与整批导出/转换。"""
        rows = self.session.scalars(
            select(Sample)
            .where(Sample.job_id == job_id)
            .order_by(Sample.ordinal.asc())
            .execution_options(yield_per=500)
        )
        return [record_dict(r) for r in rows]

    def publication_sample_index(self, job_id):
        """按原始样本顺序读取发布划分需要的身份和文件名，避免装载所有草稿。"""
        rows = self.session.execute(
            select(Sample.id, Sample.file_name, Sample.split)
            .where(Sample.job_id == job_id, Sample.status == "annotated")
            .order_by(Sample.ordinal)
        ).mappings()
        return {row["id"]: dict(row) for row in rows}

    def publication_sample_records(self, job_id, ids):
        """只装载当前预览页命中的已标注样本。"""
        rows = self.session.scalars(select(Sample).where(Sample.job_id == job_id, Sample.id.in_(ids)))
        return {row.id: row for row in rows}

    def sample(self, job_id, sample_id):
        """联合身份防止跨作业样本访问。"""
        row = self.session.get(Sample, (job_id, sample_id))
        if row is None:
            raise ResourceNotFoundError("找不到标注样本")
        return record_dict(row)

    def rule_impact(self, job_id, task_type, change):
        """流式读取必要字段，计算精确影响；不依赖数据库 JSON 方言。"""
        from backend.service.domain.annotation_rules import sample_affected

        rows = self.session.execute(
            select(Sample.id, Sample.draft, Sample.revision)
            .where(Sample.job_id == job_id)
            .execution_options(yield_per=500)
        )
        return [
            (sample_id, revision, draft)
            for sample_id, draft, revision in rows
            if sample_affected(draft, task_type, change)
        ]

    def invalidate_samples(self, job_id, task_type, affected):
        """规则语义变化后重算受影响样本的三态状态。"""
        for sample_id, revision, raw_draft in affected:
            status = resolve_sample_status(Draft.model_validate(raw_draft or {}), task_type)
            self.update_sample(
                job_id,
                sample_id,
                revision,
                status=status,
                annotation_source="none" if status != "annotated" else Sample.annotation_source,
            )

    def cas_job(self, job_id, revision, **changes):
        """所有内容变更先锁定同一聚合修订，防止版本读取撕裂。"""
        result = self.session.execute(
            update(Job)
            .where(Job.id == job_id, Job.revision == revision)
            .values(revision=revision + 1, updated_at=now(), **changes)
        )
        if result.rowcount != 1:
            raise ResourceConflictError("作业已更新，请刷新后重试")

    def lock_job(self, job_id):
        """无内容修改的行锁同时兼容 SQLite 写锁和服务端数据库行锁。"""
        self.session.execute(
            update(Job).where(Job.id == job_id).values(revision=Job.revision)
        )
        self.job(job_id)

    def delete_job(self, job_id):
        """锁定并检查无运行中任务后清理作业及其下属子记录。"""
        from sqlalchemy import delete

        from backend.service.infrastructure.persistence.annotation_orm import (
            AutoAnnotationApplicationRecord as AutoApp,
        )
        from backend.service.infrastructure.persistence.annotation_orm import (
            AutoAnnotationRunRecord as AutoRun,
        )
        from backend.service.infrastructure.persistence.annotation_orm import (
            AutoAnnotationSampleRecord as AutoSample,
        )

        self.lock_job(job_id)
        job = self.job(job_id)
        blocked = self.active_writers(
            job_id,
            job["project_id"],
            operations={
                "prepare",
                "append_samples",
                "version",
                "restore",
                "publish",
                "publish_job",
                "publication_preview",
                "auto",
                "auto_label",
            },
        )
        if blocked:
            raise ResourceConflictError(
                "当前作业有进行中的任务，请先取消或等待完成后再删除",
                details={"task_ids": blocked},
            )
        self.session.execute(delete(AutoApp).where(AutoApp.job_id == job_id))
        run_ids = list(self.session.scalars(select(AutoRun.id).where(AutoRun.job_id == job_id)))
        if run_ids:
            self.session.execute(delete(AutoSample).where(AutoSample.run_id.in_(run_ids)))
            self.session.execute(delete(AutoRun).where(AutoRun.id.in_(run_ids)))
        self.session.execute(delete(Event).where(Event.job_id == job_id))
        self.session.execute(delete(Version).where(Version.job_id == job_id))
        self.session.execute(delete(Sample).where(Sample.job_id == job_id))
        self.session.execute(delete(Job).where(Job.id == job_id))
        return job

    def update_sample(self, job_id, sample_id, revision, **changes):
        """CAS 与作业、审计处于同一事务。"""
        result = self.session.execute(
            update(Sample)
            .where(
                Sample.job_id == job_id,
                Sample.id == sample_id,
                Sample.revision == revision,
            )
            .values(revision=revision + 1, **changes)
        )
        if result.rowcount != 1:
            raise ResourceConflictError("样本已被修改，请比较当前修订后重试")

    def receipt(self, job_id, request_id):
        """查找原子提交的幂等回执。"""
        row = self.session.scalar(
            select(Event).where(Event.job_id == job_id, Event.request_id == request_id)
        )
        return record_dict(row) if row else None

    def event(self, job_id, action, actor, payload, request_id=None):
        """写入审计，调用方不得单独提交。"""
        self.session.add(
            Event(
                id=uuid4().hex,
                job_id=job_id,
                request_id=request_id or uuid4().hex,
                action=action,
                actor=actor,
                created_at=now(),
                payload=payload,
            )
        )

    def events(self, job_id, offset=0, limit=40):
        """记录按时间倒序分页。"""
        rows = self.session.scalars(
            select(Event)
            .where(Event.job_id == job_id)
            .order_by(Event.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return [record_dict(r) for r in rows]

    @staticmethod
    def version_conditions(job_id, q):
        """复用列表和计数的作业与说明筛选。"""
        conditions = [Version.job_id == job_id]
        if q:
            conditions.append(Version.description.icontains(q, autoescape=True))
        return conditions

    def version_count(self, job_id, q=""):
        """计算筛选后版本数，不读取快照。"""
        return self.session.scalar(
            select(func.count()).select_from(Version).where(*self.version_conditions(job_id, q))
        )

    def versions(self, job_id, q="", offset=0, limit=None):
        """读取按编号倒序的版本元信息与预计算统计。"""
        stmt = select(
            Version.id,
            Version.number,
            Version.description,
            Version.created_by,
            Version.created_at,
            Version.digest,
            Version.summary,
        ).where(*self.version_conditions(job_id, q)).order_by(Version.number.desc())
        if offset or limit is not None:
            stmt = stmt.offset(offset).limit(limit)
        return [dict(row) for row in self.session.execute(stmt).mappings()]

    def require_version(self, job_id, version_id):
        """只查询身份，用于无需读取快照的子资源和任务登记。"""
        if self.session.scalar(select(Version.id).where(Version.job_id == job_id, Version.id == version_id)) is None:
            raise ResourceNotFoundError("找不到标注版本")

    def version(self, job_id, version_id):
        """读取当前作业的完整冻结内容。"""
        row = self.session.scalar(
            select(Version).where(Version.job_id == job_id, Version.id == version_id)
        )
        if row is None:
            raise ResourceNotFoundError("找不到标注版本")
        return record_dict(row)

    def version_publications(self, job_id, project_id, version_ids, *, latest_only=False):
        """按版本读取成功发布引用；名单只取最近一条，详情保留发布审计。"""
        from backend.service.infrastructure.persistence.dataset_orm import (
            DatasetRecord,
        )
        from backend.service.infrastructure.persistence.dataset_orm import (
            DatasetVersionRecord as DatasetVersion,
        )

        version_id = Event.payload["version_id"].as_string()
        sort = (Event.created_at.desc(), Event.id.desc())
        stmt = select(
            version_id.label("version_id"),
            Event.payload["dataset_id"].as_string().label("dataset_id"),
            Event.payload["dataset_version_id"].as_string().label("dataset_version_id"),
            Event.id.label("event_id"),
            Event.created_at,
            Event.actor.label("created_by"),
        ).where(Event.job_id == job_id, Event.action == "version.published")
        if version_ids is not None:
            stmt = stmt.where(version_id.in_(version_ids))
        if latest_only:
            stmt = stmt.add_columns(func.row_number().over(partition_by=version_id, order_by=sort).label("rank"))
        else:
            stmt = stmt.add_columns(Event.payload)
        events = stmt.subquery()
        query = (
            select(events, DatasetRecord.display_name.label("dataset_name"), DatasetVersion.version_number)
            .select_from(events)
            .outerjoin(DatasetVersion, (DatasetVersion.dataset_version_id == events.c.dataset_version_id)
                       & (DatasetVersion.dataset_id == events.c.dataset_id)
                       & (DatasetVersion.project_id == project_id))
            .outerjoin(DatasetRecord, (DatasetRecord.dataset_id == events.c.dataset_id)
                       & (DatasetRecord.project_id == project_id))
            .order_by(events.c.created_at.desc(), events.c.event_id.desc())
        )
        if latest_only:
            query = query.where(events.c.rank == 1)
        return [
            {
                **(row.get("payload") or {}),
                "version_id": row["version_id"],
                "dataset_id": row["dataset_id"],
                "dataset_version_id": row["dataset_version_id"],
                "created_at": row["created_at"],
                "created_by": row["created_by"],
                "dataset_name": row["dataset_name"],
                "version_number": row["version_number"],
            }
            for row in self.session.execute(query).mappings()
        ]

    def active_writers(self, job_id, project_id, excluding=None, operations=None):
        """不使用数据库 JSON 方言，检查当前项目的在途标注写任务。"""
        from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity

        rows = self.session.execute(
            select(TaskRecordEntity.task_id, TaskRecordEntity.task_spec_json)
            .where(
                TaskRecordEntity.project_id == project_id,
                TaskRecordEntity.task_kind == "annotation-workspace",
                TaskRecordEntity.state.in_(("queued", "running", "paused")),
            )
            .with_for_update()
        ).all()
        return [
            task_id
            for task_id, spec in rows
            if task_id != excluding
            and spec.get("job_id") == job_id
            and spec.get("operation") in (operations or {"publish", "auto", "restore"})
        ]

    def preparation(self, job_id, project_id):
        """返回最近一次准备任务，故障状态以任务终态为准。"""
        from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity

        rows = self.session.scalars(
            select(TaskRecordEntity)
            .where(
                TaskRecordEntity.project_id == project_id,
                TaskRecordEntity.task_kind == "annotation-workspace",
            )
            .order_by(
                TaskRecordEntity.created_at.desc(), TaskRecordEntity.task_id.desc()
            )
        )
        for row in rows:
            if (
                row.task_spec_json.get("job_id") == job_id
                and row.task_spec_json.get("operation") in {"prepare", "convert_to_semantic"}
            ):
                return {
                    "task_id": row.task_id,
                    "state": row.state,
                    "error": row.error_message,
                    "progress": row.progress_json,
                }
        return None


@contextmanager
def annotation_transaction(factory):
    """事务内完成写入和审计，任何异常统一回滚。"""
    with factory.create_session() as session, session.begin():
        yield AnnotationRepository(session)
