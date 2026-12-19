"""异常标签与缺陷区域通过正式队列保存、复核、发布并重新打开。"""

from dataclasses import replace
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest
from PIL import Image

from backend.contracts.annotations import (
    CreateJob,
    Draft,
    Rules,
    SaveDraft,
    UpdateRules,
)
from backend.service.application.annotation_anomaly import (
    anomaly_output,
    read_anomaly_source,
)
from backend.service.application.annotation_image_batches import store_batch
from backend.service.application.annotations import AnnotationService
from backend.service.application.datasets.exports.formats.sample_media import (
    build_media_manifest,
)
from backend.service.application.datasets.imports.formats.sample_media import asset_path
from backend.service.application.datasets.workspace_analysis import image_path
from backend.service.application.errors import InvalidRequestError
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.domain.annotations import validate_draft
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.test_dataset_import_api import _create_test_client


def test_anomaly_label_and_optional_defect_region():
    """正常图不能带区域，标签必填，区域由可追溯规则决定。"""
    rules = Rules(categories=[{"id": 3, "name": "scratch"}])
    validate_draft(Draft(is_anomalous=True), "anomaly", rules, 12, 8, complete=True)
    with pytest.raises(InvalidRequestError, match="请选择正常或异常"):
        validate_draft(Draft(), "anomaly", rules, 12, 8, complete=True)
    with pytest.raises(InvalidRequestError, match="当前规则要求"):
        validate_draft(
            Draft(is_anomalous=True),
            "anomaly",
            rules.model_copy(update={"anomaly_region_required": True}),
            12,
            8,
            complete=True,
        )
    with pytest.raises(InvalidRequestError, match="只有异常样本"):
        validate_draft(
            Draft(
                is_anomalous=False,
                objects=[
                    {"id": "x", "category_id": 3, "polygons": [[1, 1, 4, 1, 1, 4]]}
                ],
            ),
            "anomaly",
            rules,
            12,
            8,
        )


@pytest.mark.parametrize("inherited", [True, False])
@pytest.mark.parametrize("anomalous", [True, False])
def test_anomaly_publication_preserves_source_sku_without_regions(inherited, anomalous):
    """直接继承和未修改的复核样本都应保留 SKU，更新整图标签后不沿用旧缺陷。"""
    draft = Draft(is_anomalous=anomalous)
    original = {"defect": "scratch"} if anomalous else {}
    row = {
        "id": "item-1",
        "source": {
            "annotations": [{"category_id": 3}],
            "anomaly_media": original,
            "anomaly_draft": draft.model_dump(mode="json"),
        },
    }
    annotations, metadata = anomaly_output(draft, row, {"bottle": 3}, "a1", inherited=inherited)
    assert annotations[0].category_id == 3
    assert metadata["sample_media"]["category"] == "bottle"
    assert metadata["sample_media"].get("defect") == original.get("defect")
    _, updated = anomaly_output(Draft(is_anomalous=not anomalous), row, {"bottle": 3}, "a1", inherited=False)
    assert "defect" not in updated["sample_media"]


def test_anomaly_frozen_publication_reopen_and_selective_review_invalidation(tmp_path):
    """输出保持独立二值掩膜、可导出媒体标签、可编辑区域和审核失效边界。"""
    client, factory, storage, queue = _create_test_client(
        tmp_path, enable_queue_outbox_dispatcher=False
    )
    service = AnnotationService(factory, storage)
    dispatcher = QueueOutboxDispatcher(session_factory=factory, queue_backend=queue)
    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="anomaly-roundtrip",
    )

    def run(task_id):
        """真 Outbox 投递和执行，验证任务在结果固定后进入成功状态。"""
        dispatcher.dispatch_once()
        assert worker.run_once()
        task = service.jobs.tasks.get_task(task_id).task
        assert task.state == "succeeded", task.error_message
        return task.result

    def operation(job_id, name, **config):
        """固定当前作业修订登记操作。"""
        payload = {"expected_revision": service.get(job_id)["revision"], **config}
        return run(service.submit(job_id, name, uuid4().hex, payload, "editor").task_id)

    def record_samples(job_id):
        """从已提交事务读取正常和异常样本。"""
        with annotation_transaction(factory) as repo:
            return repo.samples(job_id)["items"]

    png = BytesIO()
    Image.new("RGB", (12, 8), "white").save(png, format="PNG")
    image_zip = BytesIO()
    with ZipFile(image_zip, "w") as package:
        package.writestr("01-normal.png", png.getvalue())
        package.writestr("02-defect.png", png.getvalue())
    image_zip.seek(0)
    rules = {
        "categories": [{"id": 3, "name": "scratch"}],
        "anomaly_region_required": True,
    }
    common = {
        "project_id": "project-1",
        "name": "异常检验",
        "task_type": "anomaly",
        "rules": rules,
    }
    try:
        with client:
            batch = store_batch(
                factory, storage, "project-1", "editor", "anomaly.zip", image_zip
            )
            receipt = service.create(
                CreateJob(
                    **common,
                    request_id=uuid4().hex,
                    source_kind="image_batch",
                    image_batch_id=batch["image_batch_id"],
                ),
                "editor",
            )
            run(receipt["task_id"])
            job = receipt["job_id"]
            samples = record_samples(job)
            region = {
                "id": "scratch-1",
                "category_id": 3,
                "polygons": [[1, 1, 6, 1, 6, 4, 1, 4]],
            }
            for index, sample in enumerate(samples):
                saved = service.save(
                    job,
                    sample["id"],
                    SaveDraft(
                        expected_revision=sample["revision"],
                        expected_rules_revision=1,
                        draft={
                            "is_anomalous": bool(index),
                            "objects": [region] if index else [],
                        },
                    ),
                    "editor",
                )
                assert saved["status"] == "annotated"

            frozen = operation(job, "version")["version_id"]
            revised_rules = UpdateRules(
                request_id=uuid4().hex,
                expected_revision=service.get(job)["revision"],
                rules={"categories": rules["categories"]},
                confirm_invalidation=True,
            )
            preview = service.rules(job, revised_rules, "editor", preview=True)
            assert (
                preview["affected_samples"] == 1
                and preview["change"]["anomaly_region_changed"]
            )
            service.rules(job, revised_rules, "editor")
            assert [sample["status"] for sample in record_samples(job)] == [
                "annotated",
                "annotated",
            ]

            published = operation(
                job,
                "publish",
                version_id=frozen,
                dataset_id="anomaly-published",
                mode="annotated",
                train_ratio=1,
            )
            with service.jobs.unit() as unit:
                dataset = unit.datasets.get_dataset_version(
                    published["dataset_version_id"]
                )
            normal, defect = dataset.samples
            assert normal.metadata["sample_media"]["label"] == "normal"
            assert normal.metadata["sample_media"]["assets"] == []
            assert defect.metadata["sample_media"]["label"] == "anomaly"
            assert (
                defect.metadata["annotation_anomaly_regions"][0]["polygons"]
                == region["polygons"]
            )
            defect_image = image_path(storage, dataset, defect)
            with Image.open(asset_path(defect_image, "mask")) as mask:
                assert mask.mode == "L" and mask.size == (12, 8)
                assert mask.getpixel((3, 3)) == 255 and mask.getpixel((11, 7)) == 0
            imported_mask = read_anomaly_source(
                replace(
                    defect, metadata={"sample_media": defect.metadata["sample_media"]}
                ),
                defect_image,
            )
            assert sum(imported_mask["objects"][0]["rle"]["counts"][1::2]) == 24
            exported = build_media_manifest(dataset, [("train", dataset.samples)])
            assert [row["label"] for row in exported.samples] == ["normal", "anomaly"]
            assert exported.samples[1]["mask"].endswith("/mask.png")

            copied = service.create(
                CreateJob(
                    **common,
                    request_id=uuid4().hex,
                    source_kind="dataset_version_snapshot",
                    dataset_version_id=dataset.dataset_version_id,
                    copy_annotations=True,
                ),
                "editor",
            )
            run(copied["task_id"])
            reopened = record_samples(copied["job_id"])
            assert [sample["status"] for sample in reopened] == ["annotated", "annotated"]
            assert [sample["draft"]["is_anomalous"] for sample in reopened] == [
                False,
                True,
            ]
            assert reopened[1]["draft"]["objects"][0]["polygons"] == region["polygons"]
    finally:
        factory.engine.dispose()
