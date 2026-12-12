"""Stage A（精简三态标注后端重构）核心新接口与迁移回归测试。"""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import inspect, text

from backend.contracts.annotations import CreateJob, SaveDraft
from backend.maintenance.database_migrations import _build_alembic_config
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
)
from backend.service.application.annotations import AnnotationService
from backend.service.application.auto_annotations import (
    AutoAnnotationService,
    published_input_source,
)
from backend.service.application.deployments.deployment_instance_service import (
    DeploymentInstanceCreateRequest,
    SqlAlchemyDeploymentInstanceService,
)
from backend.service.application.project_bootstrap import (
    LocalProjectBootstrapService,
    ProjectBootstrapRequest,
)
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeSyncInvokeResult,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.domain.workflows.workflow_runtime_records import (
    WorkflowAppRuntime,
    WorkflowAppVersion,
    WorkflowRun,
    WorkflowRuntimeRevision,
)
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.annotation_orm import (
    AutoAnnotationRunRecord,
    AutoAnnotationSampleRecord,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
    now,
)
from backend.service.infrastructure.persistence.deployment_orm import (
    DeploymentRuntimeStateRecord,
)
from backend.service.infrastructure.persistence.task_orm import TaskRecordEntity
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)
from tests.yolox_test_support import seed_yolox_model_version


def _zip_images(names: list[str], *, width: int = 32, height: int = 32) -> bytes:
    """构建包含多张 RGB PNG 图片的内存压缩包。"""
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for index, name in enumerate(names):
            img = Image.new("RGB", (width, height), (40 + index * 20, 90, 140))
            img_buf = BytesIO()
            img.save(img_buf, format="PNG")
            archive.writestr(name, img_buf.getvalue())
    return buf.getvalue()


class _StubPublishedGateway:
    """同步推理网关桩，用于验证 5 张只读预览（deployment 分支）。"""

    def __init__(self):
        self.calls = []

    def infer(self, req):
        self.calls.append(req)
        return SimpleNamespace(
            image_width=32,
            image_height=32,
            top_category=None,
            instances=[],
            detections=[
                {
                    "bbox_xyxy": [2.0, 4.0, 20.0, 22.0],
                    "class_id": 0,
                    "score": 0.92,
                }
            ],
        )


class _StubWorkflowRuntimeService:
    """同步 Workflow 运行时桩，用于验证 5 张只读预览（workflow-app 分支）。"""

    def __init__(self):
        self.calls = []

    def invoke_workflow_app_runtime_with_response(
        self,
        workflow_runtime_id,
        request,
        *,
        created_by=None,
        execution_acquisition_mode="reject",
    ):
        self.calls.append((workflow_runtime_id, request, created_by))
        raw_outputs = {
            "regions": {
                "items": [
                    {
                        "bbox": [4.0, 4.0, 12.0, 12.0],
                        "class_name": "bolt",
                        "score": 0.88,
                        "polygon": [[4.0, 4.0], [16.0, 4.0], [16.0, 16.0], [4.0, 16.0]],
                    }
                ]
            }
        }
        return WorkflowRuntimeSyncInvokeResult(
            workflow_run=WorkflowRun(
                workflow_run_id="sync-preview-run",
                workflow_runtime_id=workflow_runtime_id,
                project_id="project-1",
                application_id="wf-app-preview",
                state="succeeded",
                outputs=raw_outputs,
            ),
            raw_outputs=raw_outputs,
        )


def test_workflow_presets_append_batch_action_publish_and_preview(tmp_path):
    """覆盖内置预设导入、追加样本、批量跳过/清空、一步发布以及 5 张无落库预览。"""
    factory, storage, queue = create_test_runtime(tmp_path, database_name="v2-api.db")
    settings = BackendServiceSettings()
    settings.database.url = f"sqlite:///{(tmp_path / 'v2-api.db').as_posix()}"
    settings.dataset_storage.root_dir = storage.root_dir

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = settings
    app.state.session_factory = factory
    app.state.dataset_storage = storage

    repo_packs = Path(__file__).resolve().parents[1] / "custom_nodes"
    pack_loader = LocalNodePackLoader(repo_packs)
    pack_loader.refresh()
    node_catalog = NodeCatalogRegistry(node_pack_loader=pack_loader)
    app.state.node_catalog_registry = node_catalog

    stub_gateway = _StubPublishedGateway()
    stub_wf_runtime = _StubWorkflowRuntimeService()
    app.state.published_inference_gateway = stub_gateway
    app.state.workflow_runtime_service = stub_wf_runtime

    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )

    model_version_id = seed_yolox_model_version(
        session_factory=factory,
        dataset_storage=storage,
        source_prefix="v2-train",
        training_task_id="v2-train",
        model_name="v2-train",
        dataset_version_id="dataset-v2",
        checkpoint_file_id="v2-ckpt",
        labels_file_id="v2-labels",
    )
    dep = SqlAlchemyDeploymentInstanceService(
        session_factory=factory, dataset_storage=storage
    ).create_deployment_instance(
        DeploymentInstanceCreateRequest(
            project_id="project-1",
            model_version_id=model_version_id,
            display_name="V2 Sync Detect",
        ),
        created_by="test",
    )
    with factory.create_session() as session:
        sync_state = session.get(
            DeploymentRuntimeStateRecord, (dep.deployment_instance_id, "sync")
        )
        sync_state.desired_state = sync_state.observed_state = "running"
        session.commit()

    contract_key = "workflows/apps/contracts/v2-preview-contract.json"
    storage.write_bytes(
        contract_key,
        json.dumps(
            {
                "format_id": "amvision.workflow-app-contract.v1",
                "application_id": "wf-app-preview",
                "inputs": [
                    {
                        "binding_id": "image",
                        "display_name": "输入图像",
                        "binding_kind": "image",
                        "payload_type_id": "image-ref.v1",
                        "required": True,
                    },
                    {
                        "binding_id": "prompts",
                        "display_name": "文本提示",
                        "binding_kind": "prompt",
                        "payload_type_id": "text-prompts.v1",
                        "required": True,
                    },
                ],
                "outputs": [
                    {
                        "binding_id": "regions",
                        "display_name": "输出区域",
                        "payload_type_id": "regions.v1",
                    }
                ],
            }
        ).encode("utf-8"),
    )

    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        unit.workflow_runtime.add_workflow_app_version(
            WorkflowAppVersion(
                workflow_app_version_id="wf-ver-preview",
                project_id="project-1",
                application_id="wf-app-preview",
                version_number=1,
                display_version="v1",
                release_notes="",
                application_snapshot_object_key="app-snap-wf-preview",
                template_snapshot_object_key="tpl-snap-wf-preview",
                contract_snapshot_object_key=contract_key,
                dependency_manifest_object_key="dep-snap-wf-preview",
                content_fingerprint="c" * 64,
                contract_fingerprint="d" * 64,
                state="published",
            )
        )
        unit.commit()
        unit.workflow_runtime.save_workflow_app_runtime(
            WorkflowAppRuntime(
                workflow_runtime_id="wf-rt-preview",
                project_id="project-1",
                application_id="wf-app-preview",
                display_name="V2 Preview SAM3",
                application_snapshot_object_key="app-snap-wf-preview",
                template_snapshot_object_key="tpl-snap-wf-preview",
                active_revision_id="rev-preview",
                desired_revision_id="rev-preview",
                revision_generation=1,
                desired_state="running",
                observed_state="running",
                worker_instance_id="worker-preview-1",
                health_summary={},
            )
        )
        unit.workflow_runtime.add_workflow_runtime_revision(
            WorkflowRuntimeRevision(
                workflow_runtime_revision_id="rev-preview",
                workflow_runtime_id="wf-rt-preview",
                generation=1,
                workflow_app_version_id="wf-ver-preview",
                execution_policy_snapshot_object_key=None,
                expected_snapshot_fingerprint="c" * 64,
                state="active",
            )
        )
        unit.commit()
    finally:
        unit.close()

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="v2-worker",
    )

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once()

    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="v2-owner",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:publish",
                "annotations:run",
                "annotations:manage",
                "datasets:read",
                "datasets:write",
                "models:read",
                "workflows:read",
                "workflows:write",
            ),
            project_ids=("project-1",),
        )
    )

    with TestClient(app) as client:
        # 查询当前提供的 SAM3 / LocateAnything 预设，并验证幂等导入。
        presets = client.get(
            "/api/v1/annotations/workflow-presets",
            params={"project_id": "project-1"},
            headers=headers,
        )
        assert presets.status_code == 200, presets.text
        preset_items = presets.json()["items"]
        assert len(preset_items) == 4
        assert all(p["preset_id"] != "sam3-video-propagate" for p in preset_items)
        assert any(p["preset_id"] == "sam3-text-segment" for p in preset_items)
        locate_preset = next(p for p in preset_items if p["preset_id"] == "locateanything-text-locate")
        assert locate_preset["task_types"] == ["detection"]

        first_import = client.post(
            "/api/v1/annotations/workflow-presets/locateanything-text-locate/import",
            params={"project_id": "project-1"},
            headers=headers,
        )
        assert first_import.status_code == 201, first_import.text
        first_body = first_import.json()
        assert first_body["imported"] is True
        assert first_body["already_existed"] is False
        assert first_body["published"] is True
        assert first_body["display_version"] == "v1"
        assert first_body["workflow_app_version_id"]

        replay_import = client.post(
            "/api/v1/annotations/workflow-presets/locateanything-text-locate/import",
            params={"project_id": "project-1"},
            headers=headers,
        )
        assert replay_import.status_code == 201, replay_import.text
        replay_body = replay_import.json()
        assert replay_body["already_existed"] is True
        assert replay_body["published"] is True
        assert replay_body["display_version"] == "v1"
        assert replay_body["workflow_app_version_id"] == first_body["workflow_app_version_id"]
        wf_apps = LocalWorkflowJsonService(
            dataset_storage=storage, node_catalog_registry=node_catalog
        ).list_applications(project_id="project-1")
        assert len([a for a in wf_apps if a.application_id == first_body["application_id"]]) == 1

        presets_after = client.get(
            "/api/v1/annotations/workflow-presets",
            params={"project_id": "project-1"},
            headers=headers,
        ).json()["items"]
        imported_preset = next(
            item for item in presets_after if item["preset_id"] == "locateanything-text-locate"
        )
        assert imported_preset["imported"] is True
        assert imported_preset["published"] is True

        # 2. 创建作业、保存 1 张标注后，追加第二批图片并验证顺序号与原有标注保留
        batch1 = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=headers,
            files={"file": ("b1.zip", _zip_images(["a.png", "b.png"]), "application/zip")},
        ).json()
        service = AnnotationService(factory, storage)
        created = service.create(
            CreateJob(
                request_id="v2-job-create",
                project_id="project-1",
                name="V2 作业",
                task_type="detection",
                source_kind="image_batch",
                image_batch_id=batch1["image_batch_id"],
                rules={"categories": [{"id": 0, "name": "bolt"}]},
            ),
            "v2-owner",
        )
        job_id = created["job_id"]
        work()

        samples_before = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers
        ).json()["items"]
        assert [s["ordinal"] for s in samples_before] == [0, 1]
        service.save(
            job_id,
            samples_before[0]["id"],
            SaveDraft(
                expected_revision=0,
                expected_rules_revision=1,
                draft={"objects": [{"id": "obj-keep", "category_id": 0, "bbox": [1, 1, 8, 8]}]},
            ),
            "v2-owner",
        )

        batch2 = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=headers,
            files={
                "file": (
                    "b2.zip",
                    _zip_images(["c.png", "d.png", "e.png", "f.png"]),
                    "application/zip",
                )
            },
        ).json()
        job_rev = client.get(
            f"/api/v1/annotations/jobs/{job_id}", headers=headers
        ).json()["revision"]
        appended = client.post(
            f"/api/v1/annotations/jobs/{job_id}/append-samples",
            headers=headers,
            json={
                "request_id": "v2-append-1",
                "expected_revision": job_rev,
                "image_batch_id": batch2["image_batch_id"],
            },
        )
        assert appended.status_code == 202, appended.text
        work()

        samples_after = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers
        ).json()["items"]
        assert len(samples_after) == 6
        assert [s["ordinal"] for s in samples_after] == [0, 1, 2, 3, 4, 5]
        assert samples_after[0]["status"] == "annotated"
        assert samples_after[0]["draft"]["objects"][0]["id"] == "obj-keep"
        samples_url = f"/api/v1/annotations/jobs/{job_id}/samples"
        filtered = client.get(samples_url, headers=headers, params={
            "status": "annotated", "annotation_source": "manual",
        }).json()
        assert filtered["total"] == 1
        assert filtered["items"][0]["id"] == samples_before[0]["id"]
        assert client.get(samples_url, headers=headers, params={
            "status": "unannotated", "annotation_source": "manual",
        }).json()["total"] == 0

        # 3. 批量跳过与批量清空（含幂等性校验）
        skip_body = {
            "request_id": "v2-batch-skip",
            "expected_rules_revision": 1,
            "action": "skip",
            "reason": "模糊图",
            "sample_ids": [samples_after[1]["id"], samples_after[2]["id"]],
        }
        skip_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/batch-action",
            headers=headers,
            json=skip_body,
        )
        assert skip_res.status_code == 200, skip_res.text
        assert skip_res.json()["updated_count"] == 2
        assert (
            client.post(
                f"/api/v1/annotations/jobs/{job_id}/samples/batch-action",
                headers=headers,
                json=skip_body,
            ).json()
            == skip_res.json()
        )
        assert (
            client.get(
                f"/api/v1/annotations/jobs/{job_id}/samples/{samples_after[1]['id']}",
                headers=headers,
            ).json()["status"]
            == "skipped"
        )

        # 恢复后再清空 samples_after[1]
        clear_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/batch-action",
            headers=headers,
            json={
                "request_id": "v2-batch-clear",
                "expected_rules_revision": 1,
                "action": "clear",
                "sample_ids": [samples_after[1]["id"]],
            },
        )
        assert clear_res.status_code == 200, clear_res.text
        assert (
            client.get(
                f"/api/v1/annotations/jobs/{job_id}/samples/{samples_after[1]['id']}",
                headers=headers,
            ).json()["status"]
            == "unannotated"
        )

        # 4. 5 张只读同步预览（deployment & workflow-app），绝不创建 Run 或修改 Sample
        dep_src = client.get(
            f"/api/v1/annotations/jobs/{job_id}/auto-label-sources", headers=headers
        ).json()["items"][0]
        dep_preview = client.post(
            f"/api/v1/annotations/jobs/{job_id}/auto-label/preview",
            headers=headers,
            json={
                "source_kind": "deployment",
                "deployment_instance_id": dep.deployment_instance_id,
                "source_revision": dep_src["revision"],
                "expected_rules_revision": 1,
                "category_mapping": {"0": 0},
                "score_threshold": 0.4,
            },
        )
        assert dep_preview.status_code == 200, dep_preview.text
        dep_prev_body = dep_preview.json()
        assert dep_prev_body["source_revision"] == dep_src["revision"]
        assert dep_prev_body["rules_revision"] == 1
        assert all("draft_revision" in item for item in dep_prev_body["items"])
        assert dep_prev_body["sample_count"] == 5
        assert len(dep_prev_body["items"]) == 5
        assert len(dep_prev_body["items"][0]["objects"]) == 1
        assert len(stub_gateway.calls) == 5

        wf_src = client.get(
            f"/api/v1/annotations/jobs/{job_id}/auto-label-workflow-sources",
            headers=headers,
        ).json()["items"][0]
        wf_preview = client.post(
            f"/api/v1/annotations/jobs/{job_id}/auto-label/preview",
            headers=headers,
            json={
                "source_kind": "workflow-app",
                "workflow_runtime_id": "wf-rt-preview",
                "source_revision": wf_src["revision"],
                "sample_ids": [samples_after[1]["id"], samples_after[3]["id"]],
                "image_input": "image",
                "text_inputs": {"prompts": "bolt"},
                "output_binding": "regions",
                "category_field": "class_name",
                "category_mapping": {"bolt": 0},
                "score_threshold": 0.5,
                "expected_rules_revision": 1,
            },
        )
        assert wf_preview.status_code == 200, wf_preview.text
        assert wf_preview.json()["sample_count"] == 2
        assert len(wf_preview.json()["items"][0]["objects"]) == 1

        # 确认预览零副作用：无 AutoAnnotationRunRecord 创建，Sample 修订未变
        with factory.create_session() as session:
            assert session.query(AutoAnnotationRunRecord).count() == 0
        s1_after_preview = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{samples_after[1]['id']}",
            headers=headers,
        ).json()
        assert s1_after_preview["status"] == "unannotated"
        assert s1_after_preview["draft"]["objects"] == []

        # 5. 一步直接发布（POST /publish）：无需先建版本也无需审核，直接固化并生成可读数据集版本
        cur_job = client.get(
            f"/api/v1/annotations/jobs/{job_id}", headers=headers
        ).json()
        pub_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/publish",
            headers=headers,
            json={
                "request_id": "v2-one-step-publish",
                "expected_revision": cur_job["revision"],
                "dataset_id": "v2-direct-ds",
                "mode": "annotated",
                "train_ratio": 1.0,
                "description": "一步发布",
            },
        )
        assert pub_res.status_code == 202, pub_res.text
        work()
        pub_op = client.get(
            f"/api/v1/annotations/jobs/{job_id}/operations/{pub_res.json()['task_id']}",
            headers=headers,
        ).json()
        assert pub_op["state"] == "succeeded", pub_op
        ds_version_id = pub_op["result"]["dataset_version_id"]
        assert pub_op["result"]["version_id"]
        with service.jobs.unit() as unit:
            ds_ver = unit.datasets.get_dataset_version(ds_version_id)
            assert len(ds_ver.samples) == 1

        # 6. 整批撤销自动标注：恢复交互式来源与草稿，跳过后续人工编辑的样本。
        initial = samples_after[3]
        s3 = service.save(
            job_id,
            initial["id"],
            SaveDraft(
                expected_revision=initial["revision"],
                expected_rules_revision=cur_job["rules_revision"],
                annotation_source="interactive",
                draft={"objects": [{"id": "interactive-before", "category_id": 0, "bbox": [1, 1, 6, 6]}]},
            ),
            "v2-owner",
        )
        s4 = samples_after[4]
        run_id = "auto-run-undo-test"
        task_id = "task-undo-test"
        ts = now()
        with annotation_transaction(factory) as repo:
            repo.session.add(
                TaskRecordEntity(
                    task_id=task_id,
                    task_kind="annotation-workspace",
                    display_name="V2 Undo Test",
                    project_id="project-1",
                    state="succeeded",
                    task_spec_json={"job_id": job_id, "operation": "auto_label"},
                    result_json={"applied_samples": 2, "applied_objects": 2},
                    progress_json={"current": 2, "total": 2},
                    error_message=None,
                    created_by="v2-owner",
                    created_at=ts,
                    started_at=ts,
                    finished_at=ts,
                )
            )
            repo.session.add(
                AutoAnnotationRunRecord(
                    id=run_id,
                    job_id=job_id,
                    task_id=task_id,
                    mode="batch",
                    parent_id=None,
                    request_digest="req-undo-digest",
                    config_digest="cfg-undo-digest",
                    config={
                        "rules_revision": cur_job["rules_revision"],
                        "write_strategy": "overwrite",
                        "input_source": published_input_source(cur_job),
                        "source": {"kind": "deployment"},
                    },
                    created_by="v2-owner",
                    created_at=ts,
                )
            )
            for idx, smp in enumerate((s3, s4)):
                cand_obj = {
                    "id": f"auto-obj-{idx}",
                    "category_id": 0,
                    "bbox": [2.0, 2.0, 8.0, 8.0],
                }
                repo.session.add(
                    AutoAnnotationSampleRecord(
                        run_id=run_id,
                        sample_id=smp["id"],
                        ordinal=smp["ordinal"],
                        image_digest=smp["image_digest"],
                        draft_revision=smp["revision"],
                        applied_revision=None,
                        state="succeeded",
                        attempts=1,
                        elapsed_ms=10,
                        error_code=None,
                        error=None,
                        result_run_id=None,
                        candidates=[
                            {
                                "id": f"cand-{idx}",
                                "object": cand_obj,
                                "score": 0.9,
                                "state": "pending",
                            }
                        ],
                    )
                )
        auto_svc = AutoAnnotationService(factory, storage)
        assert auto_svc.auto_apply_sample(job_id, run_id, s3["id"], "v2-owner")["status"] == "applied"
        assert auto_svc.auto_apply_sample(job_id, run_id, s4["id"], "v2-owner")["status"] == "applied"

        # 人工再次编辑 s4，使 s4 修订递增；s3 保持自动标注后状态
        s4_now = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{s4['id']}", headers=headers
        ).json()
        service.save(
            job_id,
            s4["id"],
            SaveDraft(
                expected_revision=s4_now["revision"],
                expected_rules_revision=1,
                draft={
                    "objects": [
                        {"id": "manual-override", "category_id": 0, "bbox": [1, 1, 5, 5]}
                    ]
                },
            ),
            "v2-owner",
        )

        undo_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/auto-label-runs/{run_id}/undo",
            headers=headers,
            json={"request_id": "v2-undo-partial"},
        )
        assert undo_res.status_code == 200, undo_res.text
        undo_body = undo_res.json()
        assert undo_body["reverted_samples"] == 1
        assert undo_body["skipped_modified_samples"] == 1

        s3_after = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{s3['id']}", headers=headers
        ).json()
        s4_after = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{s4['id']}", headers=headers
        ).json()
        assert s3_after["status"] == "annotated"
        assert s3_after["annotation_source"] == "interactive"
        assert s3_after["draft"] == s3["draft"]
        assert s4_after["status"] == "annotated"
        assert s4_after["annotation_source"] == "manual"
        assert s4_after["draft"]["objects"][0]["id"] == "manual-override"


def test_migration_e9b4d1c2a701_wipes_legacy_data_and_replaces_review(tmp_path):
    """验证 e9b4d1c2a701 迁移可彻底清空历史标注行并完成表结构切换。"""
    db_path = tmp_path / "e9-mig.db"
    settings = BackendServiceSettings(
        database={"url": f"sqlite:///{db_path.as_posix()}", "echo": False}
    )
    config = _build_alembic_config(settings)
    command.upgrade(config, "head")

    # 降级一次回到 d72f9a4b8103（带 review 列且无 before_draft/before_status），写入旧历史行再重新升级
    command.downgrade(config, "d72f9a4b8103")
    factory = SessionFactory(DatabaseSettings(url=settings.database.url))
    try:
        with factory.engine.begin() as conn:
            sample_cols_before = {
                c["name"] for c in inspect(conn).get_columns("annotation_samples")
            }
            assert "review" in sample_cols_before
            assert "annotation_source" not in sample_cols_before

            conn.execute(
                text(
                    "INSERT INTO annotation_jobs "
                    "(id, project_id, name, task_type, state, revision, rules_revision, rules, source, created_by, created_at, updated_at) "
                    "VALUES ('legacy-job', 'p1', 'old', 'detection', 'available', 1, 1, '{}', '{}', 'u', 't', 't')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO annotation_samples "
                    "(job_id, id, ordinal, file_name, width, height, image_key, image_digest, split, source, draft, revision, status, review) "
                    "VALUES ('legacy-job', 'legacy-sample', 0, 'a.png', 10, 10, 'k', 'd', 'train', '{}', '{}', 1, 'approved', '{}')"
                )
            )

        command.upgrade(config, "e9b4d1c2a701")
        with factory.engine.connect() as conn:
            sample_cols_after = {
                c["name"] for c in inspect(conn).get_columns("annotation_samples")
            }
            app_cols_after = {
                c["name"]
                for c in inspect(conn).get_columns("auto_annotation_applications")
            }
            assert "review" not in sample_cols_after
            assert "annotation_source" in sample_cols_after
            assert {"before_draft", "before_status"} <= app_cols_after
            assert conn.execute(text("SELECT COUNT(*) FROM annotation_jobs")).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM annotation_samples")).scalar() == 0
    finally:
        factory.engine.dispose()


def test_sync_async_imported_deployments_and_all_presets_publish_v1(tmp_path):
    """验证同步/异步/导入部署全量可见可用，且现用内置预设导入即发布 v1。"""
    from backend.service.application.auto_annotation_workflows import (
        WorkflowAutoAnnotationGatewayDispatcher,
    )
    from backend.service.application.deployments.published_inference_gateway import (
        TaskTypeDeploymentPublishedInferenceGateway,
    )
    from backend.service.application.models.inference.inference_gateway import (
        AsyncInferenceGatewayDispatcherRegistry,
    )
    from backend.service.application.runtime.deployment.runtime_factory import (
        _build_async_inference_gateway_execution_handler,
    )
    from backend.service.infrastructure.persistence.model_orm import ModelVersionRecord

    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="sync-async-v1.db"
    )
    settings = BackendServiceSettings()
    settings.database.url = f"sqlite:///{(tmp_path / 'sync-async-v1.db').as_posix()}"
    settings.dataset_storage.root_dir = storage.root_dir

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = settings
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    app.state.detection_async_inference_service_id = "sync-async-test"
    app.state.workflow_auto_annotation_service_id = "annotation-sync-gateway-test"

    repo_packs = Path(__file__).resolve().parents[1] / "custom_nodes"
    pack_loader = LocalNodePackLoader(repo_packs)
    pack_loader.refresh()
    node_catalog = NodeCatalogRegistry(node_pack_loader=pack_loader)
    app.state.node_catalog_registry = node_catalog

    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )

    class _FakeSupervisor:
        """可独立模拟 sync / async 进程运行状态与单次推理的轻量 supervisor 桩。"""

        def __init__(self, mode: str, running_ids: set[str]):
            self.mode = mode
            self.running_ids = running_ids
            self.calls: list[str] = []

        def ensure_deployment(self, config):
            return None

        def get_status(self, config):
            state = (
                "running"
                if config.deployment_instance_id in self.running_ids
                else "stopped"
            )
            return SimpleNamespace(process_state=state)

        def run_inference(self, *, config, request, preview_output_object_key=None):
            from backend.service.application.runtime.contracts.detection.prediction import (
                DetectionPredictionDetection,
                DetectionPredictionExecutionResult,
                DetectionRuntimeSessionInfo,
                DetectionRuntimeTensorSpec,
            )

            self.calls.append(config.deployment_instance_id)
            session_info = DetectionRuntimeSessionInfo(
                backend_name="onnxruntime",
                model_uri="models/fake.onnx",
                device_name="cpu",
                input_spec=DetectionRuntimeTensorSpec(
                    name="images", shape=(1, 3, 32, 32), dtype="float32"
                ),
                output_spec=DetectionRuntimeTensorSpec(
                    name="output0", shape=(1, 84, 1), dtype="float32"
                ),
                metadata={},
            )
            return SimpleNamespace(
                deployment_instance_id=config.deployment_instance_id,
                instance_id=f"{self.mode}-inst-1",
                process_id=9999,
                elapsed_ms=1.5,
                preview_image_transfer=None,
                execution_result=DetectionPredictionExecutionResult(
                    image_width=32,
                    image_height=32,
                    detections=(
                        DetectionPredictionDetection(
                            bbox_xyxy=(2.0, 2.0, 18.0, 18.0),
                            class_id=0,
                            class_name="bolt",
                            score=0.91,
                        ),
                    ),
                    preview_image_bytes=None,
                    runtime_session_info=session_info,
                    latency_ms=1.5,
                ),
            )

    dep_service = SqlAlchemyDeploymentInstanceService(
        session_factory=factory, dataset_storage=storage
    )

    def _create_dep(prefix: str, display_name: str, *, source_kind: str = "training-output"):
        mv_id = seed_yolox_model_version(
            session_factory=factory,
            dataset_storage=storage,
            source_prefix=prefix,
            training_task_id=prefix,
            model_name=prefix,
            dataset_version_id=f"ds-{prefix}",
            checkpoint_file_id=f"ckpt-{prefix}",
            labels_file_id=f"labels-{prefix}",
        )
        if source_kind != "training-output":
            with factory.create_session() as session:
                mv = session.get(ModelVersionRecord, mv_id)
                mv.source_kind = source_kind
                session.commit()
        return dep_service.create_deployment_instance(
            DeploymentInstanceCreateRequest(
                project_id="project-1",
                model_version_id=mv_id,
                display_name=display_name,
            ),
            created_by="test",
        )

    dep_sync_only = _create_dep("dep-sync-only", "Sync Only Detect")
    dep_async_only = _create_dep("dep-async-only", "Async Only Detect")
    dep_imported = _create_dep(
        "dep-imported", "Imported Detect", source_kind="deployment-import"
    )
    dep_stopped = _create_dep("dep-stopped", "Stopped Detect")

    with factory.create_session() as session:
        s_sync = session.get(
            DeploymentRuntimeStateRecord, (dep_sync_only.deployment_instance_id, "sync")
        )
        s_sync.desired_state = s_sync.observed_state = "running"

        s_async = session.get(
            DeploymentRuntimeStateRecord,
            (dep_async_only.deployment_instance_id, "async"),
        )
        s_async.desired_state = s_async.observed_state = "running"

        s_imp = session.get(
            DeploymentRuntimeStateRecord, (dep_imported.deployment_instance_id, "sync")
        )
        s_imp.desired_state = s_imp.observed_state = "running"
        session.commit()

    sync_sup = _FakeSupervisor(
        "sync",
        {dep_sync_only.deployment_instance_id, dep_imported.deployment_instance_id},
    )
    async_sup = _FakeSupervisor("async", {dep_async_only.deployment_instance_id})

    app.state.published_inference_gateway = TaskTypeDeploymentPublishedInferenceGateway(
        deployment_services_by_task_type={"detection": dep_service},
        deployment_process_supervisors_by_task_type={"detection": sync_sup},
        async_deployment_process_supervisors_by_task_type={"detection": async_sup},
    )
    registry = AsyncInferenceGatewayDispatcherRegistry(
        queue_backend=queue,
        execution_handler=_build_async_inference_gateway_execution_handler(
            deployment_process_supervisor=async_sup,
            sync_deployment_process_supervisor=sync_sup,
            async_inference_service_id="sync-async-test",
        ),
        service_id="sync-async-test",
        dataset_storage=storage,
    )
    registry.start()
    app.state.detection_async_inference_gateway_dispatcher_registry = registry
    annotation_gateway = WorkflowAutoAnnotationGatewayDispatcher(
        queue_backend=queue,
        dataset_storage=storage,
        runtime_service=None,
        published_gateway=app.state.published_inference_gateway,
        service_id=app.state.workflow_auto_annotation_service_id,
    )

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="sync-async-worker",
    )

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once()

    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="v2-sync-async",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:run",
                "models:read",
                "workflows:read",
                "workflows:write",
            ),
            project_ids=("project-1",),
        )
    )

    try:
        annotation_gateway.start()
        with TestClient(app) as client:
            # 当前提供的内置预设导入后自动发布默认 v1。
            presets = client.get(
                "/api/v1/annotations/workflow-presets",
                params={"project_id": "project-1"},
                headers=headers,
            ).json()["items"]
            assert len(presets) == 4
            for spec in presets:
                imp = client.post(
                    f"/api/v1/annotations/workflow-presets/{spec['preset_id']}/import",
                    params={"project_id": "project-1"},
                    headers=headers,
                )
                assert imp.status_code == 201, f"{spec['preset_id']}: {imp.text}"
                body = imp.json()
                assert body["imported"] is True
                assert body["published"] is True
                assert body["display_version"] == "v1"
                assert body["workflow_app_version_id"]

            # 2. 创建标注作业并验证 4 个部署全部返回（运行中排在最前，含 imported 与 sync/async）
            batch = client.post(
                "/api/v1/annotations/image-batches?project_id=project-1",
                headers=headers,
                files={"file": ("b.zip", _zip_images(["1.png", "2.png"]), "application/zip")},
            ).json()
            created = AnnotationService(factory, storage).create(
                CreateJob(
                    request_id="sync-async-job",
                    project_id="project-1",
                    name="同步异步互通测试",
                    task_type="detection",
                    source_kind="image_batch",
                    image_batch_id=batch["image_batch_id"],
                    rules={"categories": [{"id": 0, "name": "bolt"}]},
                ),
                "v2-sync-async",
            )
            job_id = created["job_id"]
            work()
            samples = client.get(
                f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers
            ).json()["items"]

            sources = client.get(
                f"/api/v1/annotations/jobs/{job_id}/auto-label-sources",
                headers=headers,
            ).json()["items"]
            assert len(sources) == 4
            by_id = {item["deployment_instance_id"]: item for item in sources}
            assert by_id[dep_sync_only.deployment_instance_id]["ready"] is True
            assert by_id[dep_sync_only.deployment_instance_id]["available_modes"] == ["sync"]
            assert by_id[dep_async_only.deployment_instance_id]["ready"] is True
            assert by_id[dep_async_only.deployment_instance_id]["available_modes"] == ["async"]
            assert by_id[dep_imported.deployment_instance_id]["ready"] is True
            assert by_id[dep_stopped.deployment_instance_id]["ready"] is False
            # 未启动部署排在就绪部署之后
            assert sources[-1]["deployment_instance_id"] == dep_stopped.deployment_instance_id

            # 3. 仅异步运行的部署支持单图快速预测与 5 图预览
            async_src = by_id[dep_async_only.deployment_instance_id]
            qp_async = client.post(
                f"/api/v1/annotations/jobs/{job_id}/samples/{samples[0]['id']}/quick-predict",
                headers=headers,
                json={
                    "source_kind": "deployment",
                    "deployment_instance_id": dep_async_only.deployment_instance_id,
                    "source_revision": async_src["revision"],
                    "expected_draft_revision": 0,
                    "expected_rules_revision": 1,
                    "category_mapping": {"0": 0},
                    "score_threshold": 0.3,
                },
            )
            assert qp_async.status_code == 200, qp_async.text
            assert len(qp_async.json()["objects"]) == 1
            assert dep_async_only.deployment_instance_id in async_sup.calls

            # 4. 仅同步运行的导入部署支持单图快速预测、5 图预览与后台批量自动标注
            imp_src = by_id[dep_imported.deployment_instance_id]
            prev_imp = client.post(
                f"/api/v1/annotations/jobs/{job_id}/auto-label/preview",
                headers=headers,
                json={
                    "source_kind": "deployment",
                    "deployment_instance_id": dep_imported.deployment_instance_id,
                    "source_revision": imp_src["revision"],
                    "expected_rules_revision": 1,
                    "category_mapping": {"0": 0},
                    "score_threshold": 0.3,
                },
            )
            assert prev_imp.status_code == 200, prev_imp.text
            assert prev_imp.json()["sample_count"] == 2

            run_res = client.post(
                f"/api/v1/annotations/jobs/{job_id}/auto-label-runs",
                headers=headers,
                json={
                    "request_id": "sync-only-batch-run",
                    "source_kind": "deployment",
                    "deployment_instance_id": dep_sync_only.deployment_instance_id,
                    "source_revision": by_id[dep_sync_only.deployment_instance_id][
                        "revision"
                    ],
                    "write_strategy": "unannotated_only",
                    "category_mapping": {"0": 0},
                    "sample_ids": [],
                    "expected_rules_revision": 1,
                    "score_threshold": 0.3,
                },
            )
            assert run_res.status_code == 202, run_res.text
            work()
            run_detail = client.get(
                f"/api/v1/annotations/jobs/{job_id}/auto-label-runs/{run_res.json()['id']}",
                headers=headers,
            ).json()
            assert run_detail["state"] == "succeeded", run_detail
            assert run_detail["applied_samples"] == 2
            assert sync_sup.calls.count(dep_sync_only.deployment_instance_id) == 2
            assert dep_sync_only.deployment_instance_id not in async_sup.calls
    finally:
        annotation_gateway.stop()
        registry.stop()
