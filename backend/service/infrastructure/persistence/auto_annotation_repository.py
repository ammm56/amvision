"""自动标注运行、固定样本和候选的仓储操作。"""

from sqlalchemy import func, select

from backend.service.application.errors import ResourceNotFoundError
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationSampleRecord as Sample,
    AutoAnnotationRunRecord as Run,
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
        """读取轻量固定输入；显式范围内的样本仍必须符合处理规则。"""
        query = select(
            Sample.id, Sample.ordinal, Sample.image_digest, Sample.revision
        ).where(Sample.job_id == job_id)
        if selected:
            query = query.where(Sample.id.in_(selected))
        if unannotated_only:
            query = query.where(Sample.status == "unannotated")
        else:
            query = query.where(Sample.status.in_(("unannotated", "draft", "returned")))
            query = query.where(Sample.draft["disposition"].as_string() == "normal")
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
        """汇总零候选样本数与待审/已接受/已拒绝/已失效候选数量。"""
        zero_candidates = 0
        candidate_counts = {
            "total": 0,
            "pending": 0,
            "accepted": 0,
            "rejected": 0,
            "stale": 0,
        }
        rows = self.results(run.id)
        if not rows:
            return zero_candidates, candidate_counts
        sample_rows = {
            row.id: row
            for row in self.session.scalars(
                select(Sample).where(
                    Sample.job_id == run.job_id,
                    Sample.id.in_([item.sample_id for item in rows]),
                )
            )
        }
        for row in rows:
            origin = self.candidate_result(run, row)
            items = origin.candidates or []
            if row.state == "succeeded" and not items:
                zero_candidates += 1
            sample = sample_rows.get(row.sample_id)
            expected_rev = (
                origin.applied_revision
                if origin.applied_revision is not None
                else origin.draft_revision
            )
            stale = stale_job_rules or (
                sample is None
                or sample.image_digest != origin.image_digest
                or sample.revision != expected_rev
            )
            for item in items:
                candidate_counts["total"] += 1
                state = "stale" if (stale and item.get("state") == "pending") else item.get("state", "pending")
                if state in candidate_counts:
                    candidate_counts[state] += 1
        return zero_candidates, candidate_counts
