"""阶段 6C 自动标注参考集量化评估与主动学习难例排序测试。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.project_bootstrap import (
    LocalProjectBootstrapService,
    ProjectBootstrapRequest,
)
from backend.service.domain.auto_annotation_metrics import (
    evaluate_run_against_reference,
)
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationJobRecord,
    AnnotationSampleRecord,
    AutoAnnotationRunRecord,
    AutoAnnotationSampleRecord,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    now,
)
from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity
from backend.service.settings import BackendServiceSettings
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)


def _sample_job(task_type: str = "detection") -> dict:
    return {
        "task_type": task_type,
        "rules": {
            "categories": [
                {"id": 0, "name": "bolt", "color": "#3385ff", "enabled": True},
                {"id": 1, "name": "nut", "color": "#00d992", "enabled": True},
            ]
        },
    }


def _box_candidate(cid: str, category_id: int, bbox: list[float], score: float | None, rotation: float = 0.0) -> dict:
    return {
        "id": cid,
        "object": {
            "id": cid,
            "category_id": category_id,
            "bbox": bbox,
            "polygons": [],
            "rle": None,
            "keypoints": [],
            "rotation": rotation,
        },
        "model_label": "cls",
        "score": score,
        "score_kind": "confidence" if score is not None else None,
        "state": "pending",
    }


def test_evaluate_run_against_reference_unavailable_when_empty():
    """没有已复核参考样本时返回 available=False 与清晰原因。"""
    result = evaluate_run_against_reference(
        _sample_job("detection"),
        [],
        total_run_samples=5,
        iou_threshold=0.5,
    )
    assert result["available"] is False
    assert result["reason"] == "no_approved_reference_samples"
    assert result["reference_sample_count"] == 0
    assert result["total_run_samples"] == 5
    assert result["precision"] is None
    assert result["recall"] is None
    assert result["f1"] is None
    assert result["mean_iou"] is None
    assert result["per_class"] == []


def test_evaluate_run_against_reference_detection_greedy_and_per_class():
    """目标检测按置信度降序执行同类 1-to-1 贪心 IoU 匹配，正确累计 TP/FP/FN。"""
    samples = [
        {
            "sample_id": "s1",
            "gt_objects": [
                {"id": "gt1", "category_id": 0, "bbox": [10, 10, 40, 40], "rotation": 0},
                {"id": "gt2", "category_id": 1, "bbox": [100, 100, 30, 30], "rotation": 0},
            ],
            "candidates": [
                # 最高分精准命中 gt1（IoU = 1.0）
                _box_candidate("p1", 0, [10, 10, 40, 40], 0.92),
                # 重复重叠同一 GT 的次高分框记为 FP
                _box_candidate("p2", 0, [12, 10, 40, 40], 0.65),
            ],
        }
    ]
    res = evaluate_run_against_reference(
        _sample_job("detection"), samples, total_run_samples=3, iou_threshold=0.5
    )
    assert res["available"] is True
    assert res["geometry_mode"] == "bbox"
    assert res["reference_sample_count"] == 1
    assert res["tp"] == 1
    assert res["fp"] == 1
    assert res["fn"] == 1
    assert res["precision"] == 0.5
    assert res["recall"] == 0.5
    assert res["f1"] == 0.5
    assert res["mean_iou"] == 1.0
    assert [c["category_id"] for c in res["per_class"]] == [0, 1]
    assert res["per_class"][0]["tp"] == 1 and res["per_class"][0]["fp"] == 1
    assert res["per_class"][1]["fn"] == 1 and res["per_class"][1]["recall"] == 0.0


def test_evaluate_run_against_reference_obb_polygon_and_classification():
    """支持 OBB 旋转框 IoU、分割多边形外接框与分类 Top-1 指标。"""
    # 1. OBB：旋转角度差异在 0.5 阈值下可命中或拒收
    obb_samples = [
        {
            "sample_id": "o1",
            "gt_objects": [{"id": "g1", "category_id": 0, "bbox": [20, 20, 60, 20], "rotation": 0}],
            "candidates": [_box_candidate("p1", 0, [20, 20, 60, 20], 0.85, rotation=35)],
        }
    ]
    obb_loose = evaluate_run_against_reference(_sample_job("obb"), obb_samples, total_run_samples=1, iou_threshold=0.3)
    obb_strict = evaluate_run_against_reference(_sample_job("obb"), obb_samples, total_run_samples=1, iou_threshold=0.75)
    assert obb_loose["geometry_mode"] == "obb"
    assert obb_loose["tp"] == 1
    assert obb_strict["tp"] == 0 and obb_strict["fp"] == 1

    # 2. Segmentation：无 bbox 时按多边形外接包围框计算
    seg_samples = [
        {
            "sample_id": "sg1",
            "gt_objects": [{"id": "g1", "category_id": 0, "polygons": [[10, 10, 50, 10, 50, 50, 10, 50]]}],
            "candidates": [
                {
                    "id": "ps1",
                    "object": {
                        "id": "ps1",
                        "category_id": 0,
                        "bbox": None,
                        "polygons": [[10, 10, 50, 10, 50, 50, 10, 50]],
                        "rle": None,
                        "keypoints": [],
                        "rotation": 0,
                    },
                    "model_label": "bolt",
                    "score": None,
                    "score_kind": None,
                    "state": "pending",
                }
            ],
        }
    ]
    seg_res = evaluate_run_against_reference(_sample_job("segmentation"), seg_samples, total_run_samples=1)
    assert seg_res["geometry_mode"] == "polygon_bbox"
    assert seg_res["tp"] == 1 and seg_res["mean_iou"] == 1.0

    # 3. Classification：取最高分候选与主标签匹配，mean_iou=None
    cls_samples = [
        {
            "sample_id": "c1",
            "gt_objects": [{"id": "g1", "category_id": 1}],
            "candidates": [
                {"id": "pc1", "object": {"id": "pc1", "category_id": 0}, "score": 0.3},
                {"id": "pc2", "object": {"id": "pc2", "category_id": 1}, "score": 0.9},
            ],
        }
    ]
    cls_res = evaluate_run_against_reference(_sample_job("classification"), cls_samples, total_run_samples=1)
    assert cls_res["geometry_mode"] == "classification"
    assert cls_res["tp"] == 1 and cls_res["precision"] == 1.0 and cls_res["mean_iou"] is None

    with pytest.raises(InvalidRequestError):
        evaluate_run_against_reference(_sample_job("detection"), [], total_run_samples=0, iou_threshold=1.2)


def test_api_metrics_compare_and_hard_sample_sorting(tmp_path):
    """验证 /metrics、/compare 参考指标及 /samples?sort=lowest_confidence|most_candidates 接口。"""
    factory, storage, _ = create_test_runtime(tmp_path, database_name="auto-6c.db")
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage

    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(ProjectBootstrapRequest(project_id="project-1"), initialized_by="test")

    ts = now()
    rules = {
        "categories": [{"id": 0, "name": "bolt", "color": "#3385ff", "enabled": True, "description": ""}],
        "instructions": "",
        "keypoint_names": [],
        "skeleton": [],
    }
    src_cfg = {
        "source": {
            "kind": "deployment",
            "deployment_instance_id": "dep-1",
            "name": "测试部署",
            "model_version_id": "mv-1",
            "model_build_id": None,
            "labels": ["bolt"],
            "revision": "r" * 64,
            "ready": True,
            "device": "CPU",
            "backend": "onnx",
            "runtime_state": "running",
        },
        "input_source": {"kind": "image_batch"},
        "apply_mode": "review_candidates",
        "score_threshold": 0.3,
        "mapping": {"0": 0},
        "rules_revision": 1,
        "grant": {"kind": "user-token", "id": "tok"},
    }

    with annotation_transaction(factory) as domain:
        s = domain.session
        s.add(
            AnnotationJobRecord(
                id="job-6c",
                project_id="project-1",
                name="Stage 6C 作业",
                task_type="detection",
                state="available",
                revision=1,
                rules_revision=1,
                rules=rules,
                source={"kind": "image_batch"},
                created_by="tester",
                created_at=ts,
                updated_at=ts,
            )
        )
        # s1: 已复核参考样本；s2/s3: 未标注样本（用于测试低分与最多候选排序）
        samples_spec = [
            ("s1", 0, "a_approved.jpg", "approved", {"objects": [{"id": "g1", "category_id": 0, "bbox": [10, 10, 50, 50], "rotation": 0}], "disposition": "normal", "reason": ""}),
            ("s2", 1, "b_low_score.jpg", "unannotated", {"objects": [], "disposition": "normal", "reason": ""}),
            ("s3", 2, "c_many_cands.jpg", "unannotated", {"objects": [], "disposition": "normal", "reason": ""}),
            ("s4", 3, "d_zero.jpg", "unannotated", {"objects": [], "disposition": "normal", "reason": ""}),
        ]
        for sid, ord_val, fname, status_val, draft in samples_spec:
            s.add(
                AnnotationSampleRecord(
                    job_id="job-6c",
                    id=sid,
                    ordinal=ord_val,
                    file_name=fname,
                    width=200,
                    height=200,
                    image_key=f"ann/{sid}.png",
                    image_digest="d" * 64,
                    split="train",
                    source={"file_name": fname},
                    draft=draft,
                    revision=0,
                    status=status_val,
                    review={},
                )
            )
        for run_id, task_id in (("run-a", "task-a"), ("run-b", "task-b")):
            s.add(
                TaskRecordEntity(
                    task_id=task_id,
                    task_kind="annotation-auto-label",
                    display_name=run_id,
                    project_id="project-1",
                    created_by="tester",
                    created_at=ts,
                    state="succeeded",
                    progress_json={"percent": 100, "stage": "succeeded"},
                    result_json={},
                )
            )
            s.flush()
            s.add(
                AutoAnnotationRunRecord(
                    id=run_id,
                    job_id="job-6c",
                    task_id=task_id,
                    mode="trial",
                    parent_id=None,
                    request_digest=run_id.ljust(64, "0"),
                    config_digest="c" * 64,
                    config=src_cfg,
                    created_by="tester",
                    created_at=ts,
                )
            )
            s.flush()

        # run-a: s1 命中 GT（F1=1.0），s2 最低分 0.25，s3 最多候选（3 个）
        s.add_all(
            [
                AutoAnnotationSampleRecord(run_id="run-a", sample_id="s1", ordinal=0, image_digest="d" * 64, draft_revision=0, state="succeeded", attempts=1, elapsed_ms=20, candidates=[_box_candidate("a1", 0, [10, 10, 50, 50], 0.91)]),
                AutoAnnotationSampleRecord(run_id="run-a", sample_id="s2", ordinal=1, image_digest="d" * 64, draft_revision=0, state="succeeded", attempts=1, elapsed_ms=22, candidates=[_box_candidate("a2", 0, [10, 10, 20, 20], 0.25)]),
                AutoAnnotationSampleRecord(run_id="run-a", sample_id="s3", ordinal=2, image_digest="d" * 64, draft_revision=0, state="succeeded", attempts=1, elapsed_ms=24, candidates=[_box_candidate("a3", 0, [10, 10, 20, 20], 0.61), _box_candidate("a4", 0, [40, 40, 20, 20], 0.72), _box_candidate("a5", 0, [80, 80, 20, 20], 0.81)]),
                AutoAnnotationSampleRecord(run_id="run-a", sample_id="s4", ordinal=3, image_digest="d" * 64, draft_revision=0, state="succeeded", attempts=1, elapsed_ms=15, candidates=[]),
                # run-b: s1 偏移太大（F1=0.0 at 0.5）
                AutoAnnotationSampleRecord(run_id="run-b", sample_id="s1", ordinal=0, image_digest="d" * 64, draft_revision=0, state="succeeded", attempts=1, elapsed_ms=19, candidates=[_box_candidate("b1", 0, [120, 120, 40, 40], 0.88)]),
            ]
        )

    reader = build_bearer_headers(
        issue_test_user_token(factory, username="reader", scopes=("annotations:read",), project_ids=("project-1",))
    )

    with TestClient(app) as client:
        # 1. /metrics 基于 s1 参考样本返回 precision=1.0, recall=1.0, f1=1.0
        metrics_res = client.get(
            "/api/v1/annotations/jobs/job-6c/auto-label-runs/run-a/metrics?iou_threshold=0.5",
            headers=reader,
        )
        assert metrics_res.status_code == 200, metrics_res.text
        metrics_data = metrics_res.json()
        assert metrics_data["available"] is True
        assert metrics_data["reference_sample_count"] == 1
        assert metrics_data["precision"] == 1.0
        assert metrics_data["f1"] == 1.0

        # 2. /compare 同步携带 left_metrics (run-a: F1=1.0) 和 right_metrics (run-b: F1=0.0)
        cmp_res = client.get(
            "/api/v1/annotations/jobs/job-6c/auto-label-runs/run-a/compare/run-b",
            headers=reader,
        )
        assert cmp_res.status_code == 200, cmp_res.text
        cmp_data = cmp_res.json()
        assert cmp_data["left_metrics"]["f1"] == 1.0
        assert cmp_data["right_metrics"]["f1"] == 0.0

        # 3. /samples?sort=lowest_confidence：s2 (min_score=0.25) 排第一，无分数样本 s4 排末尾
        low_res = client.get(
            "/api/v1/annotations/jobs/job-6c/auto-label-runs/run-a/samples?sort=lowest_confidence",
            headers=reader,
        )
        assert low_res.status_code == 200, low_res.text
        low_items = low_res.json()["items"]
        assert [item["sample_id"] for item in low_items] == ["s2", "s3", "s1", "s4"]
        assert low_items[0]["min_score"] == 0.25

        # 4. /samples?sort=most_candidates：s3 (3 个候选) 排第一
        most_res = client.get(
            "/api/v1/annotations/jobs/job-6c/auto-label-runs/run-a/samples?sort=most_candidates",
            headers=reader,
        )
        assert most_res.status_code == 200, most_res.text
        assert [item["sample_id"] for item in most_res.json()["items"]] == ["s3", "s1", "s2", "s4"]

        # 5. 非法 sort 参数明确返回 400/422 错误
        bad_res = client.get(
            "/api/v1/annotations/jobs/job-6c/auto-label-runs/run-a/samples?sort=invalid_key",
            headers=reader,
        )
        assert bad_res.status_code == 400
