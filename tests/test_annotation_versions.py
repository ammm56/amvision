"""版本内容对比及完整来源发布边界。"""

from copy import deepcopy
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import MetaData, Table, event, select

from backend.service.application.annotation_versions import (
    compare_versions,
    publication_summary,
)
from backend.contracts.annotations import Draft, Rules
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


def test_comparison_keeps_review_separate_and_matches_stable_objects():
    """相同对象身份修改只计修改；审核变化不增加几何统计。"""
    sample = {
        "id": "s",
        "file_name": "sample.png",
        "width": 100,
        "height": 80,
        "status": "draft",
        "review": {},
        "draft": Draft(
            objects=[
                {"id": "o", "category_id": 0, "bbox": [1, 2, 3, 4]},
            ]
        ).model_dump(mode="json"),
    }
    before = {"id": "v1", "snapshot": {"samples": [sample], "rules": {}}}
    after = deepcopy(before)
    after["id"] = "v2"
    after["snapshot"]["samples"][0]["status"] = "approved"
    result = compare_versions(before, after)
    assert result["summary"] == {
        "added": 0,
        "modified": 0,
        "deleted": 0,
        "changed_samples": 1,
    }
    assert result["items"][0]["review_changed"]
    after["snapshot"]["samples"][0]["draft"]["objects"][0]["bbox"][0] = 10
    assert compare_versions(before, after)["summary"]["modified"] == 1
    assert compare_versions(before, after, q="missing")["total"] == 0


def test_complete_source_ignores_unapproved_drafts():
    """未通过草稿不覆盖来源；已通过范围与划分准确固定。"""
    rules = Rules(categories=[{"id": 0, "name": "part"}]).model_dump(mode="json")
    draft = Draft(disposition="negative").model_dump(mode="json")
    approved = {
        "id": "a",
        "status": "approved",
        "split": "train",
        "image_digest": "a",
        "draft": draft,
    }
    rejected = {
        "id": "b",
        "status": "draft",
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
            "samples": [approved, rejected],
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
                "status": "approved" if index < 4 else "draft",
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
                        "counts": {"approved": 4, "draft": 21},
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
