"""Phase 5 自动标注闭环集成测试：能力接口、自动写草稿与撤销、模板及试跑对比。"""

from contextlib import ExitStack
from io import BytesIO
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
)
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
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentRuntimeStateRecord,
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


def _setup_app(tmp_path):
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="auto-phase5.db"
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-2"), initialized_by="test"
    )
    return app, factory, storage, queue


def test_phase5_capabilities_auto_write_undo_compare_and_templates(tmp_path):
    """覆盖能力开关、批量自动写草稿+冲突隔离+撤销、A/B 对比与模板 CRUD。"""
    app, factory, storage, queue = _setup_app(tmp_path)
    app.state.async_inference_service_id = "async-phase5"
    client = TestClient(app)
    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="annotation-phase5-worker",
    )

    def execute_inference(*, process_config, request, request_id):
        _ = (process_config, request_id)
        with Image.open(storage.resolve(request.input_uri)) as image:
            width, height = image.size
        return {
            "execution_result": {
                "image_width": width,
                "image_height": height,
                "detections": [
                    {
                        "bbox_xyxy": [0, 0, width, height],
                        "class_id": 0,
                        "score": 0.92,
                    }
                ],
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
            username="p5-writer",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:run",
                "models:read",
            ),
            project_ids=("project-1",),
        )
    )
    outsider = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="p5-outsider",
            scopes=("annotations:read", "annotations:run"),
            project_ids=("project-2",),
        )
    )

    content = BytesIO()
    with ZipFile(content, "w") as archive:
        for name in ("s1", "s2"):
            archive.writestr(f"{name}.png", build_valid_test_png_bytes())

    with client, ExitStack() as resources:
        # 1. 能力接口应反映 Phase 4/5 完整支持范围。
        caps = client.get("/api/v1/annotations/capabilities", headers=writer)
        assert caps.status_code == 200
        assert caps.json()["workflow_annotation"] is True
        assert set(caps.json()["deployment_auto_annotation_types"]) == {
            "classification",
            "detection",
            "segmentation",
            "obb",
            "pose",
        }
        assert set(caps.json()["workflow_auto_annotation_types"]) == {
            "classification",
            "detection",
            "segmentation",
        }

        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=writer,
            files={"file": ("images.zip", content.getvalue())},
        )
        assert batch.status_code == 201
        job_res = client.post(
            "/api/v1/annotations/jobs",
            headers=writer,
            json={
                "request_id": "create-p5-job",
                "project_id": "project-1",
                "name": "Phase5 闭环测试",
                "source_kind": "image_batch",
                "image_batch_id": batch.json()["image_batch_id"],
                "task_type": "detection",
                "rules": {"categories": [{"id": 0, "name": "bolt"}]},
            },
        )
        assert job_res.status_code == 202
        work()
        job_id = job_res.json()["job_id"]
        job_path = f"/api/v1/annotations/jobs/{job_id}"
        samples = client.get(job_path + "/samples", headers=writer).json()["items"]
        s1_id, s2_id = samples[0]["id"], samples[1]["id"]

        version_id = seed_yolox_model_version(
            session_factory=factory,
            dataset_storage=storage,
            source_prefix="p5-training",
            training_task_id="p5-training",
            model_name="p5-training",
            dataset_version_id="dataset-p5",
            checkpoint_file_id="p5-ckpt",
            labels_file_id="p5-labels",
        )
        deployment = SqlAlchemyDeploymentInstanceService(
            session_factory=factory,
            dataset_storage=storage,
        ).create_deployment_instance(
            DeploymentInstanceCreateRequest(
                project_id="project-1",
                model_version_id=version_id,
                display_name="P5 CPU",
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
            execution_handler=execute_inference,
            service_id="async-phase5",
            deployment_instance_id=deployment.deployment_instance_id,
        )
        gateway.dataset_storage = storage
        gateway.start()
        resources.callback(gateway.stop)

        source = client.get(
            job_path + "/auto-label-sources", headers=writer
        ).json()["items"][0]

        # 2. 模板 CRUD、重复冲突与项目隔离校验。
        tpl_body = {
            "project_id": "project-1",
            "task_type": "detection",
            "name": "螺栓标准模板",
            "source_kind": "deployment",
            "config": {
                "deployment_instance_id": source["deployment_instance_id"],
                "category_mapping": {"0": 0},
                "score_threshold": 0.4,
                "apply_mode": "auto_write_draft",
            },
        }
        tpl = client.post(
            "/api/v1/annotations/templates", headers=writer, json=tpl_body
        )
        assert tpl.status_code == 201, tpl.text
        tpl_id = tpl.json()["id"]
        assert (
            client.post(
                "/api/v1/annotations/templates", headers=writer, json=tpl_body
            ).status_code
            == 409
        )
        assert (
            client.get(
                "/api/v1/annotations/templates?project_id=project-1", headers=writer
            ).json()["total"]
            == 1
        )
        assert (
            client.delete(
                f"/api/v1/annotations/templates/{tpl_id}", headers=outsider
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/v1/annotations/templates/{tpl_id}", headers=writer
            ).status_code
            == 200
        )

        # 3. 试跑拒绝 auto_write_draft，且试跑(review_candidates)可解锁 auto_write_draft 批量运行。
        base_cfg = {
            "source_kind": "deployment",
            "deployment_instance_id": source["deployment_instance_id"],
            "source_revision": source["revision"],
            "sample_ids": [s1_id, s2_id],
            "unannotated_only": True,
            "category_mapping": {"0": 0},
            "score_threshold": 0.4,
            "expected_rules_revision": 1,
        }
        bad_trial = client.post(
            job_path + "/auto-label-runs",
            headers=writer,
            json={
                **base_cfg,
                "request_id": "p5-bad-trial",
                "mode": "trial",
                "apply_mode": "auto_write_draft",
                "trial_run_id": None,
            },
        )
        assert bad_trial.status_code == 422

        trial_1 = client.post(
            job_path + "/auto-label-runs",
            headers=writer,
            json={
                **base_cfg,
                "request_id": "p5-trial-1",
                "mode": "trial",
                "sample_ids": [s1_id],
                "trial_run_id": None,
            },
        )
        assert trial_1.status_code == 202, trial_1.text
        work()
        trial_1_id = trial_1.json()["id"]

        # 运行第二次不同阈值的试跑用于 A/B 对比。
        trial_2 = client.post(
            job_path + "/auto-label-runs",
            headers=writer,
            json={
                **base_cfg,
                "request_id": "p5-trial-2",
                "mode": "trial",
                "sample_ids": [s1_id, s2_id],
                "score_threshold": 0.6,
                "trial_run_id": None,
            },
        )
        assert trial_2.status_code == 202, trial_2.text
        work()
        trial_2_id = trial_2.json()["id"]

        ab = client.get(
            f"{job_path}/auto-label-runs/{trial_1_id}/compare/{trial_2_id}",
            headers=writer,
        )
        assert ab.status_code == 200, ab.text
        assert ab.json()["total"] == 1
        assert len(ab.json()["items"][0]["left"]["candidates"]) == 1, ab.json()["items"][0]
        assert len(ab.json()["items"][0]["right"]["candidates"]) == 1, ab.json()["items"][0]

        # 启动批量运行（auto_write_draft，复用 s1 试跑结果并推理 s2），同时在 worker 执行前人工修改 s2。
        batch_run = client.post(
            job_path + "/auto-label-runs",
            headers=writer,
            json={
                **base_cfg,
                "request_id": "p5-batch-auto-write",
                "mode": "batch",
                "apply_mode": "auto_write_draft",
                "unannotated_only": False,
                "sample_ids": [s1_id, s2_id],
                "trial_run_id": trial_1_id,
            },
        )
        assert batch_run.status_code == 202, batch_run.text

        manual = client.put(
            f"{job_path}/samples/{s2_id}/draft",
            headers=writer,
            json={
                "expected_revision": 0,
                "expected_rules_revision": 1,
                "draft": {"objects": [], "disposition": "negative", "reason": ""},
            },
        )
        assert manual.status_code == 200
        work()
        batch_id = batch_run.json()["id"]

        # s1 应自动写入草稿（status="draft"，绝不是 "approved"），s2 保持人工 negative 结论！
        s1_after = client.get(f"{job_path}/samples/{s1_id}", headers=writer).json()
        s2_after = client.get(f"{job_path}/samples/{s2_id}", headers=writer).json()
        assert s1_after["status"] == "draft"
        assert len(s1_after["draft"]["objects"]) == 1
        assert s2_after["draft"]["disposition"] == "negative"

        apps = client.get(
            f"{job_path}/auto-label-runs/{batch_id}/applications", headers=writer
        )
        assert apps.status_code == 200
        assert apps.json()["total"] == 1
        app_id = apps.json()["items"][0]["id"]
        assert apps.json()["items"][0]["mode"] == "auto_write"

        # 4. 撤销未修改的草稿写入（幂等补偿修订）。
        undo_res = client.post(
            f"{job_path}/auto-label-runs/{batch_id}/applications/{app_id}/undo",
            headers=writer,
            json={"request_id": "undo-1"},
        )
        assert undo_res.status_code == 200, undo_res.text
        assert undo_res.json()["removed_objects"] == 1
        assert (
            client.post(
                f"{job_path}/auto-label-runs/{batch_id}/applications/{app_id}/undo",
                headers=writer,
                json={"request_id": "undo-1"},
            ).json()
            == undo_res.json()
        )
        s1_undone = client.get(f"{job_path}/samples/{s1_id}", headers=writer).json()
        assert s1_undone["status"] == "unannotated"
        assert s1_undone["draft"]["objects"] == []
