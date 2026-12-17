"""自动标注运行、固定样本和候选的仓储操作。"""

from sqlalchemy import func, select

from backend.service.application.errors import ResourceNotFoundError
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationSampleRecord as Sample,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationRunRecord as Run,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationSampleRecord as Result,
)
from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity as Task


class AutoAnnotationRepository:
    """同一事务内读取运行、样本结果及其 Task 状态。"""

    def __init__(self, session):
        """仓储与当前 Unit of Work 的 Session 绑定。"""
        self.session = session

    def run(self, job_id, run_id):
        """通过作业身份约束运行读取。"""
        run = self.session.get(Run, run_id)
        if run is None or run.job_id != job_id:
            raise ResourceNotFoundError("找不到自动标注运行")
        return run

    def task(self, run):
        """读取运行对应的 Task 行，不加载事件历史。"""
        task = self.session.get(Task, run.task_id)
        if task is None:
            raise ResourceNotFoundError("找不到自动标注任务")
        return task

    def runs(self, job_id, offset, limit):
        """按创建时间分页读取作业内的运行。"""
        return list(
            self.session.scalars(
                select(Run)
                .where(Run.job_id == job_id)
                .order_by(Run.created_at.desc(), Run.id)
                .offset(offset)
                .limit(limit)
            )
        )

    def results(self, run_id, *, states=None, offset=0, limit=None):
        """按稳定样本次序读取结果，支持状态筛选和分页。"""
        query = select(Result).where(Result.run_id == run_id)
        if states is not None:
            query = query.where(Result.state.in_(states))
        return list(
            self.session.scalars(
                query.order_by(Result.ordinal, Result.sample_id)
                .offset(offset)
                .limit(limit)
            )
        )

    def scope(self, job_id, *, selected, unannotated_only, limit):
        """读取轻量固定输入；仅未标注或允许覆盖全部非跳过样本。"""
        query = select(
            Sample.id, Sample.ordinal, Sample.image_digest, Sample.revision
        ).where(Sample.job_id == job_id)
        if selected:
            rows = self.session.execute(
                query.add_columns(Sample.status).where(Sample.id.in_(selected)).order_by(Sample.ordinal).limit(limit)
            ).all()
            if len(rows) != len(selected):
                return []
            eligible = {"unannotated"} if unannotated_only else {"unannotated", "annotated"}
            return [row for row in rows if row.status in eligible]
        if unannotated_only:
            query = query.where(Sample.status == "unannotated")
        else:
            query = query.where(Sample.status != "skipped")
        return self.session.execute(query.order_by(Sample.ordinal).limit(limit)).all()

    def result(self, run, sample_id):
        """找不到运行内的固定样本统一返回 404。"""
        item = self.session.get(Result, (run.id, sample_id))
        if item is None:
            raise ResourceNotFoundError("找不到本次运行的样本")
        return item

    def candidate_result(self, run, item):
        """使用试跑候选的原始记录，保证候选身份和决策共享。"""
        if item.result_run_id is None:
            return item
        origin = self.run(run.job_id, item.result_run_id)
        return self.result(origin, item.sample_id)

    def counts(self, run_id):
        """按样本状态计数，候选数量不混入样本进度。"""
        return dict(
            self.session.execute(
                select(Result.state, func.count())
                .where(Result.run_id == run_id)
                .group_by(Result.state)
            ).all()
        )

    def candidate_summary(self, run, *, stale_job_rules: bool = False):
        """汇总零结果样本数、已写入对象总数及撤销状态。"""
        zero_candidates = 0
        applied_objects = 0
        applied_samples = 0
        rows = self.results(run.id)
        if not rows:
            return zero_candidates, {
                "applied_samples": 0,
                "applied_objects": 0,
            }
        for row in rows:
            origin = self.candidate_result(run, row)
            items = origin.candidates or []
            if row.state == "succeeded" and not items:
                zero_candidates += 1
            if row.applied_revision is not None:
                applied_samples += 1
                applied_objects += sum(
                    1
                    for candidate in items
                    if isinstance(candidate, dict) and candidate.get("object") is not None
                )
        return zero_candidates, {
            "applied_samples": applied_samples,
            "applied_objects": applied_objects,
        }
