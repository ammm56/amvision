"""实例分割显式栅格化转换为独立语义分割作业的集成测试。"""

from __future__ import annotations

from io import BytesIO
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.application.annotation_semantic_masks import inspect_mask, read_mask
from backend.service.application.project_bootstrap import (
    LocalProjectBootstrapService,
    ProjectBootstrapRequest,
)
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)


def _zip_images() -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for idx in range(2):
            img = Image.new("RGB", (64, 64), (30 + idx * 40, 60, 90))
            img_buf = BytesIO()
            img.save(img_buf, format="PNG")
            archive.writestr(f"seg_{idx}.png", img_buf.getvalue())
    return buf.getvalue()


def test_convert_instance_to_semantic_priority_and_independent_copy(tmp_path):
    """验证实例转语义严格按优先级覆盖重叠区域、保留背景 0、独立拷贝媒体且不伪造已通过状态。"""
    factory, storage, queue = create_test_runtime(tmp_path, database_name="inst-to-sem.db")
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
        worker_id="conv-worker",
    )

    def pump():
        QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
        while worker.run_once():
            pass

    client = TestClient(app)
    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="editor-1",
            scopes=(
                "projects:read",
                "annotations:read",
                "annotations:write",
                "annotations:review",
            ),
            project_ids=("project-1",),
        )
    )

    batch_res = client.post(
        "/api/v1/annotations/image-batches?project_id=project-1",
        headers=headers,
        files={"file": ("segs.zip", _zip_images(), "application/zip")},
    )
    assert batch_res.status_code == 201
    batch_id = batch_res.json()["image_batch_id"]

    job_res = client.post(
        "/api/v1/annotations/jobs",
        headers=headers,
        json={
            "request_id": "req-seg-src",
            "project_id": "project-1",
            "name": "inst-src",
            "task_type": "segmentation",
            "source_kind": "image_batch",
            "image_batch_id": batch_id,
            "rules": {
                "categories": [
                    {"id": 0, "name": "bg_obj", "color": "#3b82f6", "enabled": True, "description": ""},
                    {"id": 2, "name": "defect", "color": "#ef4444", "enabled": True, "description": ""},
                ]
            },
        },
    )
    assert job_res.status_code == 202
    src_job_id = job_res.json()["job_id"]
    pump()

    src_job = client.get(f"/api/v1/annotations/jobs/{src_job_id}", headers=headers).json()
    assert src_job["state"] == "available"
    samples = client.get(f"/api/v1/annotations/jobs/{src_job_id}/samples", headers=headers).json()["items"]
    s0 = samples[0]

    # sample-0 有两个高度重叠的实例：类别 0 (10..50, 10..50) 与类别 2 (20..40, 20..40)
    save0 = client.put(
        f"/api/v1/annotations/jobs/{src_job_id}/samples/{s0['id']}/draft",
        headers=headers,
        json={
            "expected_revision": s0["revision"],
            "expected_rules_revision": src_job["rules_revision"],
            "draft": {
                "disposition": "normal",
                "reason": "",
                "is_anomalous": None,
                "objects": [
                    {
                        "id": "poly-defect",
                        "category_id": 2,
                        "bbox": None,
                        "polygons": [[20.0, 20.0, 40.0, 20.0, 40.0, 40.0, 20.0, 40.0]],
                        "rle": None,
                        "keypoints": [],
                        "rotation": 0,
                    },
                    {
                        "id": "poly-bgobj",
                        "category_id": 0,
                        "bbox": None,
                        "polygons": [[10.0, 10.0, 50.0, 10.0, 50.0, 50.0, 10.0, 50.0]],
                        "rle": None,
                        "keypoints": [],
                        "rotation": 0,
                    },
                ],
            },
        },
    )
    assert save0.status_code == 200
    s0_v1 = save0.json()

    # 提交并审核通过 sample-0；sample-1 保持 unannotated
    assert (
        client.post(
            f"/api/v1/annotations/jobs/{src_job_id}/samples/{s0['id']}/review",
            headers=headers,
            json={
                "expected_revision": s0_v1["revision"],
                "expected_rules_revision": src_job["rules_revision"],
                "action": "submit",
            },
        ).status_code
        == 200
    )
    s0_pending = client.get(f"/api/v1/annotations/jobs/{src_job_id}/samples/{s0['id']}", headers=headers).json()
    assert (
        client.post(
            f"/api/v1/annotations/jobs/{src_job_id}/samples/{s0['id']}/review",
            headers=headers,
            json={
                "expected_revision": s0_pending["revision"],
                "expected_rules_revision": src_job["rules_revision"],
                "action": "approve",
            },
        ).status_code
        == 200
    )

    # 先保存一个历史版本，验证按 version_id 转换与按 scope="approved" 转换
    src_job = client.get(f"/api/v1/annotations/jobs/{src_job_id}", headers=headers).json()
    ver_res = client.post(
        f"/api/v1/annotations/jobs/{src_job_id}/versions",
        headers=headers,
        json={"request_id": "ver-1", "expected_revision": src_job["revision"], "description": "frozen"},
    )
    assert ver_res.status_code == 202
    pump()
    versions = client.get(f"/api/v1/annotations/jobs/{src_job_id}/versions", headers=headers).json()["items"]
    version_id = versions[0]["id"]

    # 转换时设定 category_priority=[2, 0]（defect 优先级高于 bg_obj），尽管 bg_obj 在数组后方
    src_job = client.get(f"/api/v1/annotations/jobs/{src_job_id}", headers=headers).json()
    conv_res = client.post(
        f"/api/v1/annotations/jobs/{src_job_id}/convert-to-semantic",
        headers=headers,
        json={
            "request_id": "conv-req-1",
            "name": "sem-derived",
            "source_version_id": version_id,
            "scope": "approved",
            "category_priority": [2, 0],
            "expected_revision": src_job["revision"],
        },
    )
    assert conv_res.status_code == 202
    target_job_id = conv_res.json()["job_id"]

    # 同 request_id 幂等返回相同 job_id 与 task_id
    dup_res = client.post(
        f"/api/v1/annotations/jobs/{src_job_id}/convert-to-semantic",
        headers=headers,
        json={
            "request_id": "conv-req-1",
            "name": "sem-derived",
            "source_version_id": version_id,
            "scope": "approved",
            "category_priority": [2, 0],
            "expected_revision": src_job["revision"],
        },
    )
    assert dup_res.status_code == 202
    assert dup_res.json() == conv_res.json()

    pump()

    target_job = client.get(f"/api/v1/annotations/jobs/{target_job_id}", headers=headers).json()
    assert target_job["task_type"] == "semantic-segmentation"
    assert target_job["state"] == "available", f"prep failed: {target_job.get('preparation')}"
    assert target_job["source"]["kind"] == "instance_segmentation_conversion"

    # scope="approved" 仅包含 sample-0，且初始状态不得伪造 approved
    target_samples = client.get(
        f"/api/v1/annotations/jobs/{target_job_id}/samples", headers=headers
    ).json()["items"]
    assert len(target_samples) == 1
    ts0 = target_samples[0]
    assert ts0["status"] == "draft"
    mask_meta = ts0["draft"]["semantic_mask"]
    assert mask_meta["encoding"] == "uint16le-gzip-v1"
    assert set(mask_meta["category_ids"]) == {0, 2}

    # 读取底层 uint16 掩膜：验证背景=0、外环=1(0+1)、中心重叠区=3(2+1)
    with annotation_transaction(factory) as repo:
        db_src = repo.sample(src_job_id, s0["id"])
        db_dst = repo.sample(target_job_id, ts0["id"])
    assert db_dst["image_key"] != db_src["image_key"]
    assert storage.resolve(db_dst["image_key"]).is_file()

    gz = read_mask(storage, db_dst, mask_meta["sha256"])
    parsed, raw = inspect_mask(gz, 64, 64)
    assert parsed.sha256 == mask_meta["sha256"]
    arr = np.frombuffer(raw, dtype="<u2").reshape(64, 64)
    assert int(arr[5, 5]) == 0          # 背景
    assert int(arr[15, 15]) == 1        # category_id 0 -> pixel 1
    assert int(arr[30, 30]) == 3        # category_id 2 -> pixel 3（覆盖重叠区域）

    # 再反向验证：对已生成的语义分割作业调用转换应被拒绝
    bad_type = client.post(
        f"/api/v1/annotations/jobs/{target_job_id}/convert-to-semantic",
        headers=headers,
        json={
            "request_id": "conv-bad-type",
            "name": "bad",
            "expected_revision": target_job["revision"],
        },
    )
    assert bad_type.status_code == 400
