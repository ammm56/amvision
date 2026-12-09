"""实例分割显式栅格化转换为独立语义分割作业的后台执行器。"""

from __future__ import annotations

from gzip import compress
from uuid import uuid4

import numpy as np

from backend.contracts.annotations import Draft
from backend.service.application.annotation_instance_masks import instance_mask
from backend.service.application.annotation_semantic_masks import (
    inspect_mask,
    mask_key,
    require_mask_size,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationSampleRecord as Sample,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    AnnotationRepository,
    annotation_transaction,
)


def convert_instance_to_semantic(ops, task, target_job: dict, tick):
    """按显式类别优先级将实例分割样本确定性栅格化为 uint16le-gzip-v1 语义掩膜。

    参数：
    - ops：AnnotationOperations 实例，提供 storage、factory 与 staged_prefixes。
    - task：当前后台任务记录。
    - target_job：待准备的目标语义分割作业记录。
    - tick：进度与租约续期回调。

    返回：
    - tuple[dict, Callable]：任务结果摘要与原子落库回调。
    """
    config = task.task_spec["config"]
    source_job_id: str = config["source_job_id"]
    source_version_id: str | None = config.get("source_version_id")
    scope: str = config.get("scope", "all")
    priority_list: list[int] = list(config.get("category_priority") or [])

    with annotation_transaction(ops.factory) as repo:
        source_job = repo.job(source_job_id)
        current_samples = {item["id"]: item for item in repo.all_samples(source_job_id)}
        if source_version_id:
            version = repo.version(source_job_id, source_version_id)
            raw_samples = list(version["snapshot"]["samples"])
        else:
            raw_samples = list(current_samples.values())

    selected = [
        item for item in raw_samples if scope != "annotated" or item.get("status") == "annotated"
    ]
    if not selected:
        raise InvalidRequestError("当前转换范围内没有可用样本")

    # 优先级列表中越靠前的类别权重越高（rank 越小越高）；未列出的按类别编号升序接在后面。
    all_cat_ids = sorted(int(c["id"]) for c in source_job["rules"]["categories"])
    ordered_priority = list(priority_list) + [
        cid for cid in all_cat_ids if cid not in priority_list
    ]
    rank = {cid: idx for idx, cid in enumerate(ordered_priority)}

    prefix = f"projects/{target_job['project_id']}/annotations/{target_job['id']}/sources/{uuid4().hex}"
    ops.staged_prefixes.append(prefix)

    rows = []
    rasterized_samples = 0

    for index, src_sample in enumerate(selected):
        tick(index, len(selected))
        width = int(src_sample["width"])
        height = int(src_sample["height"])
        require_mask_size(width, height)

        src_image_key = src_sample.get("image_key") or (
            current_samples.get(src_sample["id"], {}).get("image_key")
        )
        if not src_image_key:
            raise InvalidRequestError("来源样本原图不可用")
        src_image_path = ops.storage.resolve(src_image_key)
        if not src_image_path.is_file():
            raise InvalidRequestError("来源样本原图文件不存在")

        suffix = src_image_path.suffix.lower() or ".png"
        dst_image_key = f"{prefix}/images/{index}{suffix}"
        ops.storage.copy_file(src_image_path, dst_image_key)

        src_draft = Draft.model_validate(src_sample["draft"])
        target_sample_id = f"sample-{index}"
        new_sample_stub = {
            "id": target_sample_id,
            "file_name": src_sample["file_name"],
            "width": width,
            "height": height,
            "image_key": dst_image_key,
            "image_digest": src_sample["image_digest"],
            "split": str(src_sample.get("split") or ""),
        }

        if src_draft.disposition == "skipped":
            rows.append(
                {
                    **new_sample_stub,
                    "ordinal": index,
                    "source": {
                        "annotations": [],
                        "source_sample_id": src_sample["id"],
                    },
                    "draft": {
                        "objects": [],
                        "disposition": "skipped",
                        "reason": src_draft.reason,
                        "is_anomalous": None,
                    },
                    "status": "skipped",
                }
            )
            continue

        canvas = np.zeros((height, width), dtype=np.uint16)
        # 按优先级由低到高依次栅格化，确保排名最靠前的类别覆盖重叠区域像素；同优先级按原索引保持确定性。
        paint_order = sorted(
            enumerate(src_draft.objects),
            key=lambda pair: (-rank.get(pair[1].category_id, len(rank)), pair[0]),
        )
        for _, obj in paint_order:
            pixels = instance_mask(obj, width, height)
            canvas[pixels] = np.uint16(obj.category_id + 1)

        raw_bytes = canvas.astype("<u2", copy=False).tobytes()
        gz_bytes = compress(raw_bytes, compresslevel=6, mtime=0)
        mask_meta, _ = inspect_mask(gz_bytes, width, height)
        ops.storage.write_bytes(
            mask_key(new_sample_stub, mask_meta.sha256), gz_bytes
        )
        if mask_meta.category_ids:
            rasterized_samples += 1

        rows.append(
            {
                **new_sample_stub,
                "ordinal": index,
                "source": {
                    "annotations": [],
                    "source_sample_id": src_sample["id"],
                    "semantic_mask": mask_meta.model_dump(mode="json"),
                },
                "draft": {
                    "objects": [],
                    "disposition": "normal",
                    "reason": "",
                    "is_anomalous": None,
                    "semantic_mask": mask_meta.model_dump(mode="json"),
                },
                "status": "annotated" if mask_meta.category_ids else "unannotated",
                "annotation_source": "manual" if mask_meta.category_ids else "none",
            }
        )

    def persist(unit):
        repo = AnnotationRepository(unit.session)
        repo.cas_job(target_job["id"], target_job["revision"], state="available")
        unit.session.add_all(
            Sample(
                job_id=target_job["id"],
                revision=0,
                **row,
            )
            for row in rows
        )
        repo.event(
            target_job["id"],
            "job.prepared",
            task.created_by,
            {
                "sample_count": len(rows),
                "rasterized_samples": rasterized_samples,
                "source_job_id": source_job_id,
                "source_version_id": source_version_id,
            },
            task.task_id,
        )
        repo.event(
            source_job_id,
            "job.converted_to_semantic",
            task.created_by,
            {
                "target_job_id": target_job["id"],
                "sample_count": len(rows),
                "rasterized_samples": rasterized_samples,
                "scope": scope,
            },
            task.task_id,
        )

    return {
        "job_id": target_job["id"],
        "target_job_id": target_job["id"],
        "sample_count": len(rows),
        "rasterized_samples": rasterized_samples,
    }, persist
