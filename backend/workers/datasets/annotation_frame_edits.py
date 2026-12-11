"""在 Worker 中创建抽帧结果的独立图片批次。"""

from pathlib import PureWindowsPath
from shutil import copyfileobj
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

from backend.contracts.annotation_video import DeriveImageBatch
from backend.service.application.annotation_image_batches import (
    batch_archive,
    render_image,
    verify_batch,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.infrastructure.object_store.model_package_archive import (
    file_digest,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationImageBatchRecord,
)
from backend.service.infrastructure.persistence.annotation_repository import now


def derive_images(operations, task, tick):
    """任务成功事务内登记派生批次，失败或取消由操作执行器清理暂存文件。"""
    spec = task.task_spec
    project, source_id = spec["project_id"], spec["image_batch_id"]
    edits = DeriveImageBatch.model_validate(spec["config"]).members
    batch_id = uuid4().hex
    storage = operations.storage
    verify_batch(operations.factory, storage, project, source_id, tick)
    prefix = f"projects/{project}/annotation-image-batches/{batch_id}"
    operations.staged_prefixes.append(prefix)
    path = storage.resolve(f"{prefix}/images.zip")
    path.parent.mkdir(parents=True, exist_ok=True)
    with (
        batch_archive(operations.factory, storage, project, source_id) as (
            source,
            members,
        ),
        ZipFile(path, "w", ZIP_STORED) as target,
    ):
        for index, edit in enumerate(edits):
            tick(index, len(edits))
            member = members[edit.member_id]
            filename = PureWindowsPath(member.filename).name
            with source.open(member) as stream:
                if edit.crop or edit.rotation:
                    data = render_image(
                        stream,
                        storage.settings.max_annotation_image_pixels,
                        crop=edit.crop,
                        rotation=edit.rotation,
                    )
                    filename = PureWindowsPath(filename).stem + ".png"
                    if (
                        path.stat().st_size + len(data)
                        > storage.settings.max_import_package_bytes
                    ):
                        raise InvalidRequestError("派生图片包超过容量上限")
                    target.writestr(f"{index:05d}/{filename}", data)
                else:
                    if (
                        path.stat().st_size + member.file_size
                        > storage.settings.max_import_package_bytes
                    ):
                        raise InvalidRequestError("派生图片包超过容量上限")
                    with target.open(f"{index:05d}/{filename}", "w") as output:
                        copyfileobj(stream, output, length=1024 * 1024)
    checksum, size = file_digest(path)
    storage.write_json(
        f"{prefix}/upload.json",
        {
            "project_id": project,
            "sha256": checksum,
            "size": size,
            "source_kind": "edited_frames",
            "source_batch_id": source_id,
        },
    )

    def persist(unit):
        """将固定成员数与图片包摘要一起登记。"""
        unit.session.add(
            AnnotationImageBatchRecord(
                id=batch_id,
                project_id=project,
                file_name="frames.zip",
                size_bytes=size,
                sha256=checksum,
                state="uploaded",
                sample_count=len(edits),
                created_by=task.created_by,
                created_at=now(),
            )
        )

    return {"image_batch_id": batch_id, "sample_count": len(edits)}, persist
