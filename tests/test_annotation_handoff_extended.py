"""路线 3B 测试：obb（YOLO-OBB ZIP）与 semantic-segmentation（索引 PNG 掩膜 ZIP）外部交接往返。"""

from __future__ import annotations

import json
from gzip import compress
from io import BytesIO
from zipfile import ZipFile

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.contracts.annotation_handoff import (
    OBB_HANDOFF_FORMAT,
    SEMANTIC_HANDOFF_FORMAT,
)
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.application.annotation_semantic_masks import inspect_mask
from backend.service.application.project_bootstrap import (
    LocalProjectBootstrapService,
    ProjectBootstrapRequest,
)
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.domain.annotation_obb import corners
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)


def _zip_two_images(width: int = 80, height: int = 60) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for idx, color in enumerate(((40, 60, 80), (90, 110, 130)), 1):
            img = Image.new("RGB", (width, height), color)
            img_buf = BytesIO()
            img.save(img_buf, format="PNG")
            archive.writestr(f"sample_{idx}.png", img_buf.getvalue())
    return buf.getvalue()


def _runtime(tmp_path, db_name: str):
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
        worker_id="handoff-ext-worker",
    )

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once() is True

    client = TestClient(app)
    token = issue_test_user_token(
        factory,
        username="handoff-writer",
        scopes=(
            "annotations:read",
            "annotations:write",
            "annotations:review",
            "annotations:manage",
        ),
        project_ids=("project-1",),
    )
    headers = build_bearer_headers(token)
    return client, headers, work, storage


def _upload_and_create_job(client, headers, work, *, task_type: str, req_prefix: str):
    up = client.post(
        "/api/v1/annotations/image-batches?project_id=project-1",
        headers=headers,
        files={"file": ("imgs.zip", _zip_two_images(), "application/zip")},
    )
    assert up.status_code == 201
    batch_id = up.json()["image_batch_id"]
    create = client.post(
        "/api/v1/annotations/jobs",
        headers=headers,
        json={
            "request_id": f"{req_prefix}-job",
            "project_id": "project-1",
            "name": f"{task_type}-handoff",
            "task_type": task_type,
            "source_kind": "image_batch",
            "image_batch_id": batch_id,
            "rules": {
                "categories": [
                    {"id": 0, "name": "bolt", "color": "#3385ff", "enabled": True},
                    {"id": 1, "name": "nut", "color": "#22c55e", "enabled": True},
                ],
                "instructions": "",
                "keypoint_names": [],
                "skeleton": [],
            },
        },
    )
    assert create.status_code == 202
    job_id = create.json()["job_id"]
    work()
    job = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=headers).json()
    samples = client.get(f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers).json()["items"]
    return job, samples


def test_obb_yolo_handoff_roundtrip_and_validation(tmp_path):
    """验证 OBB YOLO-OBB ZIP 导出、无变更识别、修改/新增预览、非法几何拦截与 CAS 应用。"""
    client, headers, work, _ = _runtime(tmp_path, "obb-handoff.db")
    job, samples = _upload_and_create_job(client, headers, work, task_type="obb", req_prefix="obb")
    job_id = job["id"]
    s1 = samples[0]

    # 给样本 1 保存旋转框并提交+通过，保存不可变版本 v1
    saved = client.put(
        f"/api/v1/annotations/jobs/{job_id}/samples/{s1['id']}/draft",
        headers=headers,
        json={
            "expected_revision": s1["revision"],
            "expected_rules_revision": job["rules_revision"],
            "draft": {
                "objects": [
                    {
                        "id": "obb-1",
                        "category_id": 0,
                        "bbox": [20.0, 15.0, 30.0, 12.0],
                        "polygons": [],
                        "rle": None,
                        "keypoints": [],
                        "rotation": 25.0,
                    }
                ],
                "disposition": "normal",
                "reason": "",
                "is_anomalous": None,
            },
        },
    )
    assert saved.status_code == 200
    sub = client.post(
        f"/api/v1/annotations/jobs/{job_id}/samples/{s1['id']}/review",
        headers=headers,
        json={"action": "submit", "expected_revision": saved.json()["revision"], "expected_rules_revision": job["rules_revision"], "reason": ""},
    )
    assert sub.status_code == 200
    app_res = client.post(
        f"/api/v1/annotations/jobs/{job_id}/samples/{s1['id']}/review",
        headers=headers,
        json={"action": "approve", "expected_revision": sub.json()["revision"], "expected_rules_revision": job["rules_revision"], "reason": ""},
    )
    assert app_res.status_code == 200

    job_latest = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=headers).json()
    ver_req = client.post(
        f"/api/v1/annotations/jobs/{job_id}/versions",
        headers=headers,
        json={"request_id": "obb-v1", "expected_revision": job_latest["revision"], "description": "v1"},
    )
    assert ver_req.status_code == 202
    work()
    version = client.get(f"/api/v1/annotations/jobs/{job_id}/versions", headers=headers).json()["items"][0]
    job = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=headers).json()

    # 导出 YOLO-OBB 交接包
    hoff_req = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs",
        headers=headers,
        json={"request_id": "obb-h1", "expected_revision": job["revision"], "version_id": version["id"], "sample_ids": []},
    )
    assert hoff_req.status_code == 202
    hoff_id = hoff_req.json()["task_id"]
    work()

    history = client.get(f"/api/v1/annotations/jobs/{job_id}/handoffs", headers=headers).json()["items"]
    assert history[0]["format"] == "yolo-obb-zip"

    dl = client.get(f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/download", headers=headers)
    assert dl.status_code == 200
    orig_zip_bytes = dl.content
    with ZipFile(BytesIO(orig_zip_bytes)) as archive:
        names = set(archive.namelist())
        assert {"classes.txt", "labels/00001.txt", "labels/00002.txt", "annotation-handoff.json"} <= names
        manifest = json.loads(archive.read("annotation-handoff.json"))
        assert manifest["format_id"] == OBB_HANDOFF_FORMAT
        assert archive.read("classes.txt").decode("utf-8").splitlines() == ["bolt", "nut"]
        files_map = {name: archive.read(name) for name in archive.namelist()}

    # 1) 原样回传应判定为 unchanged
    same_prev = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/return-preview",
        headers=headers,
        files={"file": ("return.zip", orig_zip_bytes, "application/zip")},
    )
    assert same_prev.status_code == 200, same_prev.text
    assert all(row["state"] == "unchanged" for row in same_prev.json()["rows"])

    # 2) 非矩形梯形回传应返回 invalid
    bad_buf = BytesIO()
    with ZipFile(bad_buf, "w") as out_zip:
        for k, v in files_map.items():
            if k == "labels/00001.txt":
                out_zip.writestr(k, "0 0.1 0.1 0.5 0.1 0.8 0.6 0.1 0.4\n")
            else:
                out_zip.writestr(k, v)
    bad_prev = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/return-preview",
        headers=headers,
        files={"file": ("bad.zip", bad_buf.getvalue(), "application/zip")},
    )
    assert bad_prev.status_code == 200
    bad_rows = {row["sample_id"]: row for row in bad_prev.json()["rows"]}
    assert bad_rows[samples[0]["id"]]["state"] == "invalid"

    # 3) 修改 sample-0、新增 sample-1，再预览并应用
    new_pts_1 = corners([18.0, 14.0, 26.0, 10.0], -15.0)
    new_line_1 = "1 " + " ".join(f"{val:.6f}" for px, py in new_pts_1 for val in (px / 80.0, py / 60.0)) + "\n"
    new_pts_2 = corners([10.0, 12.0, 20.0, 16.0], 10.0)
    new_line_2 = "0 " + " ".join(f"{val:.6f}" for px, py in new_pts_2 for val in (px / 80.0, py / 60.0)) + "\n"

    edited_buf = BytesIO()
    with ZipFile(edited_buf, "w") as out_zip:
        for k, v in files_map.items():
            if k == "labels/00001.txt":
                out_zip.writestr(k, new_line_1)
            elif k == "labels/00002.txt":
                out_zip.writestr(k, new_line_2)
            else:
                out_zip.writestr(k, v)

    prev = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/return-preview",
        headers=headers,
        files={"file": ("edited.zip", edited_buf.getvalue(), "application/zip")},
    )
    assert prev.status_code == 200, prev.text
    prev_json = prev.json()
    rows_by_id = {row["sample_id"]: row for row in prev_json["rows"]}
    assert rows_by_id[samples[0]["id"]]["state"] == "ready"
    assert rows_by_id[samples[0]["id"]]["modified"] == 1
    assert rows_by_id[samples[1]["id"]]["state"] == "ready"
    assert rows_by_id[samples[1]["id"]]["added"] == 1

    apply_res = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/returns/{prev_json['preview_id']}/apply",
        headers=headers,
        json={
            "request_id": "obb-apply-1",
            "expected_revision": prev_json["expected_revision"],
            "sample_ids": [samples[0]["id"], samples[1]["id"]],
        },
    )
    assert apply_res.status_code == 200
    assert apply_res.json()["applied"] == 2

    updated_s1 = client.get(f"/api/v1/annotations/jobs/{job_id}/samples/{samples[0]['id']}", headers=headers).json()
    assert updated_s1["status"] == "draft"
    assert updated_s1["draft"]["objects"][0]["category_id"] == 1
    assert abs(updated_s1["draft"]["objects"][0]["rotation"] - (-15.0)) < 0.05


def test_semantic_mask_png_handoff_roundtrip_and_validation(tmp_path):
    """验证语义分割索引 PNG ZIP 导出、无变更、像素级修改预览与掩膜原子写回。"""
    client, headers, work, _storage = _runtime(tmp_path, "semantic-handoff.db")
    job, samples = _upload_and_create_job(client, headers, work, task_type="semantic-segmentation", req_prefix="sem")
    job_id = job["id"]
    s1 = samples[0]

    # 给样本 1 上传 GZIP uint16 掩膜（前景类别 0 -> 像素 1，Ignore -> 65535）并保存草稿
    arr = np.zeros((60, 80), dtype="<u2")
    arr[5:15, 5:15] = 1
    arr[20:25, 20:25] = 65535
    gz = compress(arr.tobytes(), compresslevel=1, mtime=0)
    up_mask = client.put(
        f"/api/v1/annotations/jobs/{job_id}/samples/{s1['id']}/semantic-mask",
        params={"expected_revision": s1["revision"], "expected_rules_revision": job["rules_revision"]},
        headers={**headers, "Content-Type": "application/gzip"},
        content=gz,
    )
    assert up_mask.status_code == 200, up_mask.text

    job_latest = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=headers).json()
    ver_req = client.post(
        f"/api/v1/annotations/jobs/{job_id}/versions",
        headers=headers,
        json={"request_id": "sem-v1", "expected_revision": job_latest["revision"], "description": "v1"},
    )
    assert ver_req.status_code == 202
    work()
    version = client.get(f"/api/v1/annotations/jobs/{job_id}/versions", headers=headers).json()["items"][0]
    job = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=headers).json()

    # 导出语义掩膜 ZIP
    hoff_req = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs",
        headers=headers,
        json={"request_id": "sem-h1", "expected_revision": job["revision"], "version_id": version["id"], "sample_ids": []},
    )
    assert hoff_req.status_code == 202
    hoff_id = hoff_req.json()["task_id"]
    work()

    history = client.get(f"/api/v1/annotations/jobs/{job_id}/handoffs", headers=headers).json()["items"]
    assert history[0]["format"] == "semantic-mask-zip"

    dl = client.get(f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/download", headers=headers)
    assert dl.status_code == 200
    orig_zip_bytes = dl.content
    with ZipFile(BytesIO(orig_zip_bytes)) as archive:
        manifest = json.loads(archive.read("annotation-handoff.json"))
        assert manifest["format_id"] == SEMANTIC_HANDOFF_FORMAT
        palette = json.loads(archive.read("palette.json"))
        assert palette["bit_depth"] == 8
        assert palette["ignore_index"] == 255
        files_map = {name: archive.read(name) for name in archive.namelist()}

    # 1) 原样回传应判定 unchanged
    same_prev = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/return-preview",
        headers=headers,
        files={"file": ("same.zip", orig_zip_bytes, "application/zip")},
    )
    assert same_prev.status_code == 200
    assert all(row["state"] == "unchanged" for row in same_prev.json()["rows"])

    # 2) 准备合法修改的 sample-1 掩膜像素（写入 4x4 类别 nut=像素2 及 2 个 ignore=255）
    edited_mask = Image.open(BytesIO(files_map["masks/00002.png"]))
    edited_arr = np.asarray(edited_mask, dtype=np.uint8).copy()
    edited_arr[10:14, 10:14] = 2
    edited_arr[0, 0] = 255
    edited_arr[0, 1] = 255

    # 3) 包含未定义类别索引 99 的掩膜应被拒绝为 invalid（在应用修订前检查）
    invalid_arr = edited_arr.copy()
    invalid_arr[5, 5] = 99
    bad_png_buf = BytesIO()
    Image.fromarray(invalid_arr, mode="L").save(bad_png_buf, format="PNG")
    bad_buf = BytesIO()
    with ZipFile(bad_buf, "w") as out_zip:
        for k, v in files_map.items():
            out_zip.writestr(k, bad_png_buf.getvalue() if k == "masks/00002.png" else v)
    bad_prev = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/return-preview",
        headers=headers,
        files={"file": ("bad-mask.zip", bad_buf.getvalue(), "application/zip")},
    )
    assert bad_prev.status_code == 200
    assert {r["sample_id"]: r for r in bad_prev.json()["rows"]}[samples[1]["id"]]["state"] == "invalid"

    # 4) 合法修改预览并应用到草稿
    new_png = Image.fromarray(edited_arr, mode="P")
    new_png.putpalette(edited_mask.getpalette())
    png_buf = BytesIO()
    new_png.save(png_buf, format="PNG")

    edited_buf = BytesIO()
    with ZipFile(edited_buf, "w") as out_zip:
        for k, v in files_map.items():
            out_zip.writestr(k, png_buf.getvalue() if k == "masks/00002.png" else v)

    prev = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/return-preview",
        headers=headers,
        files={"file": ("edited-mask.zip", edited_buf.getvalue(), "application/zip")},
    )
    assert prev.status_code == 200, prev.text
    prev_json = prev.json()
    rows_by_id = {row["sample_id"]: row for row in prev_json["rows"]}
    assert rows_by_id[samples[0]["id"]]["state"] == "unchanged"
    assert rows_by_id[samples[1]["id"]]["state"] == "ready"
    assert rows_by_id[samples[1]["id"]]["changed_pixels"] == 18

    apply_res = client.post(
        f"/api/v1/annotations/jobs/{job_id}/handoffs/{hoff_id}/returns/{prev_json['preview_id']}/apply",
        headers=headers,
        json={
            "request_id": "sem-apply-1",
            "expected_revision": prev_json["expected_revision"],
            "sample_ids": [samples[1]["id"]],
        },
    )
    assert apply_res.status_code == 200
    assert apply_res.json()["applied"] == 1

    # 校验磁盘受管语义掩膜写入且可被 inspect_mask 读取
    applied_dl = client.get(
        f"/api/v1/annotations/jobs/{job_id}/samples/{samples[1]['id']}/semantic-mask",
        headers=headers,
    )
    assert applied_dl.status_code == 200
    decoded_meta, raw = inspect_mask(applied_dl.content, 80, 60)
    assert decoded_meta.category_ids == [1]
    assert decoded_meta.valid_pixels == 80 * 60 - 2
    assert int(np.frombuffer(raw, dtype="<u2")[0]) == 65535
