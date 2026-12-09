"""草稿保留、精确规则失效和批量复核的事务验证。"""

from copy import deepcopy

import pytest

from backend.contracts.annotations import (
    BatchSampleActionRequest,
    Draft,
    Rules,
    SaveDraft,
    UpdateRules,
)
from backend.service.application.annotations import AnnotationService
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceConflictError,
)
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationEventRecord,
    AnnotationJobRecord,
    AnnotationSampleRecord,
    AutoAnnotationRunRecord,
    AutoAnnotationSampleRecord,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    now,
)


@pytest.fixture
def workspace(tmp_path):
    """只创建本组测试需要的表和独立数据库。"""
    factory = SessionFactory(
        DatabaseSettings(url="sqlite:///" + (tmp_path / "editing.db").as_posix())
    )
    for model in (
        AnnotationJobRecord,
        AnnotationSampleRecord,
        AnnotationEventRecord,
        AutoAnnotationRunRecord,
        AutoAnnotationSampleRecord,
    ):
        model.__table__.create(factory.engine)
    rules = Rules(categories=[{"id": 0, "name": "bolt"}, {"id": 1, "name": "nut"}])
    with annotation_transaction(factory) as repo:
        repo.session.add(
            AnnotationJobRecord(
                id="job",
                project_id="project",
                name="标注",
                task_type="detection",
                state="available",
                revision=1,
                rules_revision=1,
                rules=rules.model_dump(mode="json"),
                source={},
                created_by="editor",
                created_at=now(),
                updated_at=now(),
            )
        )
        repo.session.flush()
        for index in range(3):
            draft = (
                Draft(
                    objects=[
                        {
                            "id": f"object-{index}",
                            "category_id": min(index, 1),
                            "bbox": [1, 2, 10, 20],
                        }
                    ]
                )
                if index < 2
                else Draft(disposition="negative")
            )
            repo.session.add(
                AnnotationSampleRecord(
                    job_id="job",
                    id=str(index),
                    ordinal=index,
                    file_name=f"{index}.png",
                    width=100,
                    height=80,
                    image_key="owned.png",
                    image_digest="a" * 64,
                    split="train",
                    source={},
                    draft=draft.model_dump(mode="json"),
                    revision=2,
                    status="annotated",
                    annotation_source="manual",
                )
            )
    try:
        yield AnnotationService(factory, None), factory, rules
    finally:
        factory.engine.dispose()


def test_skip_and_resume_keep_objects(workspace):
    """跳过保留既有标注对象；恢复直接回到已标注状态。"""
    service, factory, _ = workspace
    with annotation_transaction(factory) as repo:
        sample = repo.sample("job", "0")
    skipped = Draft.model_validate(
        {**sample["draft"], "disposition": "skipped", "reason": "图像模糊"}
    )
    result = service.save(
        "job",
        "0",
        SaveDraft(expected_revision=2, expected_rules_revision=1, draft=skipped),
        "editor",
    )
    assert result["draft"]["objects"] == sample["draft"]["objects"]
    assert result["status"] == "skipped"
    resumed = service.save(
        "job",
        "0",
        SaveDraft(
            expected_revision=3,
            expected_rules_revision=1,
            draft=skipped.model_copy(update={"disposition": "normal", "reason": ""}),
        ),
        "editor",
    )
    assert resumed["status"] == "annotated"
    assert resumed["annotation_source"] == "manual"
    assert resumed["draft"]["objects"] == sample["draft"]["objects"]


def test_semantic_rules_only_invalidate_affected_samples(workspace):
    """改一类仅失效引用该类及依赖完整类别的无目标样本。"""
    service, factory, rules = workspace
    modified = rules.model_copy(deep=True)
    modified.categories[0].name = "screw"
    body = UpdateRules(
        request_id="rename",
        expected_revision=1,
        rules=modified,
        confirm_invalidation=True,
    )
    assert service.rules("job", body, "manager", preview=True)["affected_samples"] == 2
    with pytest.raises(PermissionDeniedError):
        service.rules("job", body, "editor", can_manage=False)
    service.rules("job", body, "manager")
    with annotation_transaction(factory) as repo:
        s0 = repo.sample("job", "0")
        s2 = repo.sample("job", "2")
        assert s0["status"] == "annotated" and s0["revision"] == 3
        assert s2["status"] == "annotated" and s2["revision"] == 3
        untouched = repo.sample("job", "1")
        assert untouched["status"] == "annotated" and untouched["revision"] == 2
        assert untouched["annotation_source"] == "manual"
    assert service.get("job")["rules_revision"] == 2
    assert service.rules("job", body, "manager")["revision"] == 2


def test_color_and_order_preserve_annotation_source_and_rules_revision(workspace):
    """展示颜色和顺序可由写权限调整，不重算规则版本也不重置样本状态。"""
    service, factory, rules = workspace
    modified = deepcopy(rules)
    modified.categories.reverse()
    modified.categories[0].color = "#123456"
    body = UpdateRules(request_id="color", expected_revision=1, rules=modified)
    assert (
        service.rules("job", body, "editor", preview=True, can_manage=False)[
            "affected_samples"
        ]
        == 0
    )
    service.rules("job", body, "editor", can_manage=False)
    assert service.get("job")["rules_revision"] == 1
    with annotation_transaction(factory) as repo:
        assert all(
            s["status"] == "annotated" and s["revision"] == 2
            for s in repo.samples("job")["items"]
        )


def test_batch_skip_and_clear_atomic_conflict_and_idempotency(workspace):
    """批量跳过与清空绑定规则修订；规则冲突整体拦截，重放保持幂等。"""
    service, factory, _ = workspace
    with annotation_transaction(factory) as repo:
        for sample in repo.samples("job")["items"][:2]:
            repo.update_sample("job", sample["id"], 2, status="unannotated", annotation_source="none")
    body = BatchSampleActionRequest(
        request_id="skip-batch",
        expected_rules_revision=1,
        action="skip",
        reason="遮挡",
        sample_ids=["0", "1"],
    )
    res = service.batch_sample_action("job", body, "editor")
    assert res["updated_count"] == 2
    assert service.batch_sample_action("job", body, "editor") == res
    stale_clear = BatchSampleActionRequest(
        request_id="clear-batch-stale",
        expected_rules_revision=99,
        action="clear",
        sample_ids=["0", "1"],
    )
    with pytest.raises(ResourceConflictError):
        service.batch_sample_action("job", stale_clear, "editor")
    with annotation_transaction(factory) as repo:
        assert repo.sample("job", "0")["status"] == "skipped"
    clear = BatchSampleActionRequest(
        request_id="clear-batch",
        expected_rules_revision=1,
        action="clear",
        sample_ids=["0", "1"],
    )
    assert service.batch_sample_action("job", clear, "editor")["updated_count"] == 2
    with annotation_transaction(factory) as repo:
        assert all(
            s["status"] == "unannotated" and s["draft"]["objects"] == []
            for s in repo.samples("job")["items"][:2]
        )


def test_skipped_objects_still_require_valid_geometry(workspace):
    """跳过不能绕过原图坐标校验。"""
    service, _, _ = workspace
    with pytest.raises(InvalidRequestError):
        service.save(
            "job",
            "0",
            SaveDraft(
                expected_revision=2,
                expected_rules_revision=1,
                draft=Draft(
                    disposition="skipped",
                    reason="模糊",
                    objects=[{"id": "bad", "category_id": 0, "bbox": [0, 0, 101, 10]}],
                ),
            ),
            "editor",
        )
