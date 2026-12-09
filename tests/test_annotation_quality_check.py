"""作业级标注质量预检领域逻辑与 REST API 测试。"""

from __future__ import annotations

from io import BytesIO
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.contracts.annotations import QualityCheckRequest
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.application.project_bootstrap import (
    LocalProjectBootstrapService,
    ProjectBootstrapRequest,
)
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.domain.annotation_quality import analyze_job_quality
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)


def _zip_two_images() -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for idx in range(2):
            img = Image.new("RGB", (200, 200), (40 + idx * 30, 80, 120))
            img_buf = BytesIO()
            img.save(img_buf, format="PNG")
            archive.writestr(f"sample_{idx}.png", img_buf.getvalue())
    return buf.getvalue()


def test_quality_domain_detects_duplicates_tiny_disabled_and_obb_overlap():
    """验证重复高 IoU 框（含轴对齐与旋转框）、极小目标、禁用类别与空类别告警。"""
    det_job = {
        "id": "j-det",
        "task_type": "detection",
        "rules": {
            "categories": [
                {"id": 0, "name": "bolt", "color": "#3385ff", "enabled": True, "description": ""},
                {"id": 1, "name": "nut", "color": "#22c55e", "enabled": True, "description": ""},
                {"id": 2, "name": "legacy", "color": "#f59e0b", "enabled": False, "description": ""},
            ],
            "keypoint_names": [],
            "skeleton": [],
            "instructions": "",
        },
    }
    samples = [
        {
            "id": "s-0",
            "ordinal": 0,
            "file_name": "a.png",
            "width": 200,
            "height": 200,
            "status": "annotated",
            "draft": {
                "disposition": "normal",
                "reason": "",
                "is_anomalous": None,
                "objects": [
                    {"id": "o1", "category_id": 0, "bbox": [20, 20, 60, 60], "polygons": [], "rle": None, "keypoints": [], "rotation": 0},
                    # 几乎完全重合的同类重复框
                    {"id": "o2", "category_id": 0, "bbox": [21, 20, 60, 60], "polygons": [], "rle": None, "keypoints": [], "rotation": 0},
                    # 极小框（2x3=6 px^2）
                    {"id": "o3", "category_id": 0, "bbox": [120, 120, 2, 3], "polygons": [], "rle": None, "keypoints": [], "rotation": 0},
                    # 引用已禁用类别（阻断）
                    {"id": "o4", "category_id": 2, "bbox": [140, 140, 20, 20], "polygons": [], "rle": None, "keypoints": [], "rotation": 0},
                ],
            },
        },
        {
            "id": "s-1",
            "ordinal": 1,
            "file_name": "b.png",
            "width": 200,
            "height": 200,
            "status": "unannotated",
            "draft": {"disposition": "normal", "reason": "", "is_anomalous": None, "objects": []},
        },
    ]

    report = analyze_job_quality(det_job, samples, QualityCheckRequest(iou_threshold=0.85))
    codes = [item["code"] for item in report["issues"]]
    assert report["summary"]["passed"] is False
    assert report["summary"]["blocking_count"] == 1
    assert "invalid_category" in codes
    assert "duplicate_overlap" in codes
    assert "tiny_object" in codes
    assert "zero_sample_category" in codes
    assert "unannotated_samples" in codes

    dup = next(item for item in report["issues"] if item["code"] == "duplicate_overlap")
    assert dup["object_id"] == "o2"
    assert dup["metrics"]["iou"] >= 0.9

    # 作用域切为 annotated 时只检查 s-0，且移除 unannotated_samples 告警
    annotated_report = analyze_job_quality(det_job, samples, QualityCheckRequest(scope="annotated"))
    assert annotated_report["summary"]["checked_samples"] == 1
    assert all(item["code"] != "unannotated_samples" for item in annotated_report["issues"])

    # 验证旋转框 OBB 重叠 IoU 计算
    obb_job = {
        "id": "j-obb",
        "task_type": "obb",
        "rules": {
            "categories": [{"id": 0, "name": "pin", "color": "#3385ff", "enabled": True, "description": ""}],
            "keypoint_names": [],
            "skeleton": [],
            "instructions": "",
        },
    }
    obb_samples = [
        {
            "id": "s-0",
            "ordinal": 0,
            "file_name": "obb.png",
            "width": 200,
            "height": 200,
            "status": "annotated",
            "draft": {
                "disposition": "normal",
                "reason": "",
                "is_anomalous": None,
                "objects": [
                    {"id": "r1", "category_id": 0, "bbox": [50, 50, 80, 30], "polygons": [], "rle": None, "keypoints": [], "rotation": 35},
                    {"id": "r2", "category_id": 0, "bbox": [51, 50, 80, 30], "polygons": [], "rle": None, "keypoints": [], "rotation": 35},
                ],
            },
        }
    ]
    obb_report = analyze_job_quality(obb_job, obb_samples, QualityCheckRequest(iou_threshold=0.9))
    assert any(item["code"] == "duplicate_overlap" for item in obb_report["issues"])


def test_quality_domain_anomaly_missing_region_blocking():
    """异常检测启用必填缺陷区域规则时，缺区异常样本产生阻断项。"""
    job = {
        "id": "j-anom",
        "task_type": "anomaly",
        "rules": {
            "categories": [{"id": 0, "name": "scratch", "color": "#ef4444", "enabled": True, "description": ""}],
            "keypoint_names": [],
            "skeleton": [],
            "instructions": "",
            "anomaly_region_required": True,
        },
    }
    samples = [
        {
            "id": "s-0",
            "ordinal": 0,
            "file_name": "a.png",
            "width": 100,
            "height": 100,
            "status": "annotated",
            "draft": {"disposition": "normal", "reason": "", "is_anomalous": True, "objects": []},
        }
    ]
    report = analyze_job_quality(job, samples)
    assert report["summary"]["passed"] is False
    assert report["issues"][0]["code"] == "anomaly_missing_region"


def test_quality_check_api_endpoint_and_project_isolation(tmp_path):
    """验证 POST /quality-check 接口返回正确报告并拒绝跨项目访问。"""
    factory, storage, queue = create_test_runtime(tmp_path, database_name="quality-api.db")
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage

    LocalProjectBootstrapService(session_factory=factory, dataset_storage=storage).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )
    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="qc-worker",
    )

    client = TestClient(app)
    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="annotator-1",
            scopes=("projects:read", "annotations:read", "annotations:write"),
            project_ids=("project-1",),
        )
    )
    up = client.post(
        "/api/v1/annotations/image-batches?project_id=project-1",
        headers=headers,
        files={"file": ("imgs.zip", _zip_two_images(), "application/zip")},
    )
    assert up.status_code == 201
    batch_id = up.json()["image_batch_id"]

    created = client.post(
        "/api/v1/annotations/jobs",
        headers=headers,
        json={
            "request_id": "req-qc-1",
            "project_id": "project-1",
            "name": "qc-det",
            "task_type": "detection",
            "source_kind": "image_batch",
            "image_batch_id": batch_id,
            "rules": {
                "categories": [
                    {"id": 0, "name": "bolt", "color": "#3385ff", "enabled": True, "description": ""}
                ]
            },
        },
    )
    assert created.status_code == 202
    job_id = created.json()["job_id"]

    QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
    assert worker.run_once()

    job_res = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=headers)
    assert job_res.json()["state"] == "available"
    sample0 = client.get(f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers).json()["items"][0]

    save_res = client.put(
        f"/api/v1/annotations/jobs/{job_id}/samples/{sample0['id']}/draft",
        headers=headers,
        json={
            "expected_revision": sample0["revision"],
            "expected_rules_revision": job_res.json()["rules_revision"],
            "draft": {
                "disposition": "normal",
                "reason": "",
                "is_anomalous": None,
                "objects": [
                    {"id": "b1", "category_id": 0, "bbox": [10, 10, 80, 80], "polygons": [], "rle": None, "keypoints": [], "rotation": 0},
                    {"id": "b2", "category_id": 0, "bbox": [11, 10, 80, 80], "polygons": [], "rle": None, "keypoints": [], "rotation": 0},
                ],
            },
        },
    )
    assert save_res.status_code == 200

    qc_res = client.post(
        f"/api/v1/annotations/jobs/{job_id}/quality-check",
        headers=headers,
        json={"iou_threshold": 0.85, "min_area_px": 16.0, "min_edge_px": 4.0, "scope": "all"},
    )
    assert qc_res.status_code == 200
    payload = qc_res.json()
    assert payload["summary"]["passed"] is True
    assert payload["summary"]["total_objects"] == 2
    assert any(issue["code"] == "duplicate_overlap" for issue in payload["issues"])

    # 无权访问其他项目的用户看到 404
    other_headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="other-user",
            scopes=("annotations:read",),
            project_ids=("project-other",),
        )
    )
    denied = client.post(
        f"/api/v1/annotations/jobs/{job_id}/quality-check",
        headers=other_headers,
        json={},
    )
    assert denied.status_code == 404
