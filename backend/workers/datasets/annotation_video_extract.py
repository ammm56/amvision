"""后台 Worker 从视频抽取图像帧并原子提交受管图片批次。"""

from __future__ import annotations

import logging
from math import isfinite
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import cv2
import numpy as np

from backend.contracts.annotation_video import VideoExtractConfig
from backend.service.application.errors import InvalidRequestError
from backend.service.infrastructure.object_store.model_package_archive import (
    file_digest,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationImageBatchRecord as Batch,
)
from backend.service.infrastructure.persistence.annotation_repository import now

logger = logging.getLogger(__name__)


def extract_video_frames(operations, task, tick):
    """解码视频按帧间隔/FPS 抽帧并可选近似帧去重，封装为标准图片批次 ZIP。"""
    spec = task.task_spec
    project_id = spec["project_id"]
    staging_prefix = spec["staging_prefix"]
    original_filename = spec.get("original_filename") or "video.mp4"
    actor = spec.get("actor") or task.created_by
    config = VideoExtractConfig.model_validate(spec["config"])

    batch_id = uuid4().hex
    batch_prefix = f"projects/{project_id}/annotation-image-batches/{batch_id}"
    operations.staged_prefixes.append(batch_prefix)
    zip_path = operations.storage.resolve(f"{batch_prefix}/images.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    video_path = operations.storage.resolve(spec["video_key"])

    extracted = 0
    skipped_duplicates = 0
    scanned_frames = 0
    fps = 25.0

    cap = cv2.VideoCapture(str(video_path))
    try:
        if not cap.isOpened():
            raise InvalidRequestError("无法打开视频文件，请确认视频编码格式受支持")

        raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        fps = raw_fps if isfinite(raw_fps) and raw_fps > 0 else 25.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        window_index = 0
        next_target_ts = config.start_sec or 0.0
        last_thumb: np.ndarray | None = None
        ext = f".{config.image_format}"
        encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), 92] if config.image_format == "jpg" else []

        with ZipFile(zip_path, "w", compression=ZIP_DEFLATED, compresslevel=1) as package:
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break

                frame_idx = scanned_frames
                scanned_frames += 1
                ts = frame_idx / fps

                if config.start_sec is not None and ts < config.start_sec:
                    if frame_idx % 10 == 0:
                        tick(frame_idx, max(total_frames, frame_idx + 1))
                    continue
                if config.end_sec is not None and ts > config.end_sec:
                    break

                should_pick = False
                if config.mode == "interval_frames":
                    if window_index % config.frame_interval == 0:
                        should_pick = True
                    window_index += 1
                else:
                    if ts + 1e-6 >= next_target_ts:
                        should_pick = True
                        step = 1.0 / config.target_fps
                        while next_target_ts <= ts + 1e-6:
                            next_target_ts += step

                if frame_idx % 10 == 0:
                    tick(frame_idx, max(total_frames, frame_idx + 1))

                if not should_pick:
                    continue

                if config.dedup_enabled:
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    thumb = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32)
                    if last_thumb is not None:
                        diff = float(np.mean(np.abs(thumb - last_thumb)))
                        if diff < config.dedup_threshold:
                            skipped_duplicates += 1
                            continue
                    last_thumb = thumb

                success, encoded = cv2.imencode(ext, frame, encode_params)
                if not success:
                    continue

                extracted += 1
                package.writestr(f"frame_{extracted:06d}{ext}", encoded.tobytes())
                tick(frame_idx + 1, max(total_frames, frame_idx + 1))

                if extracted >= config.max_frames:
                    break
    finally:
        cap.release()
        try:
            operations.storage.delete_tree(staging_prefix)
        except OSError:
            logger.exception("清理视频暂存目录失败：%s", staging_prefix)

    if extracted == 0:
        raise InvalidRequestError("视频未抽取到可用图像帧，请检查时间范围或抽帧参数")

    checksum, size = file_digest(zip_path)
    stem = Path(original_filename).stem or "video"
    batch_filename = f"{stem[:200]}_frames.zip"
    operations.storage.write_json(
        f"{batch_prefix}/upload.json",
        {
            "project_id": project_id,
            "created_by": actor,
            "size": size,
            "sha256": checksum,
            "source_kind": "video_extract",
            "source_video": original_filename,
        },
    )

    result = {
        "image_batch_id": batch_id,
        "file_name": batch_filename,
        "extracted_frames": extracted,
        "skipped_duplicates": skipped_duplicates,
        "scanned_frames": scanned_frames,
        "fps": round(fps, 3),
        "size": size,
        "sha256": checksum,
    }

    def persist(unit):
        """任务原子完成时登记受管图片批次，立即可用于创建标注作业。"""
        unit.session.add(
            Batch(
                id=batch_id,
                project_id=project_id,
                file_name=batch_filename,
                size_bytes=size,
                sha256=checksum,
                state="uploaded",
                sample_count=extracted,
                created_by=actor,
                created_at=now(),
            )
        )

    return result, persist
