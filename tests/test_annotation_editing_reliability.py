"""草稿保留、精确规则失效和批量复核的事务验证。"""

from copy import deepcopy
import pytest
from backend.contracts.annotations import (
    BatchReview,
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
    AnnotationJobRecord,
    AnnotationSampleRecord,
    AnnotationEventRecord,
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
                    status="approved",
                    review={"actor": "reviewer", "revision": 1, "rules_revision": 1},
                )
            )
    try:
        yield AnnotationService(factory, None), factory, rules
    finally:
        factory.engine.dispose()


def test_skip_and_resume_keep_objects_but_invalidate_review(workspace):
    """跳过保留内容并排除复核；恢复不会重新继承审核通过。"""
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
    assert result["status"] == "skipped" and not result["review"]
    batch = BatchReview(
        request_id="skip-submit",
        expected_rules_revision=1,
        action="submit",
        samples=[{"sample_id": "0", "expected_revision": 3}],
    )
    assert service.batch_review("job", batch, "editor", preview=True)["eligible"] == 0
    with pytest.raises(ResourceConflictError):
        service.batch_review("job", batch, "editor")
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
    assert resumed["status"] == "draft" and not resumed["review"]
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
        assert repo.sample("job", "0")["status"] == "draft"
        assert repo.sample("job", "2")["status"] == "draft"
        untouched = repo.sample("job", "1")
        assert untouched["status"] == "approved" and untouched["revision"] == 2
        assert untouched["review"]["rules_revision"] == 1
    assert service.get("job")["rules_revision"] == 2
    assert service.rules("job", body, "manager")["revision"] == 2


def test_color_and_order_preserve_review_and_rules_revision(workspace):
    """展示颜色和顺序可由写权限调整，不制造新的审核依据。"""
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
            s["status"] == "approved" and s["revision"] == 2
            for s in repo.samples("job")["items"]
        )


def test_batch_submit_return_atomic_conflict_and_idempotency(workspace):
    """批量提交和退回绑定每图修订；失败整批回滚，重放不重复审核。"""
    service, factory, _ = workspace
    with annotation_transaction(factory) as repo:
        for sample in repo.samples("job")["items"][:2]:
            repo.update_sample("job", sample["id"], 2, status="draft", review={})
    body = BatchReview(
        request_id="submit",
        expected_rules_revision=1,
        action="submit",
        samples=[{"sample_id": str(i), "expected_revision": 3} for i in range(2)],
    )
    assert service.batch_review("job", body, "editor")["eligible"] == 2
    assert service.batch_review("job", body, "editor")["eligible"] == 2
    returned = BatchReview(
        request_id="return",
        expected_rules_revision=1,
        action="return",
        reason="边界不完整",
        samples=[
            {"sample_id": "0", "expected_revision": 4},
            {"sample_id": "1", "expected_revision": 3},
        ],
    )
    with pytest.raises(ResourceConflictError):
        service.batch_review("job", returned, "reviewer")
    with annotation_transaction(factory) as repo:
        assert repo.sample("job", "0")["status"] == "pending_review"
    returned.samples[1].expected_revision = 4
    service.batch_review("job", returned, "reviewer")
    with annotation_transaction(factory) as repo:
        assert all(
            s["status"] == "returned" and s["review"]["reason"] == "边界不完整"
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
