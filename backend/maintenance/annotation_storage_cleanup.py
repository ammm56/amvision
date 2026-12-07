"""清理标注工作区过期未引用上传图片包、孤立作业目录与过期交接预览文件。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend.maintenance.commands import ANNOTATION_STORAGE_CLEANUP_COMMAND
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationImageBatchRecord,
    AnnotationJobRecord,
)
from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity
from backend.service.settings import get_backend_service_settings


def _parse_utc(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def cleanup_annotation_storage(
    *,
    backend_service_settings: object | None = None,
    now_iso: str | None = None,
    retention_hours: int = 24,
    confirm: bool = False,
) -> dict[str, object]:
    """清理过期的未引用图片批次、孤立作业目录及过期交接回传预览；默认仅预览。"""
    if retention_hours <= 0:
        raise ValueError("retention_hours 必须大于 0")

    now_dt = _parse_utc(now_iso) or datetime.now(timezone.utc)
    cutoff_dt = now_dt - timedelta(hours=retention_hours)
    cutoff_iso = cutoff_dt.isoformat().replace("+00:00", "Z")

    settings = backend_service_settings or get_backend_service_settings()
    session_factory = SessionFactory(settings.to_database_settings())
    storage = LocalDatasetStorage(settings.to_dataset_storage_settings())

    expired_batches: list[dict[str, str]] = []
    orphan_job_dirs: list[str] = []
    expired_previews: list[str] = []

    try:
        with session_factory.create_session() as session:
            jobs = list(session.scalars(select(AnnotationJobRecord)))
            known_job_ids = {job.id for job in jobs}
            referenced_batches: set[str] = set()
            for job in jobs:
                source = job.source or {}
                batch_id = (
                    (source.get("request") or {}).get("image_batch_id")
                    or source.get("image_batch_id")
                )
                if isinstance(batch_id, str) and batch_id:
                    referenced_batches.add(batch_id)

            active_prepare_tasks = session.scalars(
                select(TaskRecordEntity).where(
                    TaskRecordEntity.task_kind == "annotation-workspace",
                    TaskRecordEntity.state.in_(("queued", "running", "paused")),
                )
            )
            for task in active_prepare_tasks:
                cfg = (task.task_spec_json or {}).get("config") or {}
                batch_id = cfg.get("image_batch_id")
                if isinstance(batch_id, str) and batch_id:
                    referenced_batches.add(batch_id)

            batch_rows = list(session.scalars(select(AnnotationImageBatchRecord)))
            expired_batch_rows: list[AnnotationImageBatchRecord] = []
            for row in batch_rows:
                if row.id in referenced_batches:
                    continue
                created_dt = _parse_utc(row.created_at)
                if created_dt is None or created_dt > cutoff_dt:
                    continue
                prefix = f"projects/{row.project_id}/annotation-image-batches/{row.id}"
                expired_batches.append({"id": row.id, "project_id": row.project_id, "prefix": prefix})
                expired_batch_rows.append(row)

            # 扫描 projects/*/annotations/<job_id> 下孤立作业目录与过期 handoff returns 预览。
            projects_dir = storage.resolve("projects")
            if projects_dir.is_dir():
                for proj_dir in sorted(projects_dir.iterdir(), key=lambda p: p.name):
                    ann_dir = proj_dir / "annotations"
                    if not ann_dir.is_dir():
                        continue
                    for job_dir in sorted(ann_dir.iterdir(), key=lambda p: p.name):
                        if not job_dir.is_dir():
                            continue
                        if job_dir.name not in known_job_ids:
                            mtime = datetime.fromtimestamp(job_dir.stat().st_mtime, tz=timezone.utc)
                            if mtime <= cutoff_dt:
                                rel = job_dir.relative_to(storage.root_dir).as_posix()
                                orphan_job_dirs.append(rel)
                            continue
                        handoffs_dir = job_dir / "handoffs"
                        if not handoffs_dir.is_dir():
                            continue
                        for preview_file in sorted(handoffs_dir.glob("*/returns/*.json")):
                            if not preview_file.is_file():
                                continue
                            mtime = datetime.fromtimestamp(preview_file.stat().st_mtime, tz=timezone.utc)
                            if mtime <= cutoff_dt:
                                rel = preview_file.relative_to(storage.root_dir).as_posix()
                                expired_previews.append(rel)

            if confirm:
                for entry in expired_batches:
                    storage.delete_tree(entry["prefix"])
                for row in expired_batch_rows:
                    session.delete(row)
                for rel in orphan_job_dirs:
                    storage.delete_tree(rel)
                for rel in expired_previews:
                    target = storage.resolve(rel)
                    if target.is_file():
                        target.unlink()
                session.commit()
    finally:
        session_factory.engine.dispose()

    deleted_count = (
        len(expired_batches) + len(orphan_job_dirs) + len(expired_previews)
        if confirm
        else 0
    )
    return {
        "command": ANNOTATION_STORAGE_CLEANUP_COMMAND,
        "confirmed": confirm,
        "cutoff_time": cutoff_iso,
        "retention_hours": retention_hours,
        "expired_image_batches": expired_batches,
        "orphan_job_dirs": orphan_job_dirs,
        "expired_handoff_previews": expired_previews,
        "deleted_count": deleted_count,
    }
