"""关键点从图片包到固定版本发布，再复制为待复核草稿。"""

from io import BytesIO
from uuid import uuid4

from backend.contracts.annotations import CreateJob, Review, SaveDraft
from backend.service.application.annotation_image_batches import store_batch
from backend.service.application.annotations import AnnotationService
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.test_dataset_import_api import _build_coco_zip_bytes, _create_test_client


def test_pose_publication_and_copy(tmp_path):
    """保留稀疏类别、点序、遮挡与缺失，发布骨架按 COCO 一基索引输出。"""
    client, factory, storage, queue = _create_test_client(
        tmp_path, enable_queue_outbox_dispatcher=False
    )
    try:
        with client:
            service = AnnotationService(factory, storage)
            worker = DatasetWorkspaceQueueWorker(
                session_factory=factory,
                dataset_storage=storage,
                queue_backend=queue,
                worker_id="pose-roundtrip",
            )

            def run(task_id):
                """使用正式任务出箱和持久化执行凭证。"""
                QueueOutboxDispatcher(
                    session_factory=factory, queue_backend=queue
                ).dispatch_once()
                assert worker.run_once()
                task = service.jobs.tasks.get_task(task_id).task
                assert task.state == "succeeded", task.error_message
                return task.result

            batch = store_batch(
                factory,
                storage,
                "project-1",
                "editor",
                "pose.zip",
                BytesIO(_build_coco_zip_bytes()),
            )
            rules = {
                "categories": [{"id": 5, "name": "plate"}],
                "keypoint_names": ["left", "right", "hidden"],
                "skeleton": [[0, 1], [1, 2]],
            }
            common = {
                "project_id": "project-1",
                "name": "pose",
                "task_type": "pose",
                "rules": rules,
            }
            receipt = service.create(
                CreateJob(
                    **common,
                    request_id=str(uuid4()),
                    source_kind="image_batch",
                    image_batch_id=batch["image_batch_id"],
                ),
                "editor",
            )
            run(receipt["task_id"])
            job = receipt["job_id"]
            with annotation_transaction(factory) as repo:
                sample = repo.samples(job)["items"][0]
            w, h = sample["width"], sample["height"]
            points = [[w / 4, h / 4, 2], [w / 2, h / 2, 1], [0, 0, 0]]
            payload = SaveDraft(
                expected_revision=0,
                expected_rules_revision=1,
                draft={
                    "objects": [
                        {
                            "id": "plate-1",
                            "category_id": 5,
                            "bbox": [0, 0, w, h],
                            "keypoints": points,
                        }
                    ]
                },
            )
            current = service.save(job, sample["id"], payload, "editor")
            for action in ("submit", "approve"):
                current = service.review(
                    job,
                    sample["id"],
                    Review(
                        expected_revision=current["revision"],
                        expected_rules_revision=1,
                        action=action,
                    ),
                    "editor",
                )

            def operation(name, **params):
                """在当前作业修订上提交并等待后台操作。"""
                config = {
                    "request_id": str(uuid4()),
                    "expected_revision": service.get(job)["revision"],
                    **params,
                }
                return run(
                    service.submit(
                        job, name, config["request_id"], config, "editor"
                    ).task_id
                )

            frozen = operation("version")
            published = operation(
                "publish",
                version_id=frozen["version_id"],
                dataset_id="pose-export",
                mode="approved",
                train_ratio=1,
            )
            with service.jobs.unit() as unit:
                dataset = unit.datasets.get_dataset_version(
                    published["dataset_version_id"]
                )
                assert dataset.metadata["pose_category_schemas"]["5"] == {
                    "keypoints": rules["keypoint_names"],
                    "skeleton": [[1, 2], [2, 3]],
                }
                assert dataset.samples[0].annotations[0].num_keypoints == 2
            copied = service.create(
                CreateJob(
                    **common,
                    request_id=str(uuid4()),
                    source_kind="dataset_version_snapshot",
                    dataset_version_id=published["dataset_version_id"],
                    copy_annotations=True,
                ),
                "editor",
            )
            run(copied["task_id"])
            with annotation_transaction(factory) as repo:
                result = repo.samples(copied["job_id"])["items"][0]
                assert result["status"] == "draft"
                assert result["draft"]["objects"][0]["keypoints"] == points
    finally:
        factory.engine.dispose()
