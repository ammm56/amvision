"""训练部署自动标注的项目权限、Outbox、候选和草稿回归。"""

from contextlib import ExitStack
from io import BytesIO
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
)
from backend.service.application.auto_annotation_deployments import normalize_candidates
from backend.service.application.deployments.deployment_instance_service import (
    DeploymentInstanceCreateRequest,
    SqlAlchemyDeploymentInstanceService,
)
from backend.service.application.models.inference.inference_gateway import (
    AsyncInferenceGatewayDispatcher,
)
from backend.service.application.project_bootstrap import (
    LocalProjectBootstrapService,
    ProjectBootstrapRequest,
)
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    now,
)
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentRuntimeStateRecord,
)
from backend.service.infrastructure.persistence.local_auth_orm import (
    LocalAuthUserTokenRecord,
)
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    build_valid_test_png_bytes,
    create_test_runtime,
    issue_test_user_token,
)
from tests.yolox_test_support import seed_yolox_model_version


def test_classification_candidate_has_mapped_category_and_no_geometry():
    """分类候选保留最高类别分数，输出单标签草稿对象。"""
    candidates = normalize_candidates(
        {
            "image_width": 16,
            "image_height": 12,
            "top_category": {"class_id": 1, "probability": 0.9},
        },
        run_id="class-run",
        sample={"id": "class-sample", "width": 16, "height": 12},
        config={
            "mapping": {"0": None, "1": 8},
            "source": {"labels": ["normal", "defect"]},
            "score_threshold": 0.4,
        },
        job={
            "task_type": "classification",
            "rules": {"categories": [{"id": 8, "name": "异常"}]},
        },
    )
    (candidate,) = candidates
    assert candidate["object"]["category_id"] == 8
    assert candidate["object"]["bbox"] is None
    assert (
        candidate["model_label"] == "defect"
        and candidate["score_kind"] == "probability"
    )


def test_trial_batch_and_candidate_authorization(tmp_path):
    """真实标注队列逐图执行，批量引用试跑，并保护未授权项目和草稿。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="auto-tests.db"
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    app.state.detection_async_inference_service_id = "auto-annotations-test"
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )
    client = TestClient(app)
    calls = []
    invalid = set()
    cancel_on = []

    def execute(*, process_config, request, request_id):
        """通过真实网关消费请求，替代部署进程执行张量计算。"""
        assert (
            request_id and process_config.runtime_target.model_version_id == version_id
        )
        calls.append(request.input_uri)
        if cancel_on:
            cancelled = client.post(cancel_on.pop() + "/cancel", headers=runner)
            assert cancelled.status_code == 200, cancelled.text
        with Image.open(storage.resolve(request.input_uri)) as image:
            width, height = image.size
        return {
            "execution_result": {
                "image_width": width,
                "image_height": height,
                "detections": [
                    {
                        "bbox_xyxy": [0, 0, width, height],
                        "class_id": 99 if request.input_uri in invalid else 0,
                        "score": 0.9,
                    }
                ],
            }
        }

    def work():
        """先派发 Outbox，再由正常工作区 worker 领取当前任务。"""
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once()

    def token(name, scopes, project_id="project-1"):
        """创建权限边界精确的单项目用户。"""
        return build_bearer_headers(
            issue_test_user_token(
                factory, username=name, scopes=scopes, project_ids=(project_id,)
            )
        )

    with client, ExitStack() as resources:
        runner = token(
            "run-annotation", ("annotations:read", "annotations:run", "models:read")
        )
        writer = token("write-annotation", ("annotations:read", "annotations:write"))
        outsider = token(
            "outside-annotation",
            ("annotations:read", "annotations:run", "models:read"),
            "project-2",
        )
        worker = DatasetWorkspaceQueueWorker(
            session_factory=factory,
            dataset_storage=storage,
            queue_backend=queue,
            worker_id="annotation-auto-test",
        )
        content = BytesIO()
        with ZipFile(content, "w") as archive:
            for name in ("one", "two", "three", "four"):
                archive.writestr(f"{name}.png", build_valid_test_png_bytes())
        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=writer,
            files={"file": ("images.zip", content.getvalue())},
        )
        assert batch.status_code == 201, batch.text
        job = client.post(
            "/api/v1/annotations/jobs",
            headers=writer,
            json={
                "request_id": "create-auto-job",
                "project_id": "project-1",
                "name": "训练部署试跑",
                "source_kind": "image_batch",
                "image_batch_id": batch.json()["image_batch_id"],
                "task_type": "detection",
                "rules": {"categories": [{"id": 0, "name": "bolt"}]},
            },
        )
        assert job.status_code == 202, job.text
        work()
        job_path = "/api/v1/annotations/jobs/" + job.json()["job_id"]
        samples = client.get(job_path + "/samples", headers=writer).json()["items"]
        version_id = seed_yolox_model_version(
            session_factory=factory,
            dataset_storage=storage,
            source_prefix="annotation-training",
            training_task_id="annotation-training",
            model_name="annotation-training",
            dataset_version_id="dataset-training",
            checkpoint_file_id="annotation-checkpoint",
            labels_file_id="annotation-labels",
        )
        deployment = SqlAlchemyDeploymentInstanceService(
            session_factory=factory,
            dataset_storage=storage,
        ).create_deployment_instance(
            DeploymentInstanceCreateRequest(
                project_id="project-1",
                model_version_id=version_id,
                display_name="Annotation CPU",
            ),
            created_by="test",
        )
        with factory.create_session() as session:
            state = session.get(
                DeploymentRuntimeStateRecord,
                (deployment.deployment_instance_id, "async"),
            )
            state.desired_state = state.observed_state = "running"
            session.commit()
        gateway = AsyncInferenceGatewayDispatcher(
            queue_backend=queue,
            execution_handler=execute,
            service_id="auto-annotations-test",
            deployment_instance_id=deployment.deployment_instance_id,
        )
        gateway.dataset_storage = storage
        gateway.start()
        resources.callback(gateway.stop)
        assert (
            client.get(job_path + "/auto-label-sources", headers=outsider).status_code
            == 404
        )
        assert (
            client.get(job_path + "/auto-label-sources", headers=writer).status_code
            == 403
        )
        sources = client.get(job_path + "/auto-label-sources", headers=runner)
        assert sources.status_code == 200, sources.text
        (source,) = sources.json()["items"]
        assert source["ready"] and source["labels"] == ["bolt"]
        runs = job_path + "/auto-label-runs"
        config = {
            "request_id": "trial-1",
            "deployment_instance_id": source["deployment_instance_id"],
            "source_revision": source["revision"],
            "mode": "trial",
            "category_mapping": {"0": 0},
            "sample_ids": [samples[0]["id"]],
            "expected_rules_revision": 1,
        }
        assert client.post(runs, headers=writer, json=config).status_code == 403
        assert client.post(runs, headers=outsider, json=config).status_code == 404
        trial = client.post(runs, headers=runner, json=config)
        assert trial.status_code == 202, trial.text
        assert client.post(runs, headers=runner, json=config).json() == trial.json()
        trial_path = runs + "/" + trial.json()["id"]
        work()
        trial = client.get(trial_path, headers=runner).json()
        assert trial["state"] == "succeeded", trial
        (trial_row,) = client.get(trial_path + "/samples", headers=writer).json()[
            "items"
        ]
        assert trial_row["draft"]["objects"] == []
        assert trial_row["candidates"][0]["state"] == "pending"

        batch = client.post(
            runs,
            headers=runner,
            json={
                **config,
                "mode": "batch",
                "sample_ids": [],
                "request_id": "batch-1",
                "trial_run_id": trial["id"],
            },
        )
        assert batch.status_code == 202, batch.text
        batch_path = runs + "/" + batch.json()["id"]
        with annotation_transaction(factory) as repo:
            invalid.add(
                repo.sample(job.json()["job_id"], samples[1]["id"])["image_key"]
            )
        work()
        assert len(calls) == 4
        result = client.get(batch_path, headers=runner).json()
        assert result["state"] == "partial", result
        assert result["counts"] == {
            "total": 4,
            "failed": 1,
            "succeeded": 3,
            "cancelled": 0,
            "unfinished": 0,
        }
        batch_rows = client.get(batch_path + "/samples", headers=writer).json()["items"]
        assert batch_rows[0]["candidates"] == trial_row["candidates"]
        decision_path = (
            batch_path + "/samples/" + batch_rows[0]["sample_id"] + "/decision"
        )
        body = {
            "request_id": "accept-1",
            "expected_revision": 0,
            "action": "accept",
            "candidate_ids": [batch_rows[0]["candidates"][0]["id"]],
        }
        assert client.post(decision_path, headers=runner, json=body).status_code == 403
        accepted = client.post(decision_path, headers=writer, json=body)
        assert accepted.status_code == 200, accepted.text
        assert (
            accepted.json()
            == client.post(decision_path, headers=writer, json=body).json()
        )
        sample_path = job_path + "/samples/" + batch_rows[0]["sample_id"]
        draft = client.get(sample_path, headers=writer).json()
        assert draft["status"] == "draft" and len(draft["draft"]["objects"]) == 1
        (updated,) = client.get(trial_path + "/samples", headers=writer).json()["items"]
        assert updated["candidates"][0]["state"] == "accepted"

        invalid.clear()
        retry = client.post(
            batch_path + "/retry",
            headers=runner,
            json={"request_id": "retry-1", "scope": "failed"},
        )
        assert retry.status_code == 202, retry.text
        work()
        final = client.get(runs + "/" + retry.json()["id"], headers=runner).json()
        assert final["state"] == "succeeded", final
        assert len(calls) == 5 and final["counts"]["total"] == 1

        last_config = {**config, "sample_ids": [samples[2]["id"]]}
        late = client.post(
            runs, headers=runner, json={**last_config, "request_id": "cancel-late"}
        )
        assert late.status_code == 202, late.text
        late_path = runs + "/" + late.json()["id"]
        cancel_on.append(late_path)
        work()
        cancelled = client.get(late_path, headers=writer).json()
        assert (
            cancelled["state"] == "cancelled" and cancelled["counts"]["cancelled"] == 1
        )
        (late_sample,) = client.get(late_path + "/samples", headers=writer).json()[
            "items"
        ]
        assert late_sample["candidates"] == []
        assert len(calls) == 6

        revoked = client.post(
            runs, headers=runner, json={**last_config, "request_id": "revoke-run"}
        )
        assert revoked.status_code == 202, revoked.text
        with factory.create_session() as session:
            credentials = session.scalars(
                select(LocalAuthUserTokenRecord).where(
                    LocalAuthUserTokenRecord.user_id == revoked.json()["created_by"]
                )
            ).all()
            assert credentials
            for credential in credentials:
                credential.revoked_at = now()
            session.commit()
        work()
        refused = client.get(runs + "/" + revoked.json()["id"], headers=writer).json()
        assert refused["state"] == "failed" and len(calls) == 6


def test_run_summary_sample_filters_and_bulk_decision_isolation(tmp_path):
    """验证零候选/候选统计、样本筛选以及批量接受时的单样本冲突隔离与幂等性。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="auto-bulk-tests.db"
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    app.state.detection_async_inference_service_id = "auto-annotations-bulk-test"
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )
    client = TestClient(app)
    empty_images = set()
    fail_images = set()

    def execute(*, process_config, request, request_id):
        _ = (process_config, request_id)
        if request.input_uri in fail_images:
            from backend.service.application.errors import InvalidRequestError

            raise InvalidRequestError("模拟单图失败")
        with Image.open(storage.resolve(request.input_uri)) as image:
            width, height = image.size
        detections = (
            []
            if request.input_uri in empty_images
            else [
                {
                    "bbox_xyxy": [1, 1, max(2, width - 1), max(2, height - 1)],
                    "class_id": 0,
                    "score": 0.92,
                },
                {
                    "bbox_xyxy": [0, 0, max(2, width // 2), max(2, height // 2)],
                    "class_id": 0,
                    "score": 0.45,
                },
            ]
        )
        return {
            "execution_result": {
                "image_width": width,
                "image_height": height,
                "detections": detections,
            }
        }

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once()

    writer = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="writer-user",
            scopes=("annotations:read", "annotations:write", "annotations:run", "models:read"),
            project_ids=("project-1",),
        )
    )
    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="annotation-auto-bulk-worker",
    )
    content = BytesIO()
    with ZipFile(content, "w") as archive:
        for name in ("s1", "s2", "s3", "s4"):
            archive.writestr(f"{name}.png", build_valid_test_png_bytes())

    with client, ExitStack() as resources:
        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=writer,
            files={"file": ("images.zip", content.getvalue())},
        )
        assert batch.status_code == 201
        job = client.post(
            "/api/v1/annotations/jobs",
            headers=writer,
            json={
                "request_id": "create-bulk-job",
                "project_id": "project-1",
                "name": "批量筛选与转草稿测试",
                "source_kind": "image_batch",
                "image_batch_id": batch.json()["image_batch_id"],
                "task_type": "detection",
                "rules": {"categories": [{"id": 0, "name": "bolt"}]},
            },
        )
        assert job.status_code == 202
        work()
        job_id = job.json()["job_id"]
        job_path = f"/api/v1/annotations/jobs/{job_id}"
        samples = client.get(job_path + "/samples", headers=writer).json()["items"]

        version_id = seed_yolox_model_version(
            session_factory=factory,
            dataset_storage=storage,
            source_prefix="annotation-bulk-training",
            training_task_id="annotation-bulk-training",
            model_name="annotation-bulk-training",
            dataset_version_id="dataset-bulk-training",
            checkpoint_file_id="annotation-bulk-checkpoint",
            labels_file_id="annotation-bulk-labels",
        )
        deployment = SqlAlchemyDeploymentInstanceService(
            session_factory=factory,
            dataset_storage=storage,
        ).create_deployment_instance(
            DeploymentInstanceCreateRequest(
                project_id="project-1",
                model_version_id=version_id,
                display_name="Bulk CPU",
            ),
            created_by="test",
        )
        with factory.create_session() as session:
            state = session.get(
                DeploymentRuntimeStateRecord,
                (deployment.deployment_instance_id, "async"),
            )
            state.desired_state = state.observed_state = "running"
            session.commit()
        gateway = AsyncInferenceGatewayDispatcher(
            queue_backend=queue,
            execution_handler=execute,
            service_id="auto-annotations-bulk-test",
            deployment_instance_id=deployment.deployment_instance_id,
        )
        gateway.dataset_storage = storage
        gateway.start()
        resources.callback(gateway.stop)

        (source,) = client.get(
            job_path + "/auto-label-sources", headers=writer
        ).json()["items"]
        trial_req = client.post(
            job_path + "/auto-label-runs",
            headers=writer,
            json={
                "request_id": "bulk-trial-1",
                "deployment_instance_id": source["deployment_instance_id"],
                "source_revision": source["revision"],
                "mode": "trial",
                "category_mapping": {"0": 0},
                "sample_ids": [samples[0]["id"]],
                "expected_rules_revision": 1,
                "score_threshold": 0.3,
            },
        )
        assert trial_req.status_code == 202
        work()
        trial_id = trial_req.json()["id"]

        with annotation_transaction(factory) as repo:
            empty_images.add(repo.sample(job_id, samples[2]["id"])["image_key"])
            fail_images.add(repo.sample(job_id, samples[3]["id"])["image_key"])

        batch_req = client.post(
            job_path + "/auto-label-runs",
            headers=writer,
            json={
                "request_id": "bulk-batch-1",
                "deployment_instance_id": source["deployment_instance_id"],
                "source_revision": source["revision"],
                "mode": "batch",
                "category_mapping": {"0": 0},
                "sample_ids": [],
                "expected_rules_revision": 1,
                "score_threshold": 0.3,
                "trial_run_id": trial_id,
            },
        )
        assert batch_req.status_code == 202
        work()
        run_id = batch_req.json()["id"]
        run_path = f"{job_path}/auto-label-runs/{run_id}"
        run_detail = client.get(run_path, headers=writer).json()
        assert run_detail["state"] == "partial"
        assert run_detail["zero_candidates"] == 1
        assert run_detail["percent"] == 100
        assert run_detail["candidate_counts"]["pending"] == 4
        assert run_detail["candidate_counts"]["total"] == 4

        zero_page = client.get(
            run_path + "/samples?filter=zero_candidates", headers=writer
        ).json()
        assert zero_page["total"] == 1
        assert zero_page["items"][0]["sample_id"] == samples[2]["id"]

        failed_page = client.get(
            run_path + "/samples?filter=failed", headers=writer
        ).json()
        assert failed_page["total"] == 1
        assert failed_page["items"][0]["sample_id"] == samples[3]["id"]

        pending_page = client.get(
            run_path + "/samples?filter=pending", headers=writer
        ).json()
        assert pending_page["total"] == 2

        # 人工先修改 samples[1]，使该样本在批量接受时发生修订冲突并被隔离跳过。
        manual_save = client.put(
            f"{job_path}/samples/{samples[1]['id']}/draft",
            headers=writer,
            json={
                "expected_revision": 0,
                "expected_rules_revision": 1,
                "draft": {"objects": [], "disposition": "negative", "reason": ""},
            },
        )
        assert manual_save.status_code == 200

        bulk_payload = {
            "request_id": "bulk-accept-high-score",
            "action": "accept",
            "category_id": 0,
            "min_score": 0.8,
        }
        bulk_res = client.post(
            run_path + "/bulk-decision", headers=writer, json=bulk_payload
        )
        assert bulk_res.status_code == 200, bulk_res.text
        summary = bulk_res.json()
        assert summary["succeeded_samples"] == 1
        assert summary["conflicted_samples"] == 1
        assert summary["skipped_samples"] == 2
        assert summary["applied_candidates"] == 1

        # 幂等重放应返回完全一致结果，不重复写入对象。
        replay = client.post(
            run_path + "/bulk-decision", headers=writer, json=bulk_payload
        )
        assert replay.status_code == 200
        assert replay.json() == summary

        # 确认只有 score >= 0.8 的 1 个候选被接受并写入 samples[0] 草稿，0.45 的候选仍保持 pending。
        s0_draft = client.get(
            f"{job_path}/samples/{samples[0]['id']}", headers=writer
        ).json()
        assert len(s0_draft["draft"]["objects"]) == 1
        after_detail = client.get(run_path, headers=writer).json()
        assert after_detail["candidate_counts"]["accepted"] == 1
        assert after_detail["candidate_counts"]["pending"] == 1
        assert after_detail["candidate_counts"]["stale"] == 2


def test_normalize_candidates_supports_segmentation_obb_and_pose():
    """验证训练部署候选归一化支持分割轮廓、旋转框弧度转角度及关键点可见性。"""
    import math
    from backend.service.application.auto_annotation_deployments import normalize_candidates
    from backend.service.application.errors import InvalidRequestError

    sample = {"id": "s1", "width": 100, "height": 100}
    base_cfg = {"mapping": {"0": 2}, "score_threshold": 0.4, "source": {"labels": ["part"]}}

    # segmentation
    seg_candidates = normalize_candidates(
        {
            "image_width": 100,
            "image_height": 100,
            "instances": [
                {
                    "class_id": 0,
                    "score": 0.85,
                    "bbox_xyxy": [10, 10, 60, 60],
                    "segments": [[[10, 10], [60, 10], [60, 60], [10, 60]]],
                }
            ],
        },
        run_id="r-seg",
        sample=sample,
        config=base_cfg,
        job={"task_type": "segmentation", "rules": {"categories": [{"id": 2, "name": "part"}]}},
    )
    assert len(seg_candidates) == 1
    assert seg_candidates[0]["object"]["polygons"] == [[10.0, 10.0, 60.0, 10.0, 60.0, 60.0, 10.0, 60.0]]
    assert seg_candidates[0]["object"]["bbox"] == [10.0, 10.0, 50.0, 50.0]

    # obb (弧度 -> 角度)
    obb_candidates = normalize_candidates(
        {
            "image_width": 100,
            "image_height": 100,
            "instances": [
                {
                    "class_id": 0,
                    "score": 0.9,
                    "bbox_xywhr": [50.0, 50.0, 20.0, 10.0, math.pi / 6],
                }
            ],
        },
        run_id="r-obb",
        sample=sample,
        config=base_cfg,
        job={"task_type": "obb", "rules": {"categories": [{"id": 2, "name": "part"}]}},
    )
    assert len(obb_candidates) == 1
    assert abs(obb_candidates[0]["object"]["rotation"] - 30.0) < 1e-6
    assert obb_candidates[0]["object"]["bbox"] == [40.0, 45.0, 20.0, 10.0]

    # pose (visible=2, occluded=1, unlabeled=0)
    pose_job = {
        "task_type": "pose",
        "rules": {
            "categories": [{"id": 2, "name": "part"}],
            "keypoint_names": ["head", "mid", "tail"],
            "skeleton": [[0, 1], [1, 2]],
        },
    }
    pose_candidates = normalize_candidates(
        {
            "image_width": 100,
            "image_height": 100,
            "instances": [
                {
                    "class_id": 0,
                    "score": 0.92,
                    "bbox_xyxy": [10, 10, 80, 80],
                    "keypoints": [
                        {"x": 20, "y": 20, "confidence": 0.9},
                        {"x": 40, "y": 40, "confidence": 0.3},
                        {"x": 0, "y": 0, "confidence": 0.0},
                    ],
                }
            ],
        },
        run_id="r-pose",
        sample=sample,
        config=base_cfg,
        job=pose_job,
    )
    assert len(pose_candidates) == 1
    assert pose_candidates[0]["object"]["keypoints"] == [[20.0, 20.0, 2], [40.0, 40.0, 1], [0.0, 0.0, 0]]

    # 关键点数量与骨架不一致时显式报错。
    try:
        normalize_candidates(
            {
                "image_width": 100,
                "image_height": 100,
                "instances": [{"class_id": 0, "score": 0.9, "bbox_xyxy": [10, 10, 80, 80], "keypoints": [{"x": 10, "y": 10, "confidence": 0.9}]}],
            },
            run_id="r-pose-bad",
            sample=sample,
            config=base_cfg,
            job=pose_job,
        )
        raise AssertionError("Expected InvalidRequestError")
    except InvalidRequestError:
        pass
