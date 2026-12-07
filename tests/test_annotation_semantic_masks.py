"""语义分割浏览器传输、受管资产及数据集发布的像素往返验证。"""

from gzip import compress, decompress
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image

from backend.contracts.annotations import CreateJob, SEMANTIC_IGNORE
from backend.service.application.annotation_semantic_masks import inspect_mask
from backend.service.application.annotations import AnnotationService
from backend.service.application.errors import InvalidRequestError
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import build_bearer_headers, issue_test_user_token
from tests.test_dataset_import_api import (
    _build_coco_zip_bytes,
    _build_dataset_read_headers,
    _build_dataset_write_headers,
    _create_test_client,
    _run_import_worker_once,
)


@pytest.mark.parametrize("payload", [b"bad", compress(b"123"), compress(b"12") + compress(b"34"), compress(b"1" * 50000)])
def test_mask_rejects_invalid_dimensions_and_members(payload):
    """拒绝无效压缩、尺寸不符、多 GZIP 成员和超额解压。"""
    with pytest.raises(InvalidRequestError):
        inspect_mask(payload, 1, 1)


def test_semantic_mask_review_snapshot_publication_and_reopen(tmp_path):
    """实际 SQLite、队列和 API 往返验证背景、稀疏类别、孔洞、ignore 和不可变版本。"""
    client, factory, storage, queue = _create_test_client(tmp_path, enable_queue_outbox_dispatcher=False)
    with client:
        imported = client.post(
            "/api/v1/datasets/imports", headers=_build_dataset_write_headers(),
            data={"project_id": "project-1", "dataset_id": "semantic-source", "task_type": "detection"},
            files={"package": ("coco.zip", _build_coco_zip_bytes(), "application/zip")},
        ).json()
        _run_import_worker_once(session_factory=factory, dataset_storage=storage, queue_backend=queue)
        dataset_read = _build_dataset_read_headers()
        source_id = client.get("/api/v1/datasets/imports/" + imported["dataset_import_id"], headers=dataset_read).json()["dataset_version_id"]
        service = AnnotationService(factory, storage)
        worker = DatasetWorkspaceQueueWorker(session_factory=factory, dataset_storage=storage, queue_backend=queue, worker_id="semantic-mask-test")
        dispatcher = QueueOutboxDispatcher(session_factory=factory, queue_backend=queue)
        editor = build_bearer_headers(issue_test_user_token(
            factory, username="semantic-editor", scopes=("annotations:read", "annotations:write", "annotations:review"), project_ids=("project-1",),
        ))
        read_only = build_bearer_headers(issue_test_user_token(
            factory, username="semantic-reader", scopes=("annotations:read",), project_ids=("project-1",),
        ))
        outsider = build_bearer_headers(issue_test_user_token(
            factory, username="semantic-outsider", scopes=("annotations:read",), project_ids=("project-2",),
        ))
        rules = {"categories": [{"id": 7, "name": "part"}, {"id": 4095, "name": "defect"}]}

        def run(task_id):
            """驱动真实工作进程并读取已登记结果。"""
            dispatcher.dispatch_once()
            assert worker.run_once()
            task = service.jobs.tasks.get_task(task_id).task
            assert task.state == "succeeded", task.error_message
            return task.result

        def create(source, *, copy=False):
            """创建语义分割作业并准备选定数据集样本。"""
            created = service.create(CreateJob(
                request_id=str(uuid4()), project_id="project-1", name="索引掩膜", task_type="semantic-segmentation",
                source_kind="dataset_version_snapshot", dataset_version_id=source, copy_annotations=copy, rules=rules,
            ), "editor")
            run(created["task_id"])
            job_id = created["job_id"]
            base = f"/api/v1/annotations/jobs/{job_id}"
            sample = client.get(base + "/samples", headers=editor).json()["items"][0]
            return job_id, base + "/samples/" + sample["id"], sample

        def operation(job_id, name, **config):
            """以当前作业修订提交不可变版本操作。"""
            request_id = str(uuid4())
            revision = service.get(job_id)["revision"]
            return run(service.submit(job_id, name, request_id, {"request_id": request_id, "expected_revision": revision, **config}, "editor").task_id)

        assert "semantic-segmentation" in client.get("/api/v1/annotations/capabilities", headers=read_only).json()["task_types"]
        job, sample_url, sample = create(source_id)
        mask_url = sample_url + "/semantic-mask"
        pixels = np.zeros((sample["height"], sample["width"]), dtype="<u2")
        pixels[2:8, 3:9] = 8
        pixels[4:6, 5:7] = 0
        pixels[6:9, 10:13] = 4096
        pixels[12, 9:13] = SEMANTIC_IGNORE
        original = pixels.tobytes()

        def save(array, revision, *, headers=editor):
            """使用和浏览器一致的 GZIP 二进制提交。"""
            return client.put(mask_url, params={"expected_revision": revision, "expected_rules_revision": 1},
                              content=compress(array.tobytes()), headers={**headers, "Content-Type": "application/gzip"})

        pixels[0, 0] = 11
        assert save(pixels, 0).status_code == 400
        pixels[0, 0] = 0
        assert save(pixels, 0, headers=read_only).status_code == 403
        response = save(pixels, 0)
        assert response.status_code == 200, response.text
        saved = response.json()
        mask = saved["draft"]["semantic_mask"]
        assert mask["sha256"] == sha256(original).hexdigest()
        assert mask["category_ids"] == [7, 4095]
        assert mask["valid_pixels"] == pixels.size - 4
        assert client.get(mask_url, headers=outsider).status_code == 404
        assert decompress(client.get(mask_url, headers=read_only).content) == original
        assert save(pixels, 0).status_code == 409

        def approve(url, revision):
            """先提交原始修订，再复核该草稿。"""
            for action in ("submit", "approve"):
                review = client.post(url + "/review", headers=editor, json={
                    "expected_revision": revision, "expected_rules_revision": 1, "action": action,
                })
                assert review.status_code == 200, review.text
                revision = review.json()["revision"]
            return revision

        revision = approve(sample_url, saved["revision"])
        version = operation(job, "version", description="保留孔洞")
        pixels.fill(0)
        edited = save(pixels, revision)
        assert edited.status_code == 200, edited.text
        replacement = operation(job, "version", description="整图背景")
        comparison = client.get(f"/api/v1/annotations/jobs/{job}/versions/{version['version_id']}/compare/{replacement['version_id']}", headers=editor).json()
        assert comparison["items"][0]["mask_changed"]

        published = operation(job, "publish", version_id=version["version_id"], dataset_id="indexed-semantics", mode="approved", train_ratio=1)
        published_id = published["dataset_version_id"]
        dataset_url = f"/api/v1/datasets/indexed-semantics/versions/{published_id}/samples"
        detail = client.get(dataset_url, headers=dataset_read).json()["items"][0]
        png = client.get(f"{dataset_url}/{detail['sample_id']}/image?asset=mask", headers=dataset_read)
        assert png.status_code == 200, png.text
        with Image.open(BytesIO(png.content)) as image:
            assert np.asarray(image, dtype="<u2").tobytes() == original

        operation(job, "restore", version_id=version["version_id"])
        assert decompress(client.get(mask_url, headers=read_only).content) == original
        reopened_job, reopened_url, reopened = create(published_id, copy=True)
        assert reopened["draft"]["semantic_mask"] == mask
        assert decompress(client.get(reopened_url + "/semantic-mask", headers=read_only).content) == original
        approve(reopened_url, reopened["revision"])
        reopened_version = operation(reopened_job, "version")
        operation(reopened_job, "publish", version_id=reopened_version["version_id"], dataset_id="indexed-semantic-preserved", mode="preserve_source", train_ratio=1)
