"""受管图片批次的上传、目录查询与固定内容检查。"""

from contextlib import contextmanager
from io import BytesIO
from pathlib import PureWindowsPath
from re import fullmatch
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from sqlalchemy import func, select

from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.application.project_mutation import ProjectMutationAdmissionService
from backend.service.infrastructure.object_store.model_package_archive import (
    file_digest,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationImageBatchRecord as Batch,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    now,
    record_dict,
)


def store_batch(factory, storage, project_id, actor, filename, stream):
    """固定所属项目、创建人、原始 ZIP 字节数与摘要，同时兼容旧文件清单。"""
    batch_id = uuid4().hex
    prefix = f"projects/{project_id}/annotation-image-batches/{batch_id}"
    with ProjectMutationAdmissionService(factory).operation(
        project_id=project_id, mutation_kind="annotation-upload", resource_id=batch_id
    ):
        try:
            filename = PureWindowsPath(filename).name
            if not filename or len(filename) > 255:
                raise InvalidRequestError("图片包文件名无效")
            key = f"{prefix}/images.zip"
            size = storage.write_stream(
                key, stream, max_bytes=storage.settings.max_import_package_bytes
            )
            checksum, checked_size = file_digest(storage.resolve(key))
            if checked_size != size:
                raise InvalidRequestError("图片包写入不完整")
            storage.write_json(
                f"{prefix}/upload.json",
                {
                    "project_id": project_id,
                    "created_by": actor,
                    "size": size,
                    "sha256": checksum,
                },
            )
            with annotation_transaction(factory) as repo:
                repo.session.add(
                    Batch(
                        id=batch_id,
                        project_id=project_id,
                        file_name=filename,
                        size_bytes=size,
                        sha256=checksum,
                        state="uploaded",
                        sample_count=None,
                        created_by=actor,
                        created_at=now(),
                    )
                )
        except Exception:
            # 数据库提交结果未知时，先确认没有已发布记录，再清理此次上传。
            with annotation_transaction(factory) as repo:
                published = repo.session.get(Batch, batch_id) is not None
            if not published:
                storage.delete_tree(prefix)
            raise
    return {
        "image_batch_id": batch_id,
        "size": size,
        "sha256": checksum,
        "state": "uploaded",
    }


def list_image_batches(factory, project_id, offset, limit):
    """项目可见性由路由检查，按创建时间稳定分页。"""
    with annotation_transaction(factory) as repo:
        condition = Batch.project_id == project_id
        total = repo.session.scalar(
            select(func.count()).select_from(Batch).where(condition)
        )
        rows = repo.session.scalars(
            select(Batch)
            .where(condition)
            .order_by(Batch.created_at.desc(), Batch.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return {
            "items": [record_dict(row) for row in rows],
            "total": total,
            "offset": offset,
            "limit": limit,
        }


def verify_batch(factory, storage, project_id, batch_id, tick):
    """worker 验证固定字节再解压。旧安装的清单允许没有摘要。"""
    prefix = f"projects/{project_id}/annotation-image-batches/{batch_id}"
    manifest = storage.read_json(f"{prefix}/upload.json")
    if manifest.get("project_id") != project_id:
        raise ResourceNotFoundError("找不到图片批次")
    with annotation_transaction(factory) as repo:
        row = repo.session.get(Batch, batch_id)
        if row is not None and row.project_id != project_id:
            raise ResourceNotFoundError("找不到图片批次")
        checksum = row.sha256 if row else manifest.get("sha256")
        size = row.size_bytes if row else manifest.get("size")
    if checksum:
        actual, length = file_digest(
            storage.resolve(f"{prefix}/images.zip"), lambda _: tick()
        )
        if checksum != actual or (size is not None and length != size):
            raise InvalidRequestError("图片批次内容与上传摘要不符")
    return checksum


def image_batch_source_names(factory, storage, project_id, batch_id: str) -> dict[str, str]:
    """读取同项目原批次与源视频的显示名称；旧批次缺少来源时省略字段。"""
    seen: set[str] = set()
    with annotation_transaction(factory) as repo:
        while fullmatch(r"[a-f0-9]{32}", batch_id) and batch_id not in seen:
            seen.add(batch_id)
            row = repo.session.get(Batch, batch_id)
            if row is not None and row.project_id != project_id:
                return {}
            prefix = f"projects/{project_id}/annotation-image-batches/{batch_id}"
            try:
                manifest = storage.read_json(f"{prefix}/upload.json")
            except (OSError, ValueError):
                manifest = {}
            if (
                not isinstance(manifest, dict)
                or manifest.get("project_id", project_id) != project_id
            ):
                return {}
            if manifest.get("source_kind") == "edited_frames":
                parent = manifest.get("source_batch_id")
                if not isinstance(parent, str):
                    return {}
                batch_id = parent
                continue
            names: dict[str, str] = {}
            if row is not None and row.file_name:
                names["batch_file_name"] = PureWindowsPath(row.file_name).name
            video = manifest.get("source_video")
            if manifest.get("source_kind") == "video_extract" and isinstance(video, str):
                video_name = PureWindowsPath(video).name
                if video_name:
                    names["video_file_name"] = video_name
            return names
    return {}


@contextmanager
def batch_archive(factory, storage, project_id, batch_id):
    """获取项目内的原始包，校验索引后按成员序号只读访问。"""
    with annotation_transaction(factory) as repo:
        row = repo.session.get(Batch, batch_id)
        if row is None or row.project_id != project_id:
            raise ResourceNotFoundError("找不到图片批次")
    path = storage.resolve(f"projects/{project_id}/annotation-image-batches/{batch_id}/images.zip")
    try:
        with ZipFile(path) as package:
            members = storage.image_zip_members(package)
            yield package, members
    except (BadZipFile, FileNotFoundError) as exc:
        raise InvalidRequestError("图片包无效或不可读") from exc


def batch_members(factory, storage, project_id, batch_id, offset, limit):
    """按稳定的文件顺序分页，名称仅用于展示。"""
    with batch_archive(factory, storage, project_id, batch_id) as (_, members):
        items = [{"id": i, "file_name": PureWindowsPath(members[i].filename).name}
                 for i in range(offset, min(offset + limit, len(members)))]
        return {"items": items, "total": len(members), "offset": offset, "limit": limit}


def render_image(stream, max_pixels, *, thumbnail=False, crop=None, rotation=0):
    """在原图像素坐标中执行裁剪、旋转，生成预览 JPEG 或无损 PNG。"""
    from PIL import Image, ImageOps

    try:
        with Image.open(stream) as original:
            if original.width * original.height > max_pixels:
                raise InvalidRequestError("图片像素数超过上限")
            if thumbnail and not crop and not rotation:
                original.draft("RGB", (320, 240))
            image = ImageOps.exif_transpose(original)
            if crop:
                x, y, width, height = crop
                if min(x, y) < 0 or min(width, height) < 1 or x + width > image.width or y + height > image.height:
                    raise InvalidRequestError("裁剪范围超出原图")
                image = image.crop((x, y, x + width, y + height))
            if rotation:
                image = image.rotate(-rotation, expand=True)
            if thumbnail:
                image.thumbnail((320, 240))
            output = BytesIO()
            image.convert("RGB").save(output, "JPEG" if thumbnail else "PNG")
            return output.getvalue()
    except (OSError, Image.DecompressionBombError) as exc:
        raise InvalidRequestError("图片无法解码") from exc
