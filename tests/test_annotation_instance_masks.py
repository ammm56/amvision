"""实例分割的多区域、孔洞、COCO RLE 和版本往返验证。"""

from uuid import uuid4

import numpy as np
import pytest
from pycocotools import mask as coco_mask

from backend.contracts.annotations import AnnotationObject, CreateJob, SaveDraft, Review
from backend.service.application.annotation_instance_masks import dataset_instance, instance_mask
from backend.service.application.annotation_sources import source_draft
from backend.service.application.annotations import AnnotationService
from backend.service.application.errors import InvalidRequestError
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.domain.datasets.dataset_version import serialize_dataset_annotation
from backend.service.infrastructure.persistence.annotation_repository import annotation_transaction
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.test_dataset_import_api import (
    _build_coco_zip_bytes,
    _build_dataset_read_headers,
    _build_dataset_write_headers,
    _create_test_client,
    _run_import_worker_once,
)


def indexed_object():
    """提供有两个区域和一个孔洞的同一实例。"""
    return AnnotationObject(
        id="defect", category_id=7,
        polygons=[[1, 1, 8, 1, 8, 8, 1, 8], [10, 2, 13, 2, 13, 5, 10, 5]],
        holes=[[3, 3, 5, 3, 5, 5, 3, 5]],
    )


def test_multiregion_hole_and_imported_rle_materialization():
    """编辑图形和来源压缩 RLE 物化后逐像素相同。"""
    obj = indexed_object()
    pixels = instance_mask(obj, 15, 9)
    assert int(pixels.sum()) == 54 and not pixels[3, 4] and not pixels[4, 9]
    assert pixels[6, 6] and pixels[2, 11]
    annotation = dataset_instance(obj, "instance", 15, 9)
    assert annotation.bbox_xywh == (1, 1, 12, 7)
    assert annotation.area == 54
    assert np.array_equal(coco_mask.decode(annotation.segmentation), pixels)
    plain = obj.model_copy(update={"holes": [], "polygons": obj.polygons[:1]})
    assert dataset_instance(plain, "plain", 15, 9).segmentation == plain.polygons
    encoded = serialize_dataset_annotation(annotation)
    assert source_draft([encoded])["objects"][0]["holes"] == obj.holes
    encoded["metadata"] = {}
    imported = AnnotationObject.model_validate(source_draft([encoded])["objects"][0])
    assert np.array_equal(instance_mask(imported, 15, 9), pixels)
    with pytest.raises(InvalidRequestError, match="内部"):
        instance_mask(obj.model_copy(update={"holes": [[8, 3, 9, 3, 9, 5, 8, 5]]}), 15, 9)


def test_instance_segmentation_can_reopen_published_version(tmp_path):
    """真实持久化任务固定原像素，并将发布版本重新读成可编辑草稿。"""
    client, factory, storage, queue = _create_test_client(tmp_path, enable_queue_outbox_dispatcher=False)
    service = AnnotationService(factory, storage)
    worker = DatasetWorkspaceQueueWorker(session_factory=factory, dataset_storage=storage, queue_backend=queue, worker_id="instance-mask-test")
    dispatcher = QueueOutboxDispatcher(session_factory=factory, queue_backend=queue)

    def run(task_id):
        """以真实 Outbox 和执行凭证消费工作项。"""
        dispatcher.dispatch_once()
        assert worker.run_once()
        task = service.jobs.tasks.get_task(task_id).task
        assert task.state == "succeeded", task.error_message
        return task.result

    def create(source_id, copy=False):
        """准备目标检测原图或已发布实例版本的标注作业。"""
        result = service.create(CreateJob(
            request_id=uuid4().hex, project_id="project-1", name="实例轮廓", task_type="segmentation",
            source_kind="dataset_version_snapshot", dataset_version_id=source_id, copy_annotations=copy,
            rules={"categories": [{"id": 7, "name": "part"}]},
        ), "editor")
        run(result["task_id"])
        with annotation_transaction(factory) as repo:
            return result["job_id"], repo.samples(result["job_id"])["items"][0]

    def operation(job, action, **config):
        """提交固定作业修订并读取任务结果。"""
        capture = {"expected_revision": service.get(job)["revision"], **config}
        return run(service.submit(job, action, uuid4().hex, capture, "editor").task_id)

    with client:
        imported = client.post("/api/v1/datasets/imports", headers=_build_dataset_write_headers(),
                               data={"project_id": "project-1", "dataset_id": "instance-source", "task_type": "detection"},
                               files={"package": ("coco.zip", _build_coco_zip_bytes(), "application/zip")}).json()
        _run_import_worker_once(session_factory=factory, dataset_storage=storage, queue_backend=queue)
        source = client.get("/api/v1/datasets/imports/" + imported["dataset_import_id"], headers=_build_dataset_read_headers()).json()["dataset_version_id"]
        job, sample = create(source)
        obj = indexed_object()
        saved = service.save(job, sample["id"], SaveDraft(expected_revision=0, expected_rules_revision=1, draft={"objects": [obj]}), "editor")
        for action in ("submit", "approve"):
            saved = service.review(job, sample["id"], Review(expected_revision=saved["revision"], expected_rules_revision=1, action=action), "editor")
        version = operation(job, "version")
        published = operation(job, "publish", version_id=version["version_id"], dataset_id="instance-published", mode="approved", train_ratio=1)
        with service.jobs.unit() as unit:
            dataset = unit.datasets.get_dataset_version(published["dataset_version_id"])
            annotation = dataset.samples[0].annotations[0]
        pixels = instance_mask(obj, sample["width"], sample["height"])
        assert np.array_equal(coco_mask.decode(annotation.segmentation), pixels)
        _, reopened = create(published["dataset_version_id"], copy=True)
        restored = AnnotationObject.model_validate(reopened["draft"]["objects"][0])
        assert restored.polygons == obj.polygons and restored.holes == obj.holes
        assert np.array_equal(instance_mask(restored, reopened["width"], reopened["height"]), pixels)
