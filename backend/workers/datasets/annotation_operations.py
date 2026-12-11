"""标注磁盘与版本操作；由现有队列消费者和执行凭证管理。"""

import logging
import shutil
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from uuid import uuid4

from PIL import Image, ImageOps
from sqlalchemy import func, select

from backend.contracts.annotations import CreateJob, Draft
from backend.service.application.annotation_image_batches import (
    image_batch_source_names,
    verify_batch,
)
from backend.service.application.annotation_semantic_masks import (
    copy_source_mask,
    require_mask_size,
)
from backend.service.application.annotation_sources import source_draft
from backend.service.application.annotations import digest
from backend.service.application.datasets.content import (
    content_access,
    require_revision,
)
from backend.service.application.datasets.workspace_analysis import image_path
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)
from backend.service.application.tasks.task_service import TaskStateCommandRequest
from backend.service.domain.annotation_pose import require_pose_source
from backend.service.domain.annotation_version_statistics import version_statistics
from backend.service.domain.annotations import resolve_sample_status
from backend.service.domain.datasets.dataset_version import serialize_dataset_annotation
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationImageBatchRecord,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationSampleRecord as Sample,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationVersionRecord as Version,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    AnnotationRepository,
    annotation_transaction,
    now,
)


class AnnotationOperations:
    """执行文件准备和不可变快照，成功结果与任务终态一起提交。"""

    def __init__(self, jobs):
        self.jobs = jobs
        self.factory, self.storage = jobs.factory, jobs.storage
        self.staged_prefixes = []
        self.staged_empty_parents = []

    def stage_publication(self, version_path: str) -> None:
        """在写盘前登记版本目录和此前不存在的目标数据集目录。"""
        self.staged_prefixes.append(version_path)
        for parent in PurePosixPath(version_path).parents[:2]:
            prefix = str(parent)
            if not self.storage.resolve_filesystem_path(prefix).exists():
                self.staged_empty_parents.append(prefix)

    def run(self, task_id, fence, tick):
        """在任务 CAS 成功事务内发布可见结果。"""
        try:
            self._execute(task_id, fence, tick)
        except Exception:
            # 成功提交后响应异常不能删除已发布内容；状态查询失败时同样保留待清理。
            current = self.jobs.tasks.get_task(task_id).task
            if current.state != "succeeded":
                for prefix in self.staged_prefixes:
                    try:
                        self.storage.delete_tree(prefix)
                    except (OSError, InvalidRequestError):
                        logging.getLogger(__name__).exception(
                            "标注暂存目录清理失败：%s", prefix
                        )
                for prefix in self.staged_empty_parents:
                    try:
                        self.storage.delete_empty_directory(prefix)
                    except (OSError, InvalidRequestError):
                        logging.getLogger(__name__).exception(
                            "标注发布空目录清理失败：%s", prefix
                        )
            raise

    def _execute(self, task_id, fence, tick):
        """文件阶段与原子任务提交分离，异常由上层统一清理。"""
        task = self.jobs.tasks.get_task(task_id).task
        spec = task.task_spec
        operation = spec["operation"]
        if operation in {"derive_image_batch", "extract_video_frames"}:
            from backend.workers.datasets.annotation_video_extract import (
                extract_video_frames,
            )

            from backend.workers.datasets.annotation_frame_edits import derive_images

            execute = derive_images if operation == "derive_image_batch" else extract_video_frames
            result, persist = execute(self, task, tick)
            tick()
            self.jobs.tasks.execute_task_state_command(
                TaskStateCommandRequest(
                    task_id=task_id,
                    target_state="succeeded",
                    expected_states=("running",),
                    expected_current_attempt_no=task.current_attempt_no,
                    fence=fence,
                    result_patch=result,
                    progress_patch={"percent": 100, "stage": "completed"},
                    message="图片批次已准备",
                ),
                persist_result=persist,
            )
            return
        with annotation_transaction(self.factory) as repo:
            job = repo.job(spec["job_id"])
        if operation == "prepare":
            result, persist = self.prepare(task, job, tick)
        elif operation == "append_samples":
            result, persist = self.append_samples(task, job, tick)
        elif operation in {"version", "restore"}:
            result, persist = self.version(task, job, tick)
        elif operation == "publish":
            from backend.workers.datasets.annotation_publication import publish

            result, persist = publish(self, task, job, tick)
        elif operation == "publish_job":
            result, persist = self.publish_job(task, job, tick)
        elif operation == "convert_to_semantic":
            from backend.workers.datasets.annotation_conversion import (
                convert_instance_to_semantic,
            )

            result, persist = convert_instance_to_semantic(self, task, job, tick)
        elif operation == "publication_preview":
            from backend.service.application.annotation_versions import (
                publication_summary,
            )

            config = spec["config"]
            with annotation_transaction(self.factory) as repo:
                version = repo.version(job["id"], config["version_id"])
            result = publication_summary(version, job["task_type"], config, self.storage, tick=tick)
            persist = None
        else:
            raise InvalidRequestError("标注操作尚未登记")
        tick()
        self.jobs.tasks.execute_task_state_command(
            TaskStateCommandRequest(
                task_id=task_id,
                target_state="succeeded",
                expected_states=("running",),
                expected_current_attempt_no=task.current_attempt_no,
                fence=fence,
                result_patch=result,
                progress_patch={"percent": 100, "stage": "completed"},
                message="标注操作完成",
            ),
            persist_result=persist,
        )

    def _extract_image_batch_items(
        self,
        *,
        project_id: str,
        batch_id: str,
        task_type: str,
        prefix: str,
        tick,
        id_prefix: str = "sample",
    ) -> tuple[list[dict], str | None]:
        """从受管 ZIP 批次读取并标准化图片列表。"""
        batch_key = f"projects/{project_id}/annotation-image-batches/{batch_id}"
        checksum = verify_batch(self.factory, self.storage, project_id, batch_id, tick)
        extracted = f"{prefix}/extracted"
        self.storage.extract_zip(f"{batch_key}/images.zip", extracted, check_free_space=True)
        paths = sorted(
            p for p in self.storage.resolve(extracted).rglob("*") if p.is_file()
        )
        items: list[dict] = []
        converted_bytes = 0
        for index, path in enumerate(paths):
            tick(index, len(paths))
            if path.suffix.lower() not in {
                ".jpg",
                ".jpeg",
                ".png",
                ".bmp",
                ".tif",
                ".tiff",
                ".webp",
            }:
                continue
            if len(items) >= self.storage.settings.max_import_sample_count:
                raise InvalidRequestError("图片数量超出导入上限")
            with Image.open(path) as original:
                if original.width * original.height > self.storage.settings.max_annotation_image_pixels:
                    raise InvalidRequestError("批次图片像素数超出标注上限")
                original.load()
                img = ImageOps.exif_transpose(original).convert("RGB")
                width, height = img.size
                if task_type in {"segmentation", "semantic-segmentation"}:
                    require_mask_size(width, height)
                if task_type == "anomaly":
                    from backend.service.application.annotation_anomaly import (
                        require_anomaly_size,
                    )

                    require_anomaly_size(width, height)
                buffer = BytesIO()
                img.save(buffer, format="PNG")
            content = buffer.getvalue()
            key = f"{prefix}/images/{index}.png"
            converted_bytes += len(content)
            if converted_bytes > self.storage.settings.max_import_extracted_bytes:
                raise InvalidRequestError("批次图像转换后超出容量上限")
            if len(content) > shutil.disk_usage(path.parent).free:
                raise InvalidRequestError("可用磁盘空间不足以保存标注图片")
            self.storage.write_bytes(key, content)
            items.append(
                {
                    "id": f"{id_prefix}-{index}",
                    "file_name": path.name,
                    "width": width,
                    "height": height,
                    "image_key": key,
                    "image_digest": sha256(content).hexdigest(),
                    "split": "",
                    "source": {"annotations": []},
                    "selected": True,
                }
            )
        self.storage.delete_tree(extracted)
        return items, checksum

    def prepare(self, task, job, tick):
        """复制受管图像；保留完整来源快照以支持后续完整来源发布。"""
        body = CreateJob.model_validate(task.task_spec["config"])
        prefix = f"projects/{job['project_id']}/annotations/{job['id']}/sources/{uuid4().hex}"
        self.staged_prefixes.append(prefix)
        items = []
        if body.source_kind == "dataset_version_snapshot":
            with content_access(self.storage, body.dataset_version_id):
                with self.jobs.unit() as unit:
                    source = unit.datasets.get_dataset_version(body.dataset_version_id)
                if source is None or source.project_id != job["project_id"]:
                    raise InvalidRequestError("来源版本不可用")
                require_revision(source, body.expected_content_revision)
                if body.copy_annotations and source.task_type != body.task_type:
                    raise InvalidRequestError("跨类型不能复制原标注")
                selected_ids = set(body.sample_ids)
                if selected_ids and not selected_ids.issubset(
                    {s.sample_id for s in source.samples}
                ):
                    raise InvalidRequestError("选定样本不属于来源版本")
                for index, sample in enumerate(source.samples):
                    tick(index, len(source.samples))
                    path = image_path(self.storage, source, sample)
                    with Image.open(path) as img:
                        if img.width * img.height > self.storage.settings.max_annotation_image_pixels:
                            raise InvalidRequestError("来源图片像素数超出标注上限")
                        img.verify()
                    # PNG 读取 EXIF 可能触发解码，verify 必须在新打开的句柄上运行。
                    with Image.open(path) as img:
                        if (
                            img.size != (sample.width, sample.height)
                            or img.getexif().get(274, 1) != 1
                        ):
                            raise InvalidRequestError(
                                "来源图片尺寸或方向与标注不一致，请先修正来源"
                            )
                        img.load()
                    key = f"{prefix}/images/{index}{path.suffix.lower()}"
                    self.storage.copy_file(path, key)
                    hasher = sha256()
                    with path.open("rb") as stream:
                        while block := stream.read(1024 * 1024):
                            hasher.update(block)
                            tick()
                    annotations = [
                        serialize_dataset_annotation(a) for a in sample.annotations
                    ]
                    if body.copy_annotations and body.task_type == "pose" and (not selected_ids or sample.sample_id in selected_ids):
                        require_pose_source(source.metadata, body.rules, {a["category_id"] for a in annotations})
                    item = {
                            "id": sample.sample_id,
                            "file_name": sample.file_name,
                            "width": sample.width,
                            "height": sample.height,
                            "image_key": key,
                            "image_digest": hasher.hexdigest(),
                            "split": sample.split,
                            "source": {
                                "annotations": annotations,
                                "sample_id": sample.sample_id,
                            },
                            "selected": not selected_ids or sample.sample_id in selected_ids,
                    }
                    if body.task_type in {"segmentation", "semantic-segmentation"}:
                        require_mask_size(sample.width, sample.height)
                    if body.task_type == source.task_type == "semantic-segmentation":
                        copy_source_mask(self.storage, item, path, sample.metadata)
                    if body.task_type == source.task_type == "anomaly":
                        from backend.service.application.annotation_anomaly import (
                            read_anomaly_source,
                            require_anomaly_size,
                        )

                        require_anomaly_size(sample.width, sample.height)
                        item["source"]["anomaly_draft"] = read_anomaly_source(sample, path)
                        media = sample.metadata.get("sample_media", {})
                        item["source"]["anomaly_media"] = {
                            field: media[field] for field in ("origin_id", "source", "defect") if field in media
                        }
                    items.append(item)
                source_info = {
                    "kind": body.source_kind,
                    "dataset_version_id": source.dataset_version_id,
                    "dataset_id": source.dataset_id,
                    "version_number": source.version_number,
                    "content_revision": source.metadata.get("content_revision", ""),
                    "task_type": source.task_type,
                    "categories": [
                        {"id": c.category_id, "name": c.name} for c in source.categories
                    ],
                }
                if source.task_type == "pose":
                    source_info["pose_category_schemas"] = source.metadata.get("pose_category_schemas", {})
        else:
            items, checksum = self._extract_image_batch_items(
                project_id=job["project_id"],
                batch_id=body.image_batch_id,
                task_type=body.task_type,
                prefix=prefix,
                tick=tick,
            )
            source_info = {"kind": "image_batch", "image_batch_id": body.image_batch_id}
            names = image_batch_source_names(
                self.factory, self.storage, job["project_id"], body.image_batch_id
            )
            if video_name := names.get("video_file_name"):
                source_info["video_file_name"] = video_name
            if checksum:
                source_info["sha256"] = checksum
        if not items:
            raise InvalidRequestError("来源没有可标注图片")
        source_info.update(
            {
                "request": body.model_dump(mode="json"),
                "manifest_key": f"{prefix}/manifest.json",
            }
        )
        self.storage.write_json(source_info["manifest_key"], items)
        selected = [item for item in items if item["selected"]]
        rows = []
        for ordinal, item in enumerate(selected):
            draft = Draft().model_dump(mode="json")
            if body.copy_annotations:
                source_content = item["source"]
                draft = (
                    source_content["anomaly_draft"] if body.task_type == "anomaly"
                    else source_draft(source_content["annotations"], source_content.get("semantic_mask"))
                )
            if body.copy_annotations and body.task_type in {"segmentation", "semantic-segmentation", "anomaly"}:
                from backend.service.domain.annotations import validate_draft

                validate_draft(Draft.model_validate(draft), body.task_type, body.rules, item["width"], item["height"])
            rows.append(
                {k: v for k, v in item.items() if k != "selected"}
                | {
                    "ordinal": ordinal,
                    "draft": draft,
                    "status": resolve_sample_status(draft, body.task_type),
                    "annotation_source": "manual" if body.copy_annotations else "none",
                }
            )

        def persist(unit):
            repo = AnnotationRepository(unit.session)
            if body.source_kind == "image_batch":
                batch = unit.session.get(AnnotationImageBatchRecord, body.image_batch_id)
                if batch is not None:
                    batch.state = "validated"
                    batch.sample_count = len(items)
            repo.cas_job(
                job["id"], job["revision"], state="available", source=source_info
            )
            unit.session.add_all(
                Sample(
                    job_id=job["id"],
                    **row,
                    revision=0,
                )
                for row in rows
            )
            repo.event(
                job["id"],
                "job.prepared",
                task.created_by,
                {"sample_count": len(rows)},
                task.task_id,
            )

        return {"job_id": job["id"], "sample_count": len(rows)}, persist

    def append_samples(self, task, job, tick):
        """向已有可用作业顺序追加图片包或视频抽帧批次样本。"""
        config = task.task_spec["config"]
        expected = config["expected_revision"]
        if job["state"] != "available" or job["revision"] != expected:
            raise ResourceConflictError("作业已更新，请重新确认追加图片")
        batch_id = config["image_batch_id"]
        append_token = uuid4().hex[:8]
        prefix = f"projects/{job['project_id']}/annotations/{job['id']}/sources/append-{append_token}"
        self.staged_prefixes.append(prefix)
        items, _ = self._extract_image_batch_items(
            project_id=job["project_id"],
            batch_id=batch_id,
            task_type=job["task_type"],
            prefix=prefix,
            tick=tick,
            id_prefix=f"sample-{append_token}",
        )
        if not items:
            raise InvalidRequestError("追加来源中没有有效图片")

        source_names = image_batch_source_names(
            self.factory, self.storage, job["project_id"], batch_id
        )

        with annotation_transaction(self.factory) as repo:
            max_ordinal = repo.session.scalar(
                select(func.max(Sample.ordinal)).where(Sample.job_id == job["id"])
            )
            start_ordinal = int(max_ordinal) + 1 if max_ordinal is not None else 0

        empty_draft = Draft().model_dump(mode="json")
        rows = [
            {k: v for k, v in item.items() if k != "selected"}
            | {
                "ordinal": start_ordinal + idx,
                "source": {**item["source"], **source_names},
                "draft": empty_draft,
                "status": "unannotated",
                "annotation_source": "none",
            }
            for idx, item in enumerate(items)
        ]

        def persist(unit):
            repo = AnnotationRepository(unit.session)
            batch = unit.session.get(AnnotationImageBatchRecord, batch_id)
            if batch is not None:
                batch.state = "validated"
                batch.sample_count = len(items)
            repo.cas_job(job["id"], expected)
            unit.session.add_all(
                Sample(job_id=job["id"], **row, revision=0) for row in rows
            )
            repo.event(
                job["id"],
                "samples.appended",
                task.created_by,
                {"sample_count": len(rows), "image_batch_id": batch_id},
                task.task_id,
            )

        return {"job_id": job["id"], "appended_count": len(rows)}, persist

    def _build_version_snapshot(self, task, job, tick):
        """采集全部样本与规则快照；供创建版本与一步发布共用。"""
        config = task.task_spec["config"]
        expected = config["expected_revision"]
        if job["state"] != "available" or job["revision"] != expected:
            raise ResourceConflictError("作业已更新，请重新确认操作")
        with annotation_transaction(self.factory) as repo:
            if task.task_spec["operation"] == "restore" and repo.active_writers(
                job["id"], job["project_id"], excluding=task.task_id
            ):
                raise ResourceConflictError("正在写入或发布标注，不能恢复草稿")
            samples = []
            offset = 0
            while True:
                page = repo.samples(job["id"], offset=offset, limit=200)
                samples.extend(page["items"])
                offset += len(page["items"])
                tick(offset, page["total"])
                if offset >= page["total"]:
                    break
            target = (
                repo.version(job["id"], config["version_id"])
                if task.task_spec["operation"] == "restore"
                else None
            )
            number = (
                repo.session.scalar(
                    select(func.max(Version.number)).where(Version.job_id == job["id"])
                )
                or 0
            ) + 1
        snapshot = {
            "revision": expected,
            "rules_revision": job["rules_revision"],
            "rules": job["rules"],
            "source": job["source"],
            "samples": samples,
        }
        summary = version_statistics(samples)
        version_id = "av-" + uuid4().hex
        description = "恢复前自动保存" if target else config.get("description", "")
        version_dict = {
            "id": version_id,
            "job_id": job["id"],
            "number": number,
            "description": description,
            "created_by": task.created_by,
            "created_at": now(),
            "snapshot": snapshot,
            "digest": digest(snapshot),
            "summary": summary,
        }
        return expected, samples, target, version_dict

    def version(self, task, job, tick):
        """版本快照和恢复都使用作业 revision 防止读写交错。"""
        expected, samples, target, ver = self._build_version_snapshot(task, job, tick)

        def persist(unit):
            repo = AnnotationRepository(unit.session)
            changes = {}
            if target:
                changes = {
                    "rules": target["snapshot"]["rules"],
                    "rules_revision": job["rules_revision"] + 1,
                }
            repo.cas_job(job["id"], expected, **changes)
            unit.session.add(Version(**ver))
            if target:
                current = {sample["id"]: sample for sample in samples}
                rules_changed_task = job["task_type"]
                for old in target["snapshot"]["samples"]:
                    sample = current[old["id"]]
                    restored_draft = deepcopy(old["draft"])
                    restored_status = resolve_sample_status(restored_draft, rules_changed_task)
                    repo.update_sample(
                        job["id"],
                        old["id"],
                        sample["revision"],
                        draft=restored_draft,
                        status=restored_status,
                        annotation_source=old.get("annotation_source") or ("manual" if restored_status == "annotated" else "none"),
                    )
            repo.event(
                job["id"],
                "version.restored" if target else "version.saved",
                task.created_by,
                {
                    "version_id": ver["id"],
                    "restored_version_id": target["id"] if target else None,
                },
                task.task_id,
            )

        return {
            "job_id": job["id"],
            "version_id": ver["id"],
            "number": ver["number"],
        }, persist

    def publish_job(self, task, job, tick):
        """一步锁定当前已标注快照并直接物化为数据集版本。"""
        from backend.workers.datasets.annotation_publication import (
            publish_version_record,
        )

        expected, _, _, ver = self._build_version_snapshot(task, job, tick)
        pub_result, persist_pub = publish_version_record(self, task, job, ver, tick)

        def persist(unit):
            repo = AnnotationRepository(unit.session)
            repo.cas_job(job["id"], expected)
            unit.session.add(Version(**ver))
            repo.event(
                job["id"],
                "version.saved",
                task.created_by,
                {"version_id": ver["id"], "restored_version_id": None},
            )
            persist_pub(unit)

        return pub_result, persist
