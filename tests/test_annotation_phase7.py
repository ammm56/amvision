"""Phase 7 测试：外部 COCO 交接接口、资源生命周期加固、候选规则失效、CLI 清理与项目摘要。"""

from contextlib import ExitStack
from io import BytesIO
import json
import os
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.maintenance.annotation_storage_cleanup import cleanup_annotation_storage
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
)
from backend.service.api.rest.v1.routes.projects.router import (
    projects_router,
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
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationImageBatchRecord,
    AutoAnnotationApplicationRecord,
    AutoAnnotationSampleRecord,
)
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentRuntimeStateRecord,
)
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)
from tests.yolox_test_support import seed_yolox_model_version


def _zip_single_image(name: str = "img1.png") -> bytes:
    img = Image.new("RGB", (16, 16), (80, 100, 120))
    img_buf = BytesIO()
    img.save(img_buf, format="PNG")
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr(name, img_buf.getvalue())
    return buf.getvalue()


def test_phase7_coco_handoff_roundtrip_and_delete_guard(tmp_path):
    """验证 COCO 交接导出/下载/预览/CAS 应用及进行中交接任务删除拦截。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="phase7-handoff.db"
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

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="p7-handoff-worker",
    )

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once()

    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="p7-writer",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:manage",
                "annotations:review",
            ),
            project_ids=("project-1",),
        )
    )

    with TestClient(app) as client:
        caps = client.get("/api/v1/annotations/capabilities", headers=headers)
        assert caps.status_code == 200
        assert set(caps.json()["handoff_types"]) == {
            "detection",
            "segmentation",
            "pose",
            "obb",
            "semantic-segmentation",
        }

        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=headers,
            files={"file": ("imgs.zip", _zip_single_image())},
        ).json()
        job_id = client.post(
            "/api/v1/annotations/jobs",
            headers=headers,
            json={
                "request_id": "p7-job-1",
                "project_id": "project-1",
                "name": "Phase7 Handoff",
                "task_type": "detection",
                "source_kind": "image_batch",
                "image_batch_id": batch["image_batch_id"],
                "rules": {
                    "categories": [
                        {"id": 0, "name": "bolt"},
                        {"id": 1, "name": "nut"},
                    ]
                },
            },
        ).json()["job_id"]
        work()

        sample = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers
        ).json()["items"][0]
        save_res = client.put(
            f"/api/v1/annotations/jobs/{job_id}/samples/{sample['id']}/draft",
            headers=headers,
            json={
                "expected_revision": sample["revision"],
                "expected_rules_revision": 1,
                "draft": {
                    "disposition": "normal",
                    "reason": "",
                    "objects": [
                        {
                            "id": "orig-box-1",
                            "category_id": 0,
                            "bbox": [1, 1, 2, 2],
                            "polygons": [],
                            "rle": None,
                            "keypoints": [],
                            "rotation": 0,
                        }
                    ],
                },
            },
        )
        assert save_res.status_code == 200
        job_detail = client.get(
            f"/api/v1/annotations/jobs/{job_id}", headers=headers
        ).json()

        ver_task = client.post(
            f"/api/v1/annotations/jobs/{job_id}/versions",
            headers=headers,
            json={
                "request_id": "p7-ver-1",
                "expected_revision": job_detail["revision"],
                "description": "freeze before handoff",
            },
        ).json()
        assert ver_task["task_id"]
        work()

        version_id = client.get(
            f"/api/v1/annotations/jobs/{job_id}/versions", headers=headers
        ).json()["items"][0]["id"]
        job_detail = client.get(
            f"/api/v1/annotations/jobs/{job_id}", headers=headers
        ).json()

        # 提交交接导出，在任务尚未执行前删除作业应返回 409 阻止孤立任务
        export_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/handoffs",
            headers=headers,
            json={
                "request_id": "p7-hoff-1",
                "expected_revision": job_detail["revision"],
                "version_id": version_id,
                "sample_ids": [sample["id"]],
            },
        )
        assert export_res.status_code == 202
        handoff_id = export_res.json()["task_id"]

        blocked_del = client.delete(
            f"/api/v1/annotations/jobs/{job_id}", headers=headers
        )
        assert blocked_del.status_code == 409

        work()

        listed = client.get(
            f"/api/v1/annotations/jobs/{job_id}/handoffs", headers=headers
        )
        assert listed.status_code == 200
        assert listed.json()["total"] == 1
        assert listed.json()["items"][0]["handoff_id"] == handoff_id

        zip_res = client.get(
            f"/api/v1/annotations/jobs/{job_id}/handoffs/{handoff_id}/download",
            headers=headers,
        )
        assert zip_res.status_code == 200
        with ZipFile(BytesIO(zip_res.content), "r") as zf:
            coco = json.loads(zf.read("annotations.json").decode("utf-8"))
        # 修改原框并新增 1 个外部标注对象
        coco["annotations"][0]["bbox"] = [0, 0, 2, 2]
        coco["annotations"].append(
            {
                "id": 999,
                "image_id": coco["images"][0]["id"],
                "category_id": coco["categories"][1]["id"],
                "bbox": [1, 1, 1, 1],
                "segmentation": [],
                "area": 1,
                "iscrowd": 0,
            }
        )

        prev_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/handoffs/{handoff_id}/return-preview",
            headers=headers,
            files={
                "file": (
                    "return.json",
                    json.dumps(coco, ensure_ascii=False).encode("utf-8"),
                )
            },
        )
        assert prev_res.status_code == 200
        preview = prev_res.json()
        assert preview["rows"][0]["state"] == "ready"
        assert preview["rows"][0]["added"] == 1
        assert preview["rows"][0]["modified"] == 1

        apply_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/handoffs/{handoff_id}/returns/{preview['preview_id']}/apply",
            headers=headers,
            json={
                "request_id": "p7-apply-1",
                "expected_revision": preview["expected_revision"],
                "sample_ids": [sample["id"]],
            },
        )
        assert apply_res.status_code == 200
        assert apply_res.json()["applied"] == 1

        updated_sample = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{sample['id']}",
            headers=headers,
        ).json()
        assert len(updated_sample["draft"]["objects"]) == 2
        assert updated_sample["draft"]["objects"][0]["bbox"] == [0.0, 0.0, 2.0, 2.0]


def test_phase7_rule_stale_candidates_cleanup_and_project_count(tmp_path):
    """验证规则语义变更使待审候选持久化失效、maintenance 清理 CLI 与项目摘要标注计数。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="phase7-life.db"
    )
    settings = BackendServiceSettings()
    settings.database.url = f"sqlite:///{(tmp_path / 'phase7-life.db').as_posix()}"
    settings.dataset_storage.root_dir = storage.root_dir

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.include_router(projects_router, prefix="/api/v1")
    app.state.backend_service_settings = settings
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    app.state.node_catalog_registry = NodeCatalogRegistry()
    app.state.async_inference_service_id = "async-p7"
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )

    model_version_id = seed_yolox_model_version(
        session_factory=factory,
        dataset_storage=storage,
        source_prefix="p7-train",
        training_task_id="p7-train",
        model_name="p7-train",
        dataset_version_id="dataset-p7",
        checkpoint_file_id="p7-ckpt",
        labels_file_id="p7-labels",
    )
    dep = SqlAlchemyDeploymentInstanceService(
        session_factory=factory, dataset_storage=storage
    ).create_deployment_instance(
        DeploymentInstanceCreateRequest(
            project_id="project-1",
            model_version_id=model_version_id,
            display_name="P7 Detect",
        ),
        created_by="test",
    )
    with factory.create_session() as session:
        state = session.get(
            DeploymentRuntimeStateRecord, (dep.deployment_instance_id, "async")
        )
        state.desired_state = state.observed_state = "running"
        session.commit()

    def execute_inference(*, process_config, request, request_id):
        _ = (process_config, request_id)
        return {
            "execution_result": {
                "image_width": 16,
                "image_height": 16,
                "detections": [
                    {"bbox_xyxy": [1, 1, 12, 12], "class_id": 0, "score": 0.9}
                ],
            }
        }

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="p7-life-worker",
    )

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once()

    full_headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="p7-manager",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:manage",
                "annotations:run",
                "models:read",
                "datasets:read",
                "workflows:read",
                "tasks:read",
            ),
            project_ids=("project-1",),
        )
    )
    no_ann_headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="p7-dataset-only",
            scopes=(
                "datasets:read",
                "models:read",
                "workflows:read",
                "tasks:read",
            ),
            project_ids=("project-1",),
        )
    )

    with TestClient(app) as client, ExitStack() as resources:
        gw = AsyncInferenceGatewayDispatcher(
            queue_backend=queue,
            execution_handler=execute_inference,
            service_id="async-p7",
            deployment_instance_id=dep.deployment_instance_id,
        )
        gw.dataset_storage = storage
        gw.start()
        resources.callback(gw.stop)

        used_batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=full_headers,
            files={"file": ("used.zip", _zip_single_image())},
        ).json()
        unused_batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=full_headers,
            files={"file": ("unused.zip", _zip_single_image())},
        ).json()

        job_id = client.post(
            "/api/v1/annotations/jobs",
            headers=full_headers,
            json={
                "request_id": "p7-job-life",
                "project_id": "project-1",
                "name": "Phase7 Life",
                "task_type": "detection",
                "source_kind": "image_batch",
                "image_batch_id": used_batch["image_batch_id"],
                "rules": {"categories": [{"id": 0, "name": "bolt"}]},
            },
        ).json()["job_id"]
        work()

        # 项目资源计数包含 annotations=1，无 annotations:read 的账号不返回该字段且保留 summary
        proj_http = client.get(
            "/api/v1/projects/project-1?include_summary=true", headers=full_headers
        )
        assert proj_http.status_code == 200
        proj_res = proj_http.json()
        assert proj_res["resource_counts"]["annotations"] == 1
        no_ann_http = client.get(
            "/api/v1/projects/project-1?include_summary=true", headers=no_ann_headers
        )
        assert no_ann_http.status_code == 200
        no_ann_proj = no_ann_http.json()
        assert "annotations" not in no_ann_proj["resource_counts"]
        assert no_ann_proj["summary"] is not None

        # 运行一次试跑生成 pending 候选后，再语义修改规则 -> DB 中候选应直接标记 stale
        src = client.get(
            f"/api/v1/annotations/jobs/{job_id}/auto-label-sources",
            headers=full_headers,
        ).json()["items"][0]
        run_id = client.post(
            f"/api/v1/annotations/jobs/{job_id}/auto-label-runs",
            headers=full_headers,
            json={
                "request_id": "p7-trial-1",
                "source_kind": "deployment",
                "deployment_instance_id": dep.deployment_instance_id,
                "source_revision": src["revision"],
                "mode": "trial",
                "sample_ids": [],
                "unannotated_only": True,
                "expected_rules_revision": 1,
                "category_mapping": {0: 0},
                "score_threshold": 0.3,
                "trial_run_id": None,
            },
        ).json()["id"]
        work()

        job_cur = client.get(
            f"/api/v1/annotations/jobs/{job_id}", headers=full_headers
        ).json()
        rule_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/rules",
            headers=full_headers,
            json={
                "request_id": "p7-rule-change",
                "expected_revision": job_cur["revision"],
                "confirm_invalidation": True,
                "rules": {
                    "categories": [{"id": 0, "name": "hex-bolt", "enabled": True}]
                },
            },
        )
        assert rule_res.status_code == 200
        with factory.create_session() as session:
            auto_rows = list(
                session.query(AutoAnnotationSampleRecord).filter_by(run_id=run_id)
            )
            assert auto_rows[0].candidates[0]["state"] == "stale"

        # 伪造一个孤立作业目录与过期时间戳，验证 cleanup-annotation-storage 预览与确认删除
        orphan_dir = storage.resolve("projects/project-1/annotations/ann-orphan-1")
        orphan_dir.mkdir(parents=True, exist_ok=True)
        (orphan_dir / "junk.txt").write_text("stale", encoding="utf-8")
        old_ts = 1_700_000_000.0
        os.utime(orphan_dir, (old_ts, old_ts))
        with factory.create_session() as session:
            unused_row = session.get(
                AnnotationImageBatchRecord, unused_batch["image_batch_id"]
            )
            unused_row.created_at = "2020-01-01T00:00:00+00:00"
            used_row = session.get(
                AnnotationImageBatchRecord, used_batch["image_batch_id"]
            )
            used_row.created_at = "2020-01-01T00:00:00+00:00"
            session.commit()

        dry = cleanup_annotation_storage(
            backend_service_settings=settings, retention_hours=24, confirm=False
        )
        assert len(dry["expired_image_batches"]) == 1
        assert dry["expired_image_batches"][0]["id"] == unused_batch["image_batch_id"]
        assert dry["deleted_count"] == 0
        assert orphan_dir.exists()

        cleaned = cleanup_annotation_storage(
            backend_service_settings=settings, retention_hours=24, confirm=True
        )
        assert cleaned["deleted_count"] == 2
        assert not orphan_dir.exists()
        with factory.create_session() as session:
            assert (
                session.get(
                    AnnotationImageBatchRecord, unused_batch["image_batch_id"]
                )
                is None
            )
            assert (
                session.get(AnnotationImageBatchRecord, used_batch["image_batch_id"])
                is not None
            )

        # 验证 delete_job 可连带清除 AutoAnnotationApplicationRecord（无外键残余报错）
        with factory.create_session() as session:
            session.add(
                AutoAnnotationApplicationRecord(
                    id="app-del-test",
                    job_id=job_id,
                    run_id=run_id,
                    sample_id="sample-0",
                    mode="manual_accept",
                    candidate_ids=["c1"],
                    object_ids=["o1"],
                    before_revision=0,
                    after_revision=1,
                    reverted_by_application_id=None,
                    actor="p7-manager",
                    created_at="2026-12-04T00:00:00+00:00",
                )
            )
            session.commit()
        del_res = client.delete(
            f"/api/v1/annotations/jobs/{job_id}", headers=full_headers
        )
        assert del_res.status_code == 200
        with factory.create_session() as session:
            assert session.get(AutoAnnotationApplicationRecord, "app-del-test") is None
