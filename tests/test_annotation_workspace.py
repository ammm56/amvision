"""标注真实队列、独立来源、并发保存与不可变版本回归。"""

from uuid import uuid4
from backend.service.application.annotations import AnnotationService
from backend.contracts.annotations import CreateJob, SaveDraft, Review, BatchReview
from backend.service.application.errors import ResourceConflictError
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)
from tests.test_dataset_import_api import (
    _create_test_client,
    _build_coco_zip_bytes,
    _build_dataset_write_headers,
    _build_dataset_read_headers,
    _run_import_worker_once,
)
from tests.api_test_support import issue_test_user_token, build_bearer_headers
import pytest


def test_annotation_snapshot_revision_review_and_version(tmp_path, monkeypatch):
    """实际 worker 完成准备和版本；过期保存、复核不得改写当前内容。"""
    client, factory, storage, queue = _create_test_client(
        tmp_path, enable_queue_outbox_dispatcher=False
    )
    storage.resolve("projects/project-1").mkdir(parents=True, exist_ok=True)
    try:
        with client:
            imported = client.post(
                "/api/v1/datasets/imports",
                headers=_build_dataset_write_headers(),
                data={
                    "project_id": "project-1",
                    "dataset_id": "annotation-source",
                    "task_type": "detection",
                },
                files={
                    "package": ("coco.zip", _build_coco_zip_bytes(), "application/zip")
                },
            ).json()
            _run_import_worker_once(
                session_factory=factory, dataset_storage=storage, queue_backend=queue
            )
            source_id = client.get(
                "/api/v1/datasets/imports/" + imported["dataset_import_id"],
                headers=_build_dataset_read_headers(),
            ).json()["dataset_version_id"]
            service = AnnotationService(factory, storage)
            body = CreateJob(
                request_id=str(uuid4()),
                project_id="project-1",
                name="补标",
                task_type="detection",
                source_kind="dataset_version_snapshot",
                dataset_version_id=source_id,
                rules={"categories": [{"id": 0, "name": "part"}]},
            )
            from backend.service.infrastructure.persistence.queue_outbox_repository import (
                SqlAlchemyQueueOutboxRepository,
            )
            from backend.service.infrastructure.persistence.annotation_orm import (
                AnnotationJobRecord,
            )
            from sqlalchemy import select, func

            def unavailable_outbox(*args, **kwargs):
                """模拟业务登记后 Outbox 写入失败。"""
                raise RuntimeError("outbox unavailable")

            with monkeypatch.context() as patch:
                patch.setattr(
                    SqlAlchemyQueueOutboxRepository, "add_message", unavailable_outbox
                )
                with pytest.raises(RuntimeError, match="outbox unavailable"):
                    service.create(body, "editor")
            with factory.create_session() as session:
                assert (
                    session.scalar(
                        select(func.count()).select_from(AnnotationJobRecord)
                    )
                    == 0
                )
            created = service.create(body, "editor")
            assert service.create(body, "editor") == created
            worker = DatasetWorkspaceQueueWorker(
                session_factory=factory,
                dataset_storage=storage,
                queue_backend=queue,
                worker_id="annotation-test",
            )

            def run(task_id):
                QueueOutboxDispatcher(
                    session_factory=factory, queue_backend=queue
                ).dispatch_once()
                assert worker.run_once()
                task = service.jobs.tasks.get_task(task_id).task
                assert task.state == "succeeded", (task.state, task.error_message)
                return task.result

            run(created["task_id"])
            job_id = created["job_id"]
            assert service.get(job_id)["state"] == "available"
            with annotation_transaction(factory) as repo:
                sample = repo.samples(job_id)["items"][0]
            reader = build_bearer_headers(
                issue_test_user_token(
                    factory,
                    username="annotation-reader",
                    scopes=("annotations:read",),
                    project_ids=("project-1",),
                )
            )
            outsider = build_bearer_headers(
                issue_test_user_token(
                    factory,
                    username="annotation-outsider",
                    scopes=("annotations:read",),
                    project_ids=("project-2",),
                )
            )
            path = "/api/v1/annotations/jobs/" + job_id
            assert client.get(path, headers=reader).status_code == 200
            assert client.get(path, headers=outsider).status_code == 404
            writer = build_bearer_headers(issue_test_user_token(
                factory, username="annotation-writer",
                scopes=("annotations:read", "annotations:write"),
                project_ids=("project-1",),
            ))
            rule_request = {
                "request_id": "permission-preview", "expected_revision": service.get(job_id)["revision"],
                "rules": {"categories": [{"id": 0, "name": "renamed-part"}]},
            }
            assert client.post(path + "/rules?preview=true", headers=writer, json=rule_request).status_code == 403
            rule_request["rules"]["categories"][0]["name"] = "part"
            rule_request["rules"]["categories"][0]["color"] = "#123456"
            assert client.post(path + "/rules?preview=true", headers=writer, json=rule_request).status_code == 200
            assert client.post(path + "/versions/unknown/restore", headers=writer, json={"request_id": "restore-denied", "expected_revision": 1}).status_code == 403
            assert (
                client.get(
                    path + "/samples/" + sample["id"] + "/image", headers=outsider
                ).status_code
                == 404
            )
            assert (
                client.post(
                    path + "/versions",
                    headers=reader,
                    json={"request_id": "denied", "expected_revision": 2},
                ).status_code
                == 403
            )
            assert "/annotations/" in sample["image_key"]
            save = SaveDraft(
                expected_revision=0,
                expected_rules_revision=1,
                draft={
                    "objects": [
                        {
                            "id": "object-1",
                            "category_id": 0,
                            "bbox": [
                                0,
                                0,
                                min(2, sample["width"]),
                                min(2, sample["height"]),
                            ],
                        }
                    ]
                },
            )
            saved = service.save(job_id, sample["id"], save, "editor")
            with pytest.raises(ResourceConflictError):
                service.save(job_id, sample["id"], save, "other")
            submitted = service.review(
                job_id,
                sample["id"],
                Review(
                    expected_revision=saved["revision"],
                    expected_rules_revision=1,
                    action="submit",
                ),
                "editor",
            )
            batch = BatchReview(
                request_id="review-one",
                expected_rules_revision=1,
                action="approve",
                samples=[
                    {
                        "sample_id": sample["id"],
                        "expected_revision": submitted["revision"],
                    }
                ],
            )
            assert (
                service.batch_review(job_id, batch, "editor", preview=True)["eligible"]
                == 1
            )
            approved = service.review(
                job_id,
                sample["id"],
                Review(
                    expected_revision=submitted["revision"],
                    expected_rules_revision=1,
                    action="approve",
                ),
                "editor",
            )
            assert approved["status"] == "approved"
            with pytest.raises(ResourceConflictError):
                service.batch_review(job_id, batch, "editor")
            config = {
                "request_id": str(uuid4()),
                "expected_revision": service.get(job_id)["revision"],
                "description": "v1",
            }
            task = service.submit(
                job_id, "version", config["request_id"], config, "editor"
            )
            version = run(task.task_id)
            edited = service.save(
                job_id,
                sample["id"],
                save.model_copy(update={"expected_revision": approved["revision"]}),
                "editor",
            )
            assert edited["status"] == "draft" and not edited["review"]
            with annotation_transaction(factory) as repo:
                frozen = repo.version(job_id, version["version_id"])
            assert frozen["snapshot"]["samples"][0]["status"] == "approved"
            config = {
                "request_id": str(uuid4()),
                "expected_revision": service.get(job_id)["revision"],
                "version_id": version["version_id"],
                "dataset_id": "published-annotation",
                "mode": "approved",
                "train_ratio": 1,
                "description": "已复核版本",
            }
            task = service.submit(
                job_id, "publish", config["request_id"], config, "editor"
            )
            with pytest.raises(ResourceConflictError):
                service.submit(
                    job_id,
                    "restore",
                    str(uuid4()),
                    {
                        "expected_revision": service.get(job_id)["revision"],
                        "version_id": version["version_id"],
                    },
                    "editor",
                )
            from backend.service.application.annotation_versions import (
                publication_summary,
            )

            expected_output = publication_summary(frozen, "detection", config, storage)
            published = run(task.task_id)
            preview_config = {**config, "request_id": str(uuid4()), "expected_revision": service.get(job_id)["revision"]}
            preview_task = service.submit(job_id, "publication_preview", preview_config["request_id"], preview_config, "editor")
            assert run(preview_task.task_id) == expected_output
            with service.jobs.unit() as unit:
                dataset = unit.datasets.get_dataset_version(
                    published["dataset_version_id"]
                )
                assert len(dataset.samples) == 1
                assert (
                    dataset.metadata["annotation_source"]["version_id"]
                    == version["version_id"]
                )
                assert dataset.samples[0].annotations[0].bbox_xywh == tuple(
                    save.draft.objects[0].bbox
                )
                assert (
                    dataset.metadata["content_digest"]
                    == expected_output["content_digest"]
                )
                assert dataset.metadata["annotation_publication"]["splits"] == {
                    "train": 1
                }
            config = {
                "request_id": str(uuid4()),
                "expected_revision": service.get(job_id)["revision"],
                "version_id": version["version_id"],
            }
            task = service.submit(
                job_id, "restore", config["request_id"], config, "editor"
            )
            with pytest.raises(ResourceConflictError):
                service.submit(
                    job_id,
                    "publish",
                    str(uuid4()),
                    {"version_id": version["version_id"]},
                    "editor",
                )
            run(task.task_id)
            with annotation_transaction(factory) as repo:
                assert repo.sample(job_id, sample["id"])["status"] == "draft"
                assert len(repo.versions(job_id)) == 2
                restored = repo.sample(job_id, sample["id"])
            submitted = service.review(
                job_id,
                sample["id"],
                Review(
                    expected_revision=restored["revision"],
                    expected_rules_revision=2,
                    action="submit",
                ),
                "editor",
            )
            batch = BatchReview(
                request_id="review-restored",
                expected_rules_revision=2,
                action="approve",
                samples=[
                    {
                        "sample_id": sample["id"],
                        "expected_revision": submitted["revision"],
                    }
                ],
            )
            reviewed = service.batch_review(job_id, batch, "editor")
            assert reviewed["eligible"] == 1
            assert service.batch_review(job_id, batch, "editor") == reviewed

            batch_id = uuid4().hex
            batch_prefix = f"projects/project-1/annotation-image-batches/{batch_id}"
            storage.write_json(
                f"{batch_prefix}/upload.json", {"project_id": "project-1"}
            )
            storage.write_bytes(f"{batch_prefix}/images.zip", b"invalid zip")
            batch_body = CreateJob(
                request_id=str(uuid4()),
                project_id="project-1",
                name="图片批次",
                task_type="detection",
                source_kind="image_batch",
                image_batch_id=batch_id,
                rules=body.rules,
            )
            failed = service.create(batch_body, "editor")
            QueueOutboxDispatcher(
                session_factory=factory, queue_backend=queue
            ).dispatch_once()
            assert worker.run_once()
            assert service.get(failed["job_id"])["state"] == "preparation_failed"
            catalog_url = "/api/v1/annotations/jobs"
            filters = {"project_id": "project-1", "state": "preparation_failed", "task_type": "detection", "limit": 1}
            page = client.get(catalog_url, headers=reader, params=filters).json()
            assert page["total"] == 1 and page["items"][0]["id"] == failed["job_id"]
            assert page["items"][0]["state"] == "preparation_failed"
            beyond = client.get(catalog_url, headers=reader, params={**filters, "offset": 1}).json()
            assert beyond["total"] == 1 and not beyond["items"]
            assert not client.get(catalog_url, headers=reader, params={**filters, "task_type": "classification"}).json()["total"]
            source_root = storage.resolve(
                f"projects/project-1/annotations/{failed['job_id']}/sources"
            )
            assert not list(source_root.glob("*/images/*"))
            storage.write_bytes(f"{batch_prefix}/images.zip", _build_coco_zip_bytes())
            retry = service.submit(
                failed["job_id"],
                "prepare",
                str(uuid4()),
                batch_body.model_dump(mode="json"),
                "editor",
            )
            run(retry.task_id)
            assert service.get(failed["job_id"])["state"] == "available"
            assert not client.get(catalog_url, headers=reader, params=filters).json()["total"]

            # 新批次在准备前即可按项目分页；成功与内容被替换分别有可观察状态。
            from hashlib import sha256
            archive = _build_coco_zip_bytes()
            batches = "/api/v1/annotations/image-batches"
            scope = {"project_id": "project-1"}
            uploaded = client.post(batches, params=scope, headers=writer,
                                   files={"file": ("parts.zip", archive, "application/zip")})
            assert uploaded.status_code == 201, uploaded.text
            receipt = uploaded.json()
            assert receipt["sha256"] == sha256(archive).hexdigest()
            assert client.get(batches, params=scope, headers=outsider).status_code == 404
            item = client.get(batches, params=scope, headers=reader).json()["items"][0]
            assert item["state"] == "uploaded" and item["sample_count"] is None
            assert item["file_name"] == "parts.zip" and item["id"] == receipt["image_batch_id"]
            config = batch_body.model_copy(update={"request_id": str(uuid4()), "image_batch_id": item["id"]})
            prepared = service.create(config, "editor")
            run(prepared["task_id"])
            assert service.get(prepared["job_id"])["source"]["sha256"] == item["sha256"]
            validated = client.get(batches, params=scope, headers=reader).json()["items"][0]
            assert validated["state"] == "validated" and validated["sample_count"] > 0
            # 旋转框通过同一准备、复核、版本、数据集发布与再次复制链路往返。
            obb_body = config.model_copy(update={"request_id": str(uuid4()), "task_type": "obb"})
            obb_job = service.create(obb_body, "editor")
            run(obb_job["task_id"])
            obb_id = obb_job["job_id"]
            with annotation_transaction(factory) as repo:
                example = repo.samples(obb_id)["items"][0]
            w, h = example["width"], example["height"]
            side = min(w, h)/3
            bbox = [w/2-side/2, h/2-side/4, side, side/2]
            obj = {"id": "rotated", "category_id": 0, "bbox": bbox, "rotation": 37.5}
            changed = service.save(obb_id, example["id"], SaveDraft(
                expected_revision=0, expected_rules_revision=1, draft={"objects": [obj]}
            ), "editor")
            for action in ("submit", "approve"):
                changed = service.review(obb_id, example["id"], Review(
                    expected_revision=changed["revision"], expected_rules_revision=1, action=action
                ), "editor")
            fixed_config = {"request_id": str(uuid4()), "expected_revision": service.get(obb_id)["revision"]}
            fixed = run(service.submit(obb_id, "version", fixed_config["request_id"], fixed_config, "editor").task_id)
            publish_config = {**fixed_config, "request_id": str(uuid4()), "expected_revision": service.get(obb_id)["revision"],
                              "dataset_id": "published-obb", "version_id": fixed["version_id"], "mode": "approved", "train_ratio": 1}
            out = run(service.submit(obb_id, "publish", publish_config["request_id"], publish_config, "editor").task_id)
            copied = service.create(CreateJob(
                request_id=str(uuid4()), project_id="project-1", name="旋转框复用", task_type="obb",
                source_kind="dataset_version_snapshot", dataset_version_id=out["dataset_version_id"],
                copy_annotations=True, rules=body.rules,
            ), "editor")
            run(copied["task_id"])
            with annotation_transaction(factory) as repo:
                check = repo.samples(copied["job_id"])["items"][0]
                assert check["status"] == "draft"
                assert check["draft"]["objects"][0]["bbox"] == pytest.approx(bbox)
                assert check["draft"]["objects"][0]["rotation"] == pytest.approx(37.5)
            storage.write_bytes(f"projects/project-1/annotation-image-batches/{item['id']}/images.zip", b"changed")
            corrupted = service.create(config.model_copy(update={"request_id": str(uuid4())}), "editor")
            QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
            assert worker.run_once()
            assert service.get(corrupted["job_id"])["state"] == "preparation_failed"
            assert service.get(prepared["job_id"])["state"] == "available"
    finally:
        factory.engine.dispose()


def test_annotation_job_update_delete_sample_sort_and_shortcut_compatibility(tmp_path):
    """作业改名 CAS、安全删除、样本检索排序及类别快捷键兼容性。"""
    client, factory, storage, queue = _create_test_client(
        tmp_path, enable_queue_outbox_dispatcher=False
    )
    storage.resolve("projects/project-1").mkdir(parents=True, exist_ok=True)
    try:
        with client:
            reader = build_bearer_headers(
                issue_test_user_token(
                    factory,
                    username="ann-reader",
                    scopes=("annotations:read",),
                    project_ids=("project-1",),
                )
            )
            writer = build_bearer_headers(
                issue_test_user_token(
                    factory,
                    username="ann-writer",
                    scopes=("annotations:read", "annotations:write"),
                    project_ids=("project-1",),
                )
            )
            manager = build_bearer_headers(
                issue_test_user_token(
                    factory,
                    username="ann-manager",
                    scopes=(
                        "annotations:read",
                        "annotations:write",
                        "annotations:review",
                        "annotations:publish",
                        "annotations:manage",
                        "datasets:write",
                    ),
                    project_ids=("project-1",),
                )
            )
            upload = client.post(
                "/api/v1/annotations/image-batches",
                params={"project_id": "project-1"},
                headers=writer,
                files={"file": ("batch.zip", _build_coco_zip_bytes(), "application/zip")},
            )
            assert upload.status_code == 201
            batch_id = upload.json()["image_batch_id"]
            service = AnnotationService(factory, storage)
            created = service.create(
                CreateJob(
                    request_id=str(uuid4()),
                    project_id="project-1",
                    name="初始名称",
                    task_type="detection",
                    source_kind="image_batch",
                    image_batch_id=batch_id,
                    rules={"categories": [{"id": 0, "name": "part", "shortcut": "1"}]},
                ),
                "editor",
            )
            job_id = created["job_id"]
            # 准备任务处于 queued 时拒绝删除。
            assert client.delete(f"/api/v1/annotations/jobs/{job_id}", headers=writer).status_code == 403
            assert client.delete(f"/api/v1/annotations/jobs/{job_id}", headers=manager).status_code == 409

            worker = DatasetWorkspaceQueueWorker(
                session_factory=factory,
                dataset_storage=storage,
                queue_backend=queue,
                worker_id="annotation-test-2",
            )
            QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
            assert worker.run_once()

            job = client.get(f"/api/v1/annotations/jobs/{job_id}", headers=reader).json()
            assert job["state"] == "available"
            # 更新名称成功，旧修订冲突返回 409。
            updated = client.patch(
                f"/api/v1/annotations/jobs/{job_id}",
                headers=writer,
                json={"name": "新作业名称", "expected_revision": job["revision"]},
            )
            assert updated.status_code == 200
            assert updated.json()["name"] == "新作业名称"
            assert (
                client.patch(
                    f"/api/v1/annotations/jobs/{job_id}",
                    headers=writer,
                    json={"name": "并发改名", "expected_revision": job["revision"]},
                ).status_code
                == 409
            )

            # 仅修改类别快捷键不触发语义规则变更。
            shortcut_preview = client.post(
                f"/api/v1/annotations/jobs/{job_id}/rules?preview=true",
                headers=writer,
                json={
                    "request_id": str(uuid4()),
                    "expected_revision": updated.json()["revision"],
                    "rules": {"categories": [{"id": 0, "name": "part", "shortcut": "9"}]},
                },
            )
            assert shortcut_preview.status_code == 200
            assert shortcut_preview.json()["requires_confirmation"] is False

            # 样本排序与文件名搜索。
            samples_resp = client.get(
                f"/api/v1/annotations/jobs/{job_id}/samples",
                headers=reader,
                params={"sort": "name_desc"},
            )
            assert samples_resp.status_code == 200
            sample = samples_resp.json()["items"][0]
            assert (
                client.get(
                    f"/api/v1/annotations/jobs/{job_id}/samples",
                    headers=reader,
                    params={"q": sample["file_name"]},
                ).json()["total"]
                >= 1
            )
            assert (
                client.get(
                    f"/api/v1/annotations/jobs/{job_id}/samples",
                    headers=reader,
                    params={"q": "__missing__"},
                ).json()["total"]
                == 0
            )

            # 保存、通过并生成版本后检查同步预览扩展字段。
            saved = service.save(
                job_id,
                sample["id"],
                SaveDraft(
                    expected_revision=sample["revision"],
                    expected_rules_revision=1,
                    draft={"objects": [{"id": "o1", "category_id": 0, "bbox": [0, 0, 2, 2]}]},
                ),
                "editor",
            )
            submitted = service.review(
                job_id,
                sample["id"],
                Review(expected_revision=saved["revision"], expected_rules_revision=1, action="submit"),
                "editor",
            )
            service.review(
                job_id,
                sample["id"],
                Review(expected_revision=submitted["revision"], expected_rules_revision=1, action="approve"),
                "editor",
            )
            v_task = service.submit(
                job_id,
                "version",
                str(uuid4()),
                {"request_id": str(uuid4()), "expected_revision": service.get(job_id)["revision"], "description": "v1"},
                "editor",
            )
            QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
            assert worker.run_once()
            version_id = service.jobs.tasks.get_task(v_task.task_id).task.result["version_id"]

            preview = client.post(
                f"/api/v1/annotations/jobs/{job_id}/versions/{version_id}/publish?preview=true",
                headers=manager,
                json={
                    "request_id": str(uuid4()),
                    "expected_revision": service.get(job_id)["revision"],
                    "dataset_id": "new-ds-output",
                    "mode": "approved",
                    "train_ratio": 0.8,
                },
            )
            assert preview.status_code in (200, 202), preview.text
            payload = preview.json()
            assert payload["diff_summary"] == {"added": 1, "modified": 0, "deleted": 0}
            assert payload["checks"] == {
                "categories_valid": True,
                "geometry_valid": True,
                "media_readable": True,
            }
            assert payload["next_version_number"] == 1

            # 无活跃任务后管理员可安全删除作业。
            deleted = client.delete(f"/api/v1/annotations/jobs/{job_id}", headers=manager)
            assert deleted.status_code == 200 and deleted.json()["deleted"] is True
            assert client.get(f"/api/v1/annotations/jobs/{job_id}", headers=reader).status_code == 404
    finally:
        factory.engine.dispose()
