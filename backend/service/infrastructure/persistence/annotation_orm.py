"""标注作业、独立样本、不可变版本和操作记录。"""

from sqlalchemy import (
    JSON,
    BigInteger,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.service.infrastructure.persistence.base import Base


class AnnotationImageBatchRecord(Base):
    """受管原始图片包。摘要固定上传内容，验证状态由成功准备的 worker 推进。"""

    __tablename__ = "annotation_image_batches"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    file_name: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32))
    sample_count: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))


class AnnotationJobRecord(Base):
    """作业聚合根；revision 串行化所有内容变更。"""

    __tablename__ = "annotation_jobs"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(255))
    task_type: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(32), default="preparing")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    rules_revision: Mapped[int] = mapped_column(Integer, default=1)
    rules: Mapped[dict] = mapped_column(JSON)
    source: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[str] = mapped_column(String(64))


class AnnotationSampleRecord(Base):
    """草稿和源内容分开；图片指向独立受管文件。"""

    __tablename__ = "annotation_samples"
    __table_args__ = (Index("ix_annotation_sample_job_status", "job_id", "status"),)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("annotation_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    file_name: Mapped[str] = mapped_column(String(512))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    image_key: Mapped[str] = mapped_column(String(1024))
    image_digest: Mapped[str] = mapped_column(String(64))
    split: Mapped[str] = mapped_column(String(32))
    source: Mapped[dict] = mapped_column(JSON)
    draft: Mapped[dict] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="unannotated")
    annotation_source: Mapped[str] = mapped_column(String(16), default="none")


class AnnotationVersionRecord(Base):
    """不可变版本快照；序号唯一，恢复不改历史。"""

    __tablename__ = "annotation_versions"
    __table_args__ = (
        UniqueConstraint("job_id", "number", name="uq_annotation_version_number"),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("annotation_jobs.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(2000))
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    digest: Mapped[str] = mapped_column(String(64))
    # 与快照同时提交。允许迁移中断时保留尚未回填的 SQL NULL。
    summary: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class AnnotationEventRecord(Base):
    """操作审计和幂等回执共用事务。"""

    __tablename__ = "annotation_events"
    __table_args__ = (
        UniqueConstraint("job_id", "request_id", name="uq_annotation_event_request"),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("annotation_jobs.id", ondelete="CASCADE"), index=True
    )
    request_id: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)


class AutoAnnotationRunRecord(Base):
    """自动标注请求、固定来源配置及关联任务。"""

    __tablename__ = "auto_annotation_runs"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("annotation_jobs.id", ondelete="CASCADE"), index=True
    )
    task_id: Mapped[str] = mapped_column(String(128), unique=True)
    mode: Mapped[str] = mapped_column(String(16))
    parent_id: Mapped[str | None] = mapped_column(String(128))
    request_digest: Mapped[str] = mapped_column(String(64))
    config_digest: Mapped[str] = mapped_column(String(64))
    config: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))


class AutoAnnotationSampleRecord(Base):
    """每张图的输入修订、结果与候选；成功结果可由后续运行引用。"""

    __tablename__ = "auto_annotation_samples"
    __table_args__ = (Index("ix_auto_annotation_sample_run_state", "run_id", "state"),)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("auto_annotation_runs.id", ondelete="CASCADE"), primary_key=True
    )
    sample_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    image_digest: Mapped[str] = mapped_column(String(64))
    draft_revision: Mapped[int] = mapped_column(Integer)
    applied_revision: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(String(1024))
    result_run_id: Mapped[str | None] = mapped_column(String(128))
    candidates: Mapped[list] = mapped_column(JSON, default=list)


class AutoAnnotationTemplateRecord(Base):
    """项目内自动标注配置模板；变更不回写历史运行。"""

    __tablename__ = "auto_annotation_templates"
    __table_args__ = (
        Index("ix_auto_annotation_template_project_task", "project_id", "task_type"),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    task_type: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(255))
    source_kind: Mapped[str] = mapped_column(String(32))
    config: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[str] = mapped_column(String(64))


class AutoAnnotationApplicationRecord(Base):
    """单图草稿应用及补偿撤销记录，确保人工标注隔离与可追溯。"""

    __tablename__ = "auto_annotation_applications"
    __table_args__ = (
        Index("ix_auto_annotation_app_job_run", "job_id", "run_id"),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("annotation_jobs.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str] = mapped_column(
        ForeignKey("auto_annotation_runs.id", ondelete="CASCADE"), index=True
    )
    sample_id: Mapped[str] = mapped_column(String(128))
    mode: Mapped[str] = mapped_column(String(32))
    candidate_ids: Mapped[list] = mapped_column(JSON, default=list)
    object_ids: Mapped[list] = mapped_column(JSON, default=list)
    before_revision: Mapped[int] = mapped_column(Integer)
    after_revision: Mapped[int] = mapped_column(Integer)
    before_draft: Mapped[dict | None] = mapped_column(JSON, default=None)
    before_status: Mapped[str] = mapped_column(String(32), default="unannotated")
    before_annotation_source: Mapped[str | None] = mapped_column(String(16))
    reverted_by_application_id: Mapped[str | None] = mapped_column(String(128))
    actor: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(64))
