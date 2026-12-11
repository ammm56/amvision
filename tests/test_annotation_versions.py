"""版本内容对比及完整来源发布边界。"""

from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import MetaData, Table, event, select

from backend.contracts.annotations import Draft, Rules
from backend.service.application.annotation_versions import (
    publication_summary,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationJobRecord,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)
from backend.service.infrastructure.persistence.dataset_orm import (
    DatasetRecord,
    DatasetVersionRecord,
)
from tests.api_test_support import (
    build_bearer_headers,
    create_api_test_context,
    issue_test_user_token,
)


def test_complete_source_ignores_unannotated_drafts():
    """未标注样本不覆盖来源；已标注范围与划分准确固定。"""
    rules = Rules(categories=[{"id": 0, "name": "part"}]).model_dump(mode="json")
    draft = Draft(disposition="negative").model_dump(mode="json")
    annotated = {
        "id": "a",
        "status": "annotated",
        "split": "train",
        "image_digest": "a",
        "draft": draft,
    }
    unannotated = {
        "id": "b",
        "status": "unannotated",
        "split": "val",
        "image_digest": "b",
        "draft": Draft(
            objects=[{"id": "new", "category_id": 0, "bbox": [0, 0, 10, 10]}]
        ).model_dump(mode="json"),
    }

    class Storage:
        """提供独立来源中的两个无对象样本。"""

        def read_json(self, key):
            return [
                {
                    "id": i,
                    "split": split,
                    "image_digest": i,
                    "source": {"annotations": []},
                }
                for i, split in [("a", "train"), ("b", "val")]
            ]

    version = {
        "id": "v",
        "digest": "fixed",
        "snapshot": {
            "rules": rules,
            "samples": [annotated, unannotated],
            "source": {
                "kind": "dataset_version_snapshot",
                "task_type": "detection",
                "categories": [{"id": 0, "name": "part"}],
                "manifest_key": "source.json",
            },
        },
    }
    result = publication_summary(
        version,
        "detection",
        {"mode": "preserve_source", "train_ratio": 0.8, "dataset_id": "output"},
        Storage(),
    )
    assert result["sample_count"] == 2 and result["inherited_count"] == 1
    assert result["object_count"] == 0 and result["negative_count"] == 1
    assert result["splits"] == {"train": 1, "val": 1}


def test_version_pages_and_publications_after_resumable_backfill(tmp_path, monkeypatch):
    """旧快照统计可继续回填，查询、权限和发布关联使用真实 SQLite 与 API。"""
    context = create_api_test_context(
        tmp_path, database_name="versions.db", enable_local_buffer_broker=False
    )
    factory = context.session_factory
    engine = factory.engine
    migration = import_module(
        "backend.alembic.versions.c489de714a2e_add_annotation_version_summary"
    )
    monkeypatch.setattr("alembic.context.is_offline_mode", lambda: False)
    timestamp = "2026-12-04T01:00:00+00:00"
    rules = Rules(categories=[{"id": 0, "name": "part"}]).model_dump(mode="json")
    snapshot = {
        "revision": 2,
        "rules_revision": 1,
        "rules": rules,
        "source": {"kind": "image_batch", "manifest_key": "internal-manifest"},
        "samples": [
            {
                "id": f"s-{index}",
                "file_name": f"part-{index}.png",
                "revision": index,
                "image_key": f"internal/{index}",
                "status": "annotated" if index < 4 else "unannotated",
                "draft": {"objects": [{"id": f"o-{index}"}]} if index < 4 else {},
            }
            for index in range(25)
        ],
    }
    try:
        with context.client as client:
            with factory.create_session() as session, session.begin():
                for job_id in ["versions-job", "other-job"]:
                    session.add(
                        AnnotationJobRecord(
                            id=job_id,
                            project_id="project-1",
                            name="Version QA",
                            task_type="detection",
                            state="available",
                            rules=rules,
                            source={},
                            created_by="editor",
                            created_at=timestamp,
                            updated_at=timestamp,
                        )
                    )
                session.add(
                    DatasetRecord(
                        project_id="project-1",
                        dataset_id="output",
                        display_name="Published parts",
                        task_type="detection",
                        created_at=timestamp,
                        updated_at=timestamp,
                        revision="1",
                    )
                )
                session.add(
                    DatasetVersionRecord(
                        dataset_version_id="version-output",
                        dataset_id="output",
                        project_id="project-1",
                        task_type="detection",
                        version_number=5,
                    )
                )
                session.add(
                    DatasetVersionRecord(
                        dataset_version_id="foreign-output",
                        dataset_id="output",
                        project_id="project-2",
                        task_type="detection",
                        version_number=99,
                    )
                )
            with engine.begin() as connection:
                with Operations.context(MigrationContext.configure(connection)):
                    migration.downgrade()
                versions = Table(
                    "annotation_versions", MetaData(), autoload_with=connection
                )
                connection.execute(
                    versions.insert(),
                    [
                        {
                            "id": f"v-{number}",
                            "job_id": "versions-job" if number < 3 else "other-job",
                            "number": number,
                            "description": ["First 100%", "Reviewed parts", "Other"][
                                number - 1
                            ],
                            "created_by": "editor",
                            "created_at": timestamp,
                            "snapshot": snapshot,
                            "digest": f"original-{number}",
                        }
                        for number in range(1, 4)
                    ],
                )

            def migrate():
                with engine.connect() as connection:
                    alembic_context = MigrationContext.configure(connection)
                    with (
                        alembic_context.begin_transaction(),
                        Operations.context(alembic_context),
                    ):
                        migration.upgrade()

            summarize = migration.version_statistics
            migrations = []

            def interrupted(samples):
                migrations.append(len(samples))
                if len(migrations) == 2:
                    raise RuntimeError("backfill interrupted")
                return summarize(samples)

            monkeypatch.setattr(migration, "version_statistics", interrupted)
            with pytest.raises(RuntimeError, match="backfill interrupted"):
                migrate()
            with engine.connect() as connection:
                versions = Table(
                    "annotation_versions", MetaData(), autoload_with=connection
                )
                assert connection.execute(
                    select(versions.c.summary).order_by(versions.c.id)
                ).scalars().all() == [
                    {
                        "sample_count": 25,
                        "object_count": 4,
                        "counts": {"annotated": 4, "unannotated": 21},
                    },
                    None,
                    None,
                ]
            migrate()
            migrate()
            assert migrations == [25, 25, 25, 25]

            times = iter(
                [
                    "2026-12-04T01:00:01+00:00",
                    "2026-12-04T01:00:02+00:00",
                    "2026-12-04T01:00:03+00:00",
                ]
            )
            with (
                monkeypatch.context() as patch,
                annotation_transaction(factory) as repo,
            ):
                patch.setattr(
                    "backend.service.infrastructure.persistence.annotation_repository.now",
                    lambda: next(times),
                )
                for version_id, dataset_version_id in [
                    ("v-1", "foreign-output"),
                    ("v-2", "deleted-output"),
                    ("v-2", "version-output"),
                ]:
                    repo.event(
                        "versions-job",
                        "version.published",
                        "editor",
                        {
                            "version_id": version_id,
                            "dataset_id": "output",
                            "dataset_version_id": dataset_version_id,
                            "summary": {"sample_count": 4},
                        },
                    )

            reader = build_bearer_headers(
                issue_test_user_token(
                    factory,
                    username="version-reader",
                    scopes=("annotations:read",),
                    project_ids=("project-1",),
                )
            )
            outsider = build_bearer_headers(
                issue_test_user_token(
                    factory,
                    username="version-outsider",
                    scopes=("annotations:read",),
                    project_ids=("project-2",),
                )
            )
            path = "/api/v1/annotations/jobs/versions-job/versions"
            statements = []

            def trace(
                _connection, _cursor, statement, _params, _execution_context, _many
            ):
                statements.append(statement)

            event.listen(engine, "before_cursor_execute", trace)
            try:
                page = client.get(f"{path}?offset=0&limit=1", headers=reader).json()
                assert (page["total"], page["offset"], page["limit"]) == (2, 0, 1)
                assert page["items"][0]["id"] == "v-2"
                assert page["items"][0]["summary"] == summarize(snapshot["samples"])
                assert page["items"][0]["latest_publication"]["version_number"] == 5
                assert (
                    page["items"][0]["latest_publication"]["dataset_name"]
                    == "Published parts"
                )
                assert (
                    client.get(
                        path, params={"q": "%", "limit": 10}, headers=reader
                    ).json()["total"]
                    == 1
                )
                published = client.get(
                    f"{path}/v-2/publications", headers=reader
                ).json()["items"]
                assert [row["dataset_version_id"] for row in published] == [
                    "version-output",
                    "deleted-output",
                ]
                assert published[1]["version_number"] is None
                foreign = client.get(f"{path}/v-1/publications", headers=reader).json()[
                    "items"
                ]
                assert foreign[0]["version_number"] is None
                assert all(
                    "annotation_versions.snapshot" not in sql for sql in statements
                )
            finally:
                event.remove(engine, "before_cursor_execute", trace)

            detail = client.get(f"{path}/v-2?offset=20&limit=10", headers=reader).json()
            assert (
                detail["total"],
                detail["offset"],
                detail["limit"],
                detail["digest"],
            ) == (25, 20, 10, "original-2")
            assert [sample["id"] for sample in detail["snapshot"]["samples"]] == [
                f"s-{i}" for i in range(20, 25)
            ]
            assert "image_key" not in detail["snapshot"]["samples"][0]
            assert "draft" not in detail["snapshot"]["samples"][0]
            assert "manifest_key" not in detail["snapshot"]["source"]
            legacy = client.get(f"{path}/v-2", headers=reader).json()
            assert len(legacy["snapshot"]["samples"]) == 25
            assert legacy["snapshot"]["samples"][0]["draft"]["objects"] == [
                {"id": "o-0"}
            ]
            assert (
                client.get(f"{path}/v-3/publications", headers=reader).status_code
                == 404
            )
            assert (
                client.get(f"{path}/v-2?limit=101", headers=reader).status_code == 422
            )
            assert (
                client.get(f"{path}/v-2?limit=1", headers=outsider).status_code == 404
            )
    finally:
        engine.dispose()


def test_publication_failure_cancellation_and_reuse_of_fixed_snapshot(tmp_path, monkeypatch):
    """真实 Worker 回滚失败和取消，重试成功后从同一快照发布两次。"""
    from tests.test_annotation_v2_features import _zip_images
    from tests.test_annotation_video_batches import _build_runtime

    client, writer, work, storage = _build_runtime(tmp_path, "publication-lifecycle.db")
    factory = client.app.state.session_factory
    headers = build_bearer_headers(issue_test_user_token(
        factory,
        username="publisher",
        scopes=("annotations:read", "annotations:write", "annotations:publish", "datasets:read", "datasets:write"),
        project_ids=("project-1",),
    ))
    root = "/api/v1/annotations"
    batch = client.post(
        f"{root}/image-batches?project_id=project-1", headers=headers,
        files={"file": ("part.zip", _zip_images(["part.png"]), "application/zip")},
    )
    assert batch.status_code == 201, batch.text
    created = client.post(f"{root}/jobs", headers=headers, json={
        "request_id": "publication-lifecycle", "project_id": "project-1", "name": "测试作业",
        "task_type": "detection", "source_kind": "image_batch", "image_batch_id": batch.json()["image_batch_id"],
        "rules": {"categories": [{"id": 1, "name": "零件"}]},
    })
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    job_path = f"{root}/jobs/{job_id}"

    def operation(task_id, state="succeeded"):
        """执行队列消息，并从 API 核对真实任务终态。"""
        work()
        response = client.get(f"{job_path}/operations/{task_id}", headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["state"] == state, result
        return result["result"]

    def revision():
        """取当前作业修订号用于发布请求的并发校验。"""
        return client.get(job_path, headers=headers).json()["revision"]

    def submit(path, request_id, **payload):
        """提交异步操作并返回其任务 ID。"""
        response = client.post(path, headers=headers, json={
            "request_id": request_id, "expected_revision": revision(), **payload,
        })
        assert response.status_code == 202, response.text
        return response.json()["task_id"]

    operation(created.json()["task_id"])
    sample_id = client.get(f"{job_path}/samples", headers=headers).json()["items"][0]["id"]
    saved = client.put(f"{job_path}/samples/{sample_id}/draft", headers=headers, json={
        "expected_revision": 0, "expected_rules_revision": 1, "draft": {"disposition": "negative"},
    })
    assert saved.status_code == 200, saved.text
    fixed = operation(submit(f"{job_path}/versions", "save-fixed"))["version_id"]
    fixed_path = f"{job_path}/versions/{fixed}"
    with annotation_transaction(factory) as repo:
        original = repo.version(job_id, fixed)

    dataset_root = storage.resolve("projects/project-1/datasets")

    def assert_no_publication():
        """取消和失败后保留原快照，同时不留下目标或关联记录。"""
        with annotation_transaction(factory) as repo:
            assert [item["id"] for item in repo.versions(job_id)] == [fixed]
            assert repo.version(job_id, fixed) == original
        with factory.create_session() as session:
            assert session.scalars(select(DatasetRecord)).all() == []
            assert session.scalars(select(DatasetVersionRecord)).all() == []
        assert not dataset_root.exists() or not list(dataset_root.iterdir())
        assert client.get(f"{fixed_path}/publications", headers=headers).json()["items"] == []

    write_json = storage.write_json

    def fail_after_writing_sample(path, body):
        """实际写出样本文件后模拟中途写盘失败。"""
        write_json(path, body)
        normalized = path.replace("\\", "/")
        if "/datasets/" in normalized and "/samples/" in normalized:
            raise OSError("测试写盘失败")

    failed = submit(f"{job_path}/publish", "failed", dataset_name="测试输出", train_ratio=1)
    with monkeypatch.context() as patch:
        patch.setattr(storage, "write_json", fail_after_writing_sample)
        assert not operation(failed, "failed")
    assert_no_publication()

    cancelled = submit(f"{job_path}/publish", "cancelled", dataset_name="测试输出", train_ratio=1)
    cancel_path = f"{job_path}/operations/{cancelled}/cancel"
    cancelled_while_running = False

    def cancel_before_recording_version(path, body):
        """Worker 写出数据集清单后取消真实任务，再由提交凭证阻止登记。"""
        nonlocal cancelled_while_running
        write_json(path, body)
        if path.endswith("dataset-version.json") and not cancelled_while_running:
            assert client.post(cancel_path, headers=writer).status_code == 403
            response = client.post(cancel_path, headers=headers)
            assert response.status_code == 200, response.text
            assert response.json()["state"] == "cancelled"
            cancelled_while_running = True

    with monkeypatch.context() as patch:
        patch.setattr(storage, "write_json", cancel_before_recording_version)
        assert not operation(cancelled, "cancelled")
    assert cancelled_while_running
    assert_no_publication()

    retried = operation(submit(f"{job_path}/publish", "retry", dataset_name="测试输出", train_ratio=1))
    dataset_id = retried["dataset_id"]
    versions_dir = dataset_root / dataset_id / "versions"
    existing_directories = list(versions_dir.iterdir())
    assert [path.name for path in existing_directories] == [retried["dataset_version_id"]]
    failed_existing = submit(f"{fixed_path}/publish", "failed-existing", dataset_id=dataset_id, train_ratio=1)
    with monkeypatch.context() as patch:
        patch.setattr(storage, "write_json", fail_after_writing_sample)
        assert not operation(failed_existing, "failed")
    assert list(versions_dir.iterdir()) == existing_directories

    outputs = [
        operation(submit(f"{fixed_path}/publish", f"republish-{index}", dataset_id=dataset_id, train_ratio=1))
        for index in (1, 2)
    ]
    known_versions = {output["dataset_version_id"] for output in outputs}
    assert len(known_versions) == 2
    publications = client.get(f"{fixed_path}/publications", headers=headers).json()["items"]
    assert {item["dataset_version_id"] for item in publications} == known_versions
    assert {item["version_number"] for item in publications} == {2, 3}
    with annotation_transaction(factory) as repo:
        assert len(repo.versions(job_id)) == 2
        assert repo.version(job_id, fixed) == original
    with factory.create_session() as session:
        assert len(session.scalars(select(DatasetRecord)).all()) == 1
        assert len(session.scalars(select(DatasetVersionRecord)).all()) == 3


def test_publication_preview_matches_materialized_split_per_sample(tmp_path):
    """用 2,400 张样本逐个核对预览、物化版本及复标保留的来源划分。"""
    from collections import Counter
    from io import BytesIO

    from PIL import Image
    from sqlalchemy import insert

    from backend.service.application.annotations import AnnotationService
    from backend.service.infrastructure.persistence.annotation_orm import (
        AnnotationSampleRecord,
    )
    from backend.service.infrastructure.persistence.annotation_repository import now
    from tests.test_annotation_video_batches import _build_runtime

    client, _, work, storage = _build_runtime(tmp_path, "publication.db")
    factory = client.app.state.session_factory
    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="publisher",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:publish",
                "datasets:write",
                "datasets:read",
            ),
            project_ids=("project-1",),
        )
    )
    service = AnnotationService(factory, storage)
    path = "/api/v1/annotations/jobs/split-job"
    rules = Rules(categories=[{"id": 1, "name": "螺母"}]).model_dump(mode="json")
    draft = Draft(disposition="negative").model_dump(mode="json")
    stamp = now()
    buffer = BytesIO()
    Image.new("RGB", (12, 12)).save(buffer, format="PNG")
    image_key = "projects/project-1/qa/original.png"
    storage.write_bytes(image_key, buffer.getvalue())
    rows = [
        {
            "id": f"sample-{i:04d}",
            "ordinal": i,
            "file_name": f"part-{i}.png",
            "width": 12,
            "height": 12,
            "image_key": image_key,
            "image_digest": "QA",
            "split": "train",
            "source": {"annotations": []},
            "draft": draft,
            "status": "annotated",
            "revision": 1,
            "annotation_source": "manual",
        }
        for i in range(2400)
    ]

    def seed(job_id, source, samples):
        with factory.create_session() as session, session.begin():
            session.add(
                AnnotationJobRecord(
                    id=job_id,
                    project_id="project-1",
                    name=job_id,
                    task_type="detection",
                    state="available",
                    rules=rules,
                    source=source,
                    created_by="QA",
                    created_at=stamp,
                    updated_at=stamp,
                )
            )
            session.flush()
            session.execute(
                insert(AnnotationSampleRecord),
                [{**row, "job_id": job_id} for row in samples],
            )

    seed("split-job", {"kind": "image_batch"}, rows)
    params = {"train": 60, "val": 30, "limit": 100}

    def all_splits(job_path, mode):
        entries = {}
        for offset in range(0, 2400, 100):
            response = client.get(
                job_path + "/publication-samples",
                params={**params, "offset": offset, "mode": mode},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            page = response.json()
            entries.update({s["id"]: s["split"] for s in page["items"]})
        return entries, page

    preview, page = all_splits(path, "annotated")
    assert len(preview) == 2400
    assert (
        page["splits"]
        == Counter(preview.values())
        == {"train": 1440, "val": 720, "test": 240}
    )

    def publish(job_path, body):
        response = client.post(
            job_path + "/publish",
            json={"expected_revision": 1, **body},
            headers=headers,
        )
        assert response.status_code == 202, response.text
        assert (
            client.post(
                job_path + "/publish",
                json={"expected_revision": 1, **body},
                headers=headers,
            ).json()
            == response.json()
        )
        work()
        task = service.jobs.tasks.get_task(response.json()["task_id"]).task
        assert task.state == "succeeded", task.error_message
        with service.jobs.unit() as unit:
            version = unit.datasets.get_dataset_version(
                task.result["dataset_version_id"]
            )
            assert {
                s.metadata["annotation_sample_id"]: s.split for s in version.samples
            } == preview
        return task.result

    result = publish(
        path,
        {
            "request_id": "first-version",
            "dataset_name": "连接器轮廓分割",
            "split_ratios": [60, 30, 10],
        },
    )
    with factory.create_session() as session:
        dataset = session.get(DatasetRecord, ("project-1", result["dataset_id"]))
        assert dataset.display_name == "连接器轮廓分割"
    manifest = [{**row, "split": preview[row["id"]]} for row in rows]
    manifest_key = "projects/project-1/qa/source-manifest.json"
    storage.write_json(manifest_key, manifest)
    seed(
        "reannotate",
        {
            "kind": "dataset_version_snapshot",
            "task_type": "detection",
            "categories": rules["categories"],
            "manifest_key": manifest_key,
        },
        manifest[:96],
    )
    second_path = path.replace("split-job", "reannotate")
    inherited_image = client.get(f"{second_path}/source-images/sample-2399", headers=headers)
    assert inherited_image.status_code == 200
    assert inherited_image.content == buffer.getvalue()
    assert client.get(f"{second_path}/source-images/unrelated", headers=headers).status_code == 404
    inherited, page = all_splits(second_path, "preserve_source")
    assert inherited == preview
    assert (page["annotated_count"], page["inherited_count"]) == (96, 2304)
    publish(
        second_path,
        {
            "request_id": "second-version",
            "dataset_id": result["dataset_id"],
            "mode": "preserve_source",
        },
    )
