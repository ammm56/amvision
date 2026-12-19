"""Phase 3A 异常检测自动标注全闭环测试（来源发现、单图预标、5 图预览、批量直写与整批撤销）。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from PIL import Image

from backend.service.application.auto_annotation_deployments import (
    normalize_candidates,
)
from backend.service.application.auto_annotations import AutoAnnotationService
from backend.service.application.datasets.imports.service import (
    DatasetImportRequest,
    SqlAlchemyDatasetImportService,
)
from backend.service.application.deployments.anomaly_deployment_service import (
    AnomalyDeploymentInstanceCreateRequest,
    SqlAlchemyAnomalyDeploymentService,
)
from backend.service.application.deployments.published_inference_gateway import (
    PublishedInferenceRequest,
    PublishedInferenceResult,
    _build_published_inference_result,
)
from backend.service.application.runtime.anomaly.runtime import (
    AnomalyPredictionRequest,
    DefaultAnomalyModelRuntime,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    now,
)
from backend.service.infrastructure.persistence.auto_annotation_repository import (
    AutoAnnotationRepository,
)
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentRuntimeStateRecord,
)
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend
from backend.workers.training.anomaly_training_queue_worker import (
    AnomalyTrainingQueueWorker,
)
from tests.api_test_support import (
    build_test_headers,
    create_api_test_context,
    dispatch_queue_outbox,
)


def _make_rgb(seed: int, *, with_defect: bool = False, size: int = 128) -> np.ndarray:
    """生成带高对比缺陷块的合成工业图。"""

    rng = np.random.default_rng(seed)
    base = np.full((size, size, 3), 120, dtype=np.int16)
    noise = rng.integers(-6, 7, size=(size, size, 3), dtype=np.int16)
    arr = np.clip(base + noise, 0, 255).astype(np.uint8)
    if with_defect:
        arr[36:80, 36:80] = np.array([250, 20, 20], dtype=np.uint8)
    return arr


def _png_bytes(arr: np.ndarray) -> bytes:
    """编码图像数组为 PNG 字节流。"""

    buf = BytesIO()
    Image.fromarray(arr, mode="RGB" if arr.ndim == 3 else "L").save(buf, format="PNG")
    return buf.getvalue()


class _InProcessAnomalyPublishedGateway:
    """使用真实 DefaultAnomalyModelRuntime 会话的进程内 PublishedInferenceGateway 测试替身。"""

    def __init__(self, *, session) -> None:
        self._session = session

    def infer(self, request: PublishedInferenceRequest) -> PublishedInferenceResult:
        """执行真实异常推理并经由正式结果构建器返回 PublishedInferenceResult。"""

        assert request.task_type == "anomaly"
        # 异常推理严格忽略临时 score_threshold
        assert request.score_threshold is None
        image_key = str(request.image_payload.get("object_key") or "")
        exec_res = self._session.predict(
            AnomalyPredictionRequest(
                input_uri=image_key,
                save_result_image=False,
                gray_zone_margin=float(request.gray_zone_margin or 0.0),
            )
        )
        return _build_published_inference_result(
            task_type="anomaly",
            deployment_instance_id=request.deployment_instance_id,
            instance_id="inproc-anomaly-0",
            execution_result=exec_res,
        )


@pytest.mark.parametrize("invalid", [
    {},
    {"is_anomalous": "false"},
    {"verdict": "unknown"},
    {"verdict": "normal", "is_anomalous": True},
    {"verdict": "anomaly", "is_anomalous": False},
])
def test_anomaly_invalid_decision_cannot_be_written_as_normal(invalid: dict[str, object]) -> None:
    """判定缺失或冲突时禁止自动写入，旧记录的摘要不得标记为正常。"""
    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.models.inference.direct_inference_record_service import (
        build_result_summary,
    )

    payload = {"anomaly_score": 0.8, "decision_threshold": 0.4, "pixel_threshold": 0.6, **invalid}
    summary = build_result_summary("anomaly", payload)
    assert summary["verdict"] is None
    assert summary["is_anomalous"] is None
    with pytest.raises(InvalidRequestError, match="判定"):
        normalize_candidates(
            {"image_width": 128, "image_height": 128, "anomaly": payload},
            run_id="decision-check",
            sample={"id": "s-1", "width": 128, "height": 128},
            config={"mapping": {"0": None, "1": 7}, "source": {"labels": ["normal", "anomaly"]}},
            job={"task_type": "anomaly", "rules": {"categories": [{"id": 7, "name": "划痕"}]}},
        )


def test_normalize_anomaly_candidates_normal_regions_and_bbox_fallback() -> None:
    """验证正常样本、带多边形缺陷区域、bbox 回退及图像级异常候选规范化。"""

    job = {
        "task_type": "anomaly",
        "rules": {"categories": [{"id": 7, "name": "划痕"}]},
    }
    config = {
        "mapping": {"0": None, "1": 7},
        "source": {"labels": ["normal", "anomaly"]},
        "score_threshold": 0.3,
    }
    sample = {"id": "s-1", "width": 128, "height": 128}

    # 1. 正常样本 -> 1 条图像级判定候选且 object=None
    normal_cands = normalize_candidates(
        {
            "image_width": 128,
            "image_height": 128,
            "anomaly": {
                "verdict": "normal",
                "is_anomalous": False,
                "anomaly_score": 0.18,
                "decision_threshold": 0.55,
                "pixel_threshold": 0.5,
                "defect_regions": [],
            },
        },
        run_id="r-1",
        sample=sample,
        config=config,
        job=job,
    )
    assert len(normal_cands) == 1
    assert normal_cands[0]["is_anomalous"] is False
    assert normal_cands[0]["object"] is None
    assert normal_cands[0]["verdict"] == "normal"

    # 2. 异常样本（1 个多边形 + 1 个仅含 bbox_xyxy 的回退区域）
    defect_cands = normalize_candidates(
        {
            "image_width": 128,
            "image_height": 128,
            "anomaly": {
                "verdict": "anomaly",
                "is_anomalous": True,
                "anomaly_score": 0.91,
                "decision_threshold": 0.55,
                "pixel_threshold": 0.5,
                "defect_regions": [
                    {
                        "region_id": 1,
                        "bbox_xyxy": [10, 10, 40, 40],
                        "max_score": 0.91,
                        "polygon": [[10, 10], [40, 10], [40, 40], [10, 40]],
                    },
                    {
                        "region_id": 2,
                        "bbox_xyxy": [60, 60, 90, 85],
                        "max_score": 0.78,
                        "polygon": [],
                    },
                ],
            },
        },
        run_id="r-1",
        sample=sample,
        config=config,
        job=job,
    )
    assert len(defect_cands) == 2
    for cand in defect_cands:
        assert cand["is_anomalous"] is True
        obj = cand["object"]
        assert obj is not None
        assert obj["category_id"] == 7
        assert obj["bbox"] is None
        assert obj["rle"] is None
        assert len(obj["polygons"]) == 1
        assert len(obj["polygons"][0]) >= 6

    # 3. 图像级异常（无像素区域）
    img_only = normalize_candidates(
        {
            "image_width": 128,
            "image_height": 128,
            "anomaly": {
                "verdict": "anomaly",
                "is_anomalous": True,
                "anomaly_score": 0.72,
                "decision_threshold": 0.55,
                "pixel_threshold": 0.5,
                "defect_regions": [],
            },
        },
        run_id="r-1",
        sample=sample,
        config=config,
        job=job,
    )
    assert len(img_only) == 1
    assert img_only[0]["is_anomalous"] is True
    assert img_only[0]["object"] is None


def test_anomaly_auto_annotation_sources_quick_predict_preview_batch_and_undo(
    tmp_path: Path,
) -> None:
    """端到端验证异常部署自动标注发现、单图预标、5 图只读预览、批量直写与一键撤销。"""

    ctx = create_api_test_context(
        tmp_path,
        database_name="phase3a_auto_annot.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    factory, storage = ctx.session_factory, ctx.dataset_storage
    headers = build_test_headers(
        scopes=(
            "models:read,models:write,datasets:read,datasets:write,"
            "tasks:read,tasks:write,annotations:read,annotations:write,annotations:run"
        )
    )
    project_id = "project-1"

    try:
        # 1. 导入 MVTec ZIP 并离线训练 PatchCore 模型
        zip_path = tmp_path / "mvtec_auto_annot.zip"
        with ZipFile(zip_path, "w") as zf:
            for i in range(4):
                zf.writestr(f"train/good/ok_{i}.png", _png_bytes(_make_rgb(i)))
            for i in range(2):
                zf.writestr(f"test/good/test_ok_{i}.png", _png_bytes(_make_rgb(40 + i)))
            for i in range(2):
                zf.writestr(
                    f"test/scratch/test_ng_{i}.png",
                    _png_bytes(_make_rgb(80 + i, with_defect=True)),
                )
                mask = np.zeros((128, 128), dtype=np.uint8)
                mask[36:80, 36:80] = 255
                zf.writestr(f"ground_truth/scratch/test_ng_{i}_mask.png", _png_bytes(mask))

        imp = SqlAlchemyDatasetImportService(
            session_factory=factory,
            dataset_storage=storage,
        ).import_dataset(
            DatasetImportRequest(
                project_id=project_id,
                dataset_id="ds-phase3a-auto",
                package_file_name=zip_path.name,
                task_type="anomaly",
                format_type=None,
            ),
            package_file=BytesIO(zip_path.read_bytes()),
        )
        dataset_version_id = imp.dataset_version.dataset_version_id
        claiming_queue = TaskAttemptClaimingQueueBackend(
            queue_backend=ctx.queue_backend,
            session_factory=factory,
        )

        with ctx.client as client:
            train_resp = client.post(
                "/api/v1/models/anomaly/training-tasks",
                headers=headers,
                json={
                    "project_id": project_id,
                    "dataset_version_id": dataset_version_id,
                    "model_type": "patchcore",
                    "model_scale": "default",
                    "output_model_name": "auto-annot-patchcore",
                    "execution": {
                        "max_epochs": 1,
                        "input_size": {"width": 128, "height": 128},
                        "batch": {"mode": "fixed", "size": 2},
                    },
                    "parameters": {
                        "runtime": {"device": "cpu", "seed": 42},
                        "model": {"coreset_sampling_ratio": 0.5, "num_neighbors": 3},
                    },
                },
            )
            assert train_resp.status_code == 202, train_resp.text
            train_task_id = train_resp.json()["task_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            assert (
                AnomalyTrainingQueueWorker(
                    session_factory=factory,
                    dataset_storage=storage,
                    queue_backend=claiming_queue,
                ).run_once()
                is True
            )

            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                model_version_id = str(
                    uow.tasks.get_task(train_task_id).result["model_version_id"]
                )
            finally:
                uow.close()

            # 停止测试进程内的后台协调线程，避免向 DB 写入 running 模拟状态时触发真实子进程拉起
            runtime_obj = getattr(client.app.state, "backend_service_runtime", None)
            if runtime_obj is not None:
                runtime_obj.deployment_runtime_reconciler.stop()

            # 2. 创建异常部署实例并将 sync 通道标记为 running，加载真实推理会话挂入 app.state
            dep_service = SqlAlchemyAnomalyDeploymentService(
                session_factory=factory,
                dataset_storage=storage,
            )
            deployment = dep_service.create_deployment_instance(
                AnomalyDeploymentInstanceCreateRequest(
                    project_id=project_id,
                    model_type="patchcore",
                    model_version_id=model_version_id,
                    runtime_backend="pytorch",
                    device_name="cpu",
                    display_name="patchcore-auto-label-deploy",
                ),
                created_by="test-user",
            )
            dep_id = deployment.deployment_instance_id
            with factory.create_session() as db:
                state_row = db.get(DeploymentRuntimeStateRecord, (dep_id, "sync"))
                if state_row is None:
                    db.add(
                        DeploymentRuntimeStateRecord(
                            deployment_instance_id=dep_id,
                            runtime_mode="sync",
                            desired_state="running",
                            observed_state="running",
                            created_at=now(),
                            updated_at=now(),
                        )
                    )
                else:
                    state_row.desired_state = "running"
                    state_row.observed_state = "running"
                    state_row.updated_at = now()
                db.commit()

            runtime_target = dep_service.resolve_inference_target(dep_id)
            live_session = DefaultAnomalyModelRuntime().load_session(
                dataset_storage=storage,
                runtime_target=runtime_target,
            )
            client.app.state.published_inference_gateway = _InProcessAnomalyPublishedGateway(
                session=live_session
            )

            # 3. 创建 anomaly 标注作业（不复制原标注，全部样本初始为 unannotated）
            job_resp = client.post(
                "/api/v1/annotations/jobs",
                headers=headers,
                json={
                    "request_id": "req-create-anomaly-job-1",
                    "project_id": project_id,
                    "name": "异常自动标注作业",
                    "task_type": "anomaly",
                    "source_kind": "dataset_version_snapshot",
                    "dataset_version_id": dataset_version_id,
                    "copy_annotations": False,
                    "rules": {
                        "categories": [{"id": 1, "name": "表面缺陷", "color": "#ff5500"}]
                    },
                },
            )
            assert job_resp.status_code == 202, job_resp.text
            job_id = job_resp.json()["job_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            workspace_worker = DatasetWorkspaceQueueWorker(
                session_factory=factory,
                dataset_storage=storage,
                queue_backend=ctx.queue_backend,
                worker_id="anomaly-annot-job-worker",
            )
            assert workspace_worker.run_once() is True
            job_detail = client.get(
                f"/api/v1/annotations/jobs/{job_id}",
                headers=headers,
            )
            assert job_detail.status_code == 200, job_detail.text
            job = job_detail.json()

            samples_resp = client.get(
                f"/api/v1/annotations/jobs/{job_id}/samples",
                headers=headers,
                params={"limit": 50},
            )
            assert samples_resp.status_code == 200
            all_samples = samples_resp.json()["items"]
            normal_sample = next(s for s in all_samples if "test_ok_" in s["file_name"])
            defect_sample = next(s for s in all_samples if "test_ng_" in s["file_name"])

            # 4. 来源发现：自动列出异常部署并暴露只读锁定阈值
            src_resp = client.get(
                f"/api/v1/annotations/jobs/{job_id}/auto-label-sources",
                headers=headers,
            )
            assert src_resp.status_code == 200, src_resp.text
            sources = src_resp.json()["items"]
            assert len(sources) == 1
            src = sources[0]
            assert src["deployment_instance_id"] == dep_id
            assert src["task_type"] == "anomaly"
            assert src["ready"] is True
            assert src["labels"] == ["normal", "anomaly"]
            assert src["decision_threshold"] == pytest.approx(
                live_session.session_info.decision_threshold
            )
            assert src["pixel_threshold"] == pytest.approx(
                live_session.session_info.pixel_threshold
            )

            # 5. 单图交互预标（quick-predict）：正常图 vs 缺陷图（支持仅映射缺陷键 "1"）
            qp_ok = client.post(
                f"/api/v1/annotations/jobs/{job_id}/samples/{normal_sample['id']}/quick-predict",
                headers=headers,
                json={
                    "source_kind": "deployment",
                    "deployment_instance_id": dep_id,
                    "source_revision": src["revision"],
                    "expected_draft_revision": normal_sample["revision"],
                    "expected_rules_revision": job["rules_revision"],
                    "category_mapping": {"1": 1},
                },
            )
            assert qp_ok.status_code == 200, qp_ok.text
            qp_ok_body = qp_ok.json()
            assert qp_ok_body["is_anomalous"] is False
            assert qp_ok_body["verdict"] == "normal"
            assert qp_ok_body["objects"] == []

            qp_ng = client.post(
                f"/api/v1/annotations/jobs/{job_id}/samples/{defect_sample['id']}/quick-predict",
                headers=headers,
                json={
                    "source_kind": "deployment",
                    "deployment_instance_id": dep_id,
                    "source_revision": src["revision"],
                    "expected_draft_revision": defect_sample["revision"],
                    "expected_rules_revision": job["rules_revision"],
                    "category_mapping": {"0": None, "1": 1},
                },
            )
            assert qp_ng.status_code == 200, qp_ng.text
            qp_ng_body = qp_ng.json()
            assert qp_ng_body["is_anomalous"] is True
            assert qp_ng_body["verdict"] == "anomaly"
            assert qp_ng_body["anomaly_score"] > qp_ok_body["anomaly_score"]
            assert len(qp_ng_body["objects"]) >= 1
            assert qp_ng_body["objects"][0]["bbox"] is None
            assert len(qp_ng_body["objects"][0]["polygons"]) >= 1

            # 6. 先抽 5 张预览（严格不落库）
            preview_resp = client.post(
                f"/api/v1/annotations/jobs/{job_id}/auto-label/preview",
                headers=headers,
                json={
                    "source_kind": "deployment",
                    "deployment_instance_id": dep_id,
                    "source_revision": src["revision"],
                    "expected_rules_revision": job["rules_revision"],
                    "sample_ids": [normal_sample["id"], defect_sample["id"]],
                    "category_mapping": {"1": 1},
                },
            )
            assert preview_resp.status_code == 200, preview_resp.text
            preview_items = {item["sample_id"]: item for item in preview_resp.json()["items"]}
            assert preview_items[normal_sample["id"]]["is_anomalous"] is False
            assert preview_items[normal_sample["id"]]["objects"] == []
            assert preview_items[defect_sample["id"]]["is_anomalous"] is True
            assert len(preview_items[defect_sample["id"]]["objects"]) >= 1

            # 强断言预览绝未修改数据库样本状态与 revision
            for sid in (normal_sample["id"], defect_sample["id"]):
                check_s = client.get(
                    f"/api/v1/annotations/jobs/{job_id}/samples/{sid}",
                    headers=headers,
                ).json()
                assert check_s["status"] == "unannotated"
                assert check_s["revision"] == 0

            # 7. 提交批量自动标注任务并执行写入，验证正常/异常样本均落盘为 annotated
            run_resp = client.post(
                f"/api/v1/annotations/jobs/{job_id}/auto-label-runs",
                headers=headers,
                json={
                    "request_id": "req-anomaly-batch-1",
                    "source_kind": "deployment",
                    "deployment_instance_id": dep_id,
                    "source_revision": src["revision"],
                    "expected_rules_revision": job["rules_revision"],
                    "sample_ids": [normal_sample["id"], defect_sample["id"]],
                    "category_mapping": {"0": None, "1": 1},
                    "write_strategy": "unannotated_only",
                },
            )
            assert run_resp.status_code == 202, run_resp.text
            run_id = run_resp.json()["id"]

            auto_svc = AutoAnnotationService(factory, storage)
            with annotation_transaction(factory) as domain:
                repo = AutoAnnotationRepository(domain.session)
                run_row = repo.run(job_id, run_id)
                current_job = domain.job(job_id)
                for row in repo.results(run_id):
                    sample_dict = domain.sample(job_id, row.sample_id)
                    cands, elapsed_ms = auto_svc.infer_single_sample_sync(
                        job=current_job,
                        sample=sample_dict,
                        config=run_row.config,
                        actor=run_row.created_by,
                        published_gateway=client.app.state.published_inference_gateway,
                        workflow_runtime_service=None,
                    )
                    row.state = "succeeded"
                    row.elapsed_ms = elapsed_ms
                    row.candidates = cands
                    auto_svc.apply_sample_result(domain, repo, run_row, row, run_row.created_by)

            normal_after = client.get(
                f"/api/v1/annotations/jobs/{job_id}/samples/{normal_sample['id']}",
                headers=headers,
            ).json()
            defect_after = client.get(
                f"/api/v1/annotations/jobs/{job_id}/samples/{defect_sample['id']}",
                headers=headers,
            ).json()
            assert normal_after["status"] == "annotated"
            assert normal_after["annotation_source"] == "auto"
            assert normal_after["draft"]["is_anomalous"] is False
            assert normal_after["draft"]["objects"] == []

            assert defect_after["status"] == "annotated"
            assert defect_after["annotation_source"] == "auto"
            assert defect_after["draft"]["is_anomalous"] is True
            assert len(defect_after["draft"]["objects"]) >= 1

            run_summary = client.get(
                f"/api/v1/annotations/jobs/{job_id}/auto-label-runs/{run_id}",
                headers=headers,
            ).json()
            assert run_summary["applied_samples"] == 2
            assert run_summary["applied_objects"] == len(defect_after["draft"]["objects"])

            # 8. 一键整批撤销，确认正常与异常样本全部回滚至 unannotated 且 is_anomalous=None
            undo_resp = client.post(
                f"/api/v1/annotations/jobs/{job_id}/auto-label-runs/{run_id}/undo",
                headers=headers,
                json={"request_id": "req-undo-anomaly-1"},
            )
            assert undo_resp.status_code == 200, undo_resp.text
            assert undo_resp.json()["reverted_samples"] == 2

            for sid in (normal_sample["id"], defect_sample["id"]):
                reverted = client.get(
                    f"/api/v1/annotations/jobs/{job_id}/samples/{sid}",
                    headers=headers,
                ).json()
                assert reverted["status"] == "unannotated"
                assert reverted["draft"]["is_anomalous"] is None
                assert reverted["draft"]["objects"] == []
    finally:
        factory.engine.dispose()
