"""路线 3A 测试：视频按帧间隔/FPS 抽帧、近似帧去重、上限控制、清理及直接创建标注作业。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.application.project_bootstrap import (
    LocalProjectBootstrapService,
    ProjectBootstrapRequest,
)
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)


def _write_synthetic_video(
    target: Path,
    *,
    width: int = 128,
    height: int = 96,
    fps: float = 6.0,
    total_frames: int = 10,
    duplicate_until: int = 3,
) -> None:
    """生成带静止前段帧和显著变化后段帧的合成测试视频。"""
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(target), fourcc, fps, (width, height))
    assert writer.isOpened(), "OpenCV VideoWriter 无法打开 MP4 编码器"
    try:
        for idx in range(total_frames):
            frame = np.full((height, width, 3), 24, dtype=np.uint8)
            effective_idx = 0 if idx < duplicate_until else idx
            if effective_idx > 0:
                x1 = (effective_idx * 11) % (width - 36)
                y1 = (effective_idx * 9) % (height - 28)
                cv2.rectangle(frame, (x1, y1), (x1 + 32, y1 + 24), (240, 220, 40), -1)
            writer.write(frame)
    finally:
        writer.release()


def _build_runtime(tmp_path: Path, db_name: str):
    """构造带标注路由与工作区消费者 worker 的测试运行环境。"""
    factory, storage, queue = create_test_runtime(tmp_path, database_name=db_name)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )
    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="video-test-worker",
    )

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once() is True

    client = TestClient(app)
    token = issue_test_user_token(
        factory,
        username="video-writer",
        scopes=("annotations:read", "annotations:write"),
        project_ids=("project-1",),
    )
    headers = build_bearer_headers(token)
    return client, headers, work, storage


def test_video_batch_extract_interval_dedup_and_create_job(tmp_path: Path):
    """验证按帧间隔抽帧、默认近似帧去重、关闭去重全量保留及创建标注作业闭环。"""
    client, headers, work, storage = _build_runtime(tmp_path, "video-extract.db")
    video_path = tmp_path / "sample.mp4"
    _write_synthetic_video(video_path, total_frames=10, duplicate_until=3)
    video_bytes = video_path.read_bytes()

    # 1. 默认开启去重（threshold=4.0）：前 3 帧相同应跳过 2 帧，保留 8 帧
    res = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("line_cam.mp4", video_bytes, "video/mp4")},
        data={"mode": "interval_frames", "frame_interval": "1"},
    )
    assert res.status_code == 202, res.text
    task_id = res.json()["task_id"]
    work()

    op = client.get(
        f"/api/v1/annotations/video-batches/{task_id}?project_id=project-1",
        headers=headers,
    )
    assert op.status_code == 200
    body = op.json()
    assert body["state"] == "succeeded", body
    assert body["result"]["extracted_frames"] == 8
    assert body["result"]["skipped_duplicates"] == 2
    assert body["result"]["file_name"] == "line_cam_frames.zip"
    batch_id = body["result"]["image_batch_id"]

    # 视频暂存目录应已在抽帧结束后自动清理
    staging_root = storage.resolve(f"projects/project-1/annotation-video-staging/{task_id}")
    assert not staging_root.exists()

    # 图片批次目录应直接包含 8 张 frame_*.jpg，且出现在批次列表中
    zip_file = storage.resolve(f"projects/project-1/annotation-image-batches/{batch_id}/images.zip")
    with ZipFile(zip_file) as archive:
        names = archive.namelist()
    assert len(names) == 8
    assert all(name.endswith(".jpg") for name in names)

    batches = client.get(
        "/api/v1/annotations/image-batches?project_id=project-1",
        headers=headers,
    ).json()
    assert batches["items"][0]["id"] == batch_id
    assert batches["items"][0]["sample_count"] == 8

    # 2. 关闭去重应保留全部 10 帧
    res2 = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("line_cam.mp4", video_bytes, "video/mp4")},
        data={"mode": "interval_frames", "frame_interval": "1", "dedup_enabled": "false"},
    )
    assert res2.status_code == 202
    task2 = res2.json()["task_id"]
    work()
    op2 = client.get(
        f"/api/v1/annotations/video-batches/{task2}?project_id=project-1",
        headers=headers,
    ).json()
    assert op2["state"] == "succeeded"
    assert op2["result"]["extracted_frames"] == 10
    assert op2["result"]["skipped_duplicates"] == 0

    # 3. 直接用视频抽帧生成的 batch_id 创建标注作业
    job_res = client.post(
        "/api/v1/annotations/jobs",
        headers=headers,
        json={
            "request_id": "req-video-job-1",
            "project_id": "project-1",
            "name": "video-det-job",
            "task_type": "detection",
            "source_kind": "image_batch",
            "image_batch_id": batch_id,
            "rules": {
                "categories": [{"id": 0, "name": "defect", "color": "#3385ff", "enabled": True}],
                "instructions": "",
                "keypoint_names": [],
                "skeleton": [],
            },
        },
    )
    assert job_res.status_code == 202, job_res.text
    job_id = job_res.json()["job_id"]
    work()

    job_detail = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=headers).json()
    assert job_detail["state"] == "available"
    assert job_detail["counts"]["unannotated"] == 8


def test_video_batch_fps_limit_and_validation_errors(tmp_path: Path):
    """验证 target_fps 时间窗、max_frames 上限、PNG 输出与各类非法参数拦截。"""
    client, headers, work, _ = _build_runtime(tmp_path, "video-errors.db")
    video_path = tmp_path / "fps.mp4"
    _write_synthetic_video(video_path, fps=4.0, total_frames=12, duplicate_until=1)
    video_bytes = video_path.read_bytes()

    # 按 target_fps=2.0、起止窗 0.5..2.0、最大 2 帧、PNG 格式
    res = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("clip.mp4", video_bytes, "video/mp4")},
        data={
            "mode": "target_fps",
            "target_fps": "2.0",
            "start_sec": "0.5",
            "end_sec": "2.0",
            "max_frames": "2",
            "dedup_enabled": "false",
            "image_format": "png",
        },
    )
    assert res.status_code == 202, res.text
    task_id = res.json()["task_id"]
    work()
    op = client.get(
        f"/api/v1/annotations/video-batches/{task_id}?project_id=project-1",
        headers=headers,
    ).json()
    assert op["state"] == "succeeded"
    assert op["result"]["extracted_frames"] == 2

    # 校验拒绝非法扩展名、超上限 max_frames、倒置时间窗、空文件
    bad_ext = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("not_video.txt", b"hello", "text/plain")},
    )
    assert bad_ext.status_code == 400

    bad_cap = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("clip.mp4", video_bytes, "video/mp4")},
        data={"max_frames": "2001"},
    )
    assert bad_cap.status_code == 400

    bad_window = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("clip.mp4", video_bytes, "video/mp4")},
        data={"start_sec": "2", "end_sec": "1"},
    )
    assert bad_window.status_code == 400

    empty_file = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("empty.mp4", BytesIO(b""), "video/mp4")},
    )
    assert empty_file.status_code == 400

    # 超出视频时长的时间窗无帧可抽时，后台任务进入 failed
    no_frames = client.post(
        "/api/v1/annotations/video-batches?project_id=project-1",
        headers=headers,
        files={"file": ("clip.mp4", video_bytes, "video/mp4")},
        data={"start_sec": "10.0"},
    )
    assert no_frames.status_code == 202
    work()
    failed_op = client.get(
        f"/api/v1/annotations/video-batches/{no_frames.json()['task_id']}?project_id=project-1",
        headers=headers,
    ).json()
    assert failed_op["state"] == "failed"
    assert "未抽取到可用图像帧" in (failed_op["error"] or "")
