"""Phase 6 测试：编辑器内嵌 AI 候选、单图预标与单次无状态交互式辅助。"""

import base64
from contextlib import ExitStack
from io import BytesIO
import json
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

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
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeSyncInvokeResult,
)
from backend.service.domain.workflows.workflow_runtime_records import (
    WorkflowAppRuntime,
    WorkflowAppVersion,
    WorkflowRun,
    WorkflowRuntimeRevision,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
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


class _StubAssistRuntimeService:
    """模拟主服务侧 WorkflowRuntimeService，记录预校验字段与输入结构。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def invoke_workflow_app_runtime_with_response(
        self,
        workflow_runtime_id,
        request,
        *,
        created_by=None,
        execution_acquisition_mode="reject",
    ):
        self.calls.append(
            (workflow_runtime_id, request, created_by, execution_acquisition_mode)
        )
        raw_outputs = self.handler(workflow_runtime_id, request)
        return WorkflowRuntimeSyncInvokeResult(
            workflow_run=WorkflowRun(
                workflow_run_id="wf-assist-run-1",
                workflow_runtime_id=workflow_runtime_id,
                project_id="project-1",
                application_id="app-interactive",
                state="succeeded",
                outputs=raw_outputs,
            ),
            raw_outputs=raw_outputs,
        )


def _seed_contracts(storage) -> tuple[str, str]:
    interactive_key = "workflows/projects/project-1/app-interactive/contract-v1.json"
    plain_key = "workflows/projects/project-1/app-plain/contract-v1.json"
    storage.write_bytes(
        interactive_key,
        json.dumps(
            {
                "format_id": "amvision.workflow-app-contract.v1",
                "application_id": "app-interactive",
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
                        "display_name": "交互视觉提示",
                        "binding_kind": "prompt",
                        "payload_type_id": "prompt-regions.v1",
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
    storage.write_bytes(
        plain_key,
        json.dumps(
            {
                "format_id": "amvision.workflow-app-contract.v1",
                "application_id": "app-plain",
                "inputs": [
                    {
                        "binding_id": "image",
                        "display_name": "输入图像",
                        "binding_kind": "image",
                        "payload_type_id": "image-ref.v1",
                        "required": True,
                    },
                    {
                        "binding_id": "text_prompt",
                        "display_name": "文本提示",
                        "binding_kind": "text",
                        "payload_type_id": "text.v1",
                        "required": False,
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
    return interactive_key, plain_key


def _solid_rgb_png(width: int = 32, height: int = 32) -> bytes:
    img = Image.new("RGB", (width, height), (96, 120, 144))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _hollow_mask_png(width: int, height: int) -> bytes:
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    draw.rectangle([2, 2, width - 3, height - 3], fill=255)
    draw.rectangle(
        [width // 3, height // 3, (width * 2) // 3, (height * 2) // 3], fill=0
    )
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_phase6_interactive_assist_and_strict_revisions(tmp_path):
    """验证交互式来源过滤、四类视觉提示、无损掩膜还原与 409 严格代次/草稿冲突校验。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="assist-p6.db"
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

    interactive_key, plain_key = _seed_contracts(storage)

    def handle_assist_invoke(_runtime_id, invoke_req):
        img_ref = invoke_req.input_bindings["image"]
        prompt_payload = invoke_req.input_bindings["prompts"]
        assert prompt_payload["source_image"]["object_key"] == img_ref["object_key"]
        item0 = prompt_payload["items"][0]
        assert item0["display_name"] == "缺陷"
        width = int(img_ref["width"])
        height = int(img_ref["height"])
        mask_png = _hollow_mask_png(width, height)
        mask_receipt = storage.write_immutable_object(
            object_prefix="workflows/runtime-outputs/test-assist",
            content=mask_png,
            media_type="image/png",
            extension="png",
        )
        return {
            "regions": {
                "items": [
                    {
                        "class_name": "缺陷",
                        "score": None if item0["prompt_kind"] == "mask" else 0.91,
                        "bbox_xyxy": [2, 2, width - 3, height - 3],
                        "mask_image": {
                            "transport_kind": "storage",
                            "object_key": mask_receipt.metadata.object_key,
                            "media_type": "image/png",
                        },
                    }
                ]
            }
        }

    stub_runtime = _StubAssistRuntimeService(handle_assist_invoke)
    app.state.workflow_runtime_service = stub_runtime

    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        for app_id, ver_id, contract_key, rev_id, rt_id, name, state, epoch in (
            (
                "app-interactive",
                "wf-ver-inter",
                interactive_key,
                "wf-rev-inter",
                "wf-rt-inter",
                "SAM3 交互分割",
                "running",
                "worker-epoch-1",
            ),
            (
                "app-stopped",
                "wf-ver-stopped",
                interactive_key,
                "wf-rev-stopped",
                "wf-rt-stopped",
                "SAM3 未启动实例",
                "stopped",
                None,
            ),
            (
                "app-plain",
                "wf-ver-plain",
                plain_key,
                "wf-rev-plain",
                "wf-rt-plain",
                "纯文本分割应用",
                "running",
                "worker-epoch-plain",
            ),
        ):
            unit.workflow_runtime.add_workflow_app_version(
                WorkflowAppVersion(
                    workflow_app_version_id=ver_id,
                    project_id="project-1",
                    application_id=app_id,
                    version_number=1,
                    display_version="v1",
                    release_notes="",
                    application_snapshot_object_key=f"app-snap-{app_id}",
                    template_snapshot_object_key=f"tpl-snap-{app_id}",
                    contract_snapshot_object_key=contract_key,
                    dependency_manifest_object_key=f"dep-snap-{app_id}",
                    content_fingerprint="c" * 64,
                    contract_fingerprint="d" * 64,
                    state="published",
                )
            )
            unit.commit()
            unit.workflow_runtime.save_workflow_app_runtime(
                WorkflowAppRuntime(
                    workflow_runtime_id=rt_id,
                    project_id="project-1",
                    application_id=app_id,
                    display_name=name,
                    application_snapshot_object_key=f"app-snap-{app_id}",
                    template_snapshot_object_key=f"tpl-snap-{app_id}",
                    active_revision_id=rev_id,
                    desired_revision_id=rev_id,
                    revision_generation=1,
                    desired_state=state,
                    observed_state=state,
                    worker_instance_id=epoch,
                    health_summary=(
                        {
                            "model_sessions": {
                                "sessions": [
                                    {
                                        "loader_node_id": "load_sam3",
                                        "model_family": "sam3",
                                        "model_asset_id": "sam3/default",
                                        "device": "cuda:0",
                                        "precision": "fp16",
                                        "state": "ready",
                                        "capabilities": ["interactive"],
                                    }
                                ]
                            }
                        }
                        if state == "running"
                        else {}
                    ),
                )
            )
            unit.workflow_runtime.add_workflow_runtime_revision(
                WorkflowRuntimeRevision(
                    workflow_runtime_revision_id=rev_id,
                    workflow_runtime_id=rt_id,
                    generation=1,
                    workflow_app_version_id=ver_id,
                    execution_policy_snapshot_object_key=None,
                    expected_snapshot_fingerprint="c" * 64,
                    state="active",
                )
            )
            unit.commit()
    finally:
        unit.close()

    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="p6-editor",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:run",
                "workflows:read",
            ),
            project_ids=("project-1",),
        )
    )
    archive_buf = BytesIO()
    with ZipFile(archive_buf, "w") as archive:
        archive.writestr("part1.png", _solid_rgb_png(32, 32))

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="p6-prepare-worker",
    )

    client = TestClient(app)
    with client:
        caps = client.get("/api/v1/annotations/capabilities", headers=headers)
        assert caps.status_code == 200
        assert caps.json()["interactive_assist"] is True
        assert set(caps.json()["interactive_assist_types"]) == {
            "detection",
            "segmentation",
        }

        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=headers,
            files={"file": ("p6.zip", archive_buf.getvalue())},
        )
        assert batch.status_code == 201
        batch_id = batch.json()["image_batch_id"]
        seg_job = client.post(
            "/api/v1/annotations/jobs",
            headers=headers,
            json={
                "request_id": "create-p6-seg",
                "project_id": "project-1",
                "name": "Phase6 实例分割",
                "task_type": "segmentation",
                "source_kind": "image_batch",
                "image_batch_id": batch_id,
                "rules": {"categories": [{"id": 0, "name": "缺陷"}]},
            },
        ).json()
        det_job = client.post(
            "/api/v1/annotations/jobs",
            headers=headers,
            json={
                "request_id": "create-p6-det",
                "project_id": "project-1",
                "name": "Phase6 检测",
                "task_type": "detection",
                "source_kind": "image_batch",
                "image_batch_id": batch_id,
                "rules": {"categories": [{"id": 0, "name": "缺陷"}]},
            },
        ).json()

        seg_job_id = seg_job["job_id"]
        det_job_id = det_job["job_id"]

        for _ in range(2):
            QueueOutboxDispatcher(
                session_factory=factory, queue_backend=queue
            ).dispatch_once()
            assert worker.run_once()

        # 1. assist-sources 只发现含 prompt-regions.v1 的应用，过滤掉纯文本应用，且不自动启动停止的应用。
        src_res = client.get(
            f"/api/v1/annotations/jobs/{seg_job_id}/assist-sources", headers=headers
        )
        assert src_res.status_code == 200
        sources = src_res.json()["items"]
        assert {item["workflow_runtime_id"] for item in sources} == {
            "wf-rt-inter",
            "wf-rt-stopped",
        }
        ready_src = next(
            item for item in sources if item["workflow_runtime_id"] == "wf-rt-inter"
        )
        stopped_src = next(
            item for item in sources if item["workflow_runtime_id"] == "wf-rt-stopped"
        )
        assert ready_src["ready"] is True
        assert ready_src["worker_epoch"] == "worker-epoch-1"
        assert ready_src["model_sessions"] == [
            {
                "loader_node_id": "load_sam3",
                "model_family": "sam3",
                "model_asset_id": "sam3/default",
                "device": "cuda:0",
                "precision": "fp16",
                "quantization_mode": None,
                "state": "ready",
                "capabilities": ["interactive"],
            }
        ]
        assert stopped_src["ready"] is False
        assert stopped_src["model_sessions"] == []

        seg_sample = client.get(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples", headers=headers
        ).json()["items"][0]

        # 2. 正负点选提示（segmentation）-> 无损 RLE + COCO BBox + 严格校验字段透传
        pt_res = client.post(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples/{seg_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-inter",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_draft_revision": seg_sample["revision"],
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "point",
                "points": [
                    {"x": 10.0, "y": 10.0, "label": "positive"},
                    {"x": 16.0, "y": 16.0, "label": "negative"},
                ],
            },
        )
        assert pt_res.status_code == 200
        pt_body = pt_res.json()
        assert len(pt_body["objects"]) == 1
        assert pt_body["objects"][0]["rle"]["size"] == [32, 32]
        assert sum(pt_body["objects"][0]["rle"]["counts"]) == 32 * 32
        assert pt_body["scores"] == [0.91]
        assert stub_runtime.calls[-1][1].expected_worker_instance_id == "worker-epoch-1"
        assert stub_runtime.calls[-1][3] == "reject"

        # 3. 框选提示（detection 自动推导 bbox，去除 rle/polygons）
        det_sample = client.get(
            f"/api/v1/annotations/jobs/{det_job_id}/samples", headers=headers
        ).json()["items"][0]
        box_res = client.post(
            f"/api/v1/annotations/jobs/{det_job_id}/samples/{det_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-inter",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_draft_revision": det_sample["revision"],
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "box",
                "bbox_xyxy": [2.0, 2.0, 29.0, 29.0],
            },
        )
        assert box_res.status_code == 200
        assert box_res.json()["objects"][0]["bbox"] == [2.0, 2.0, 27.0, 27.0]
        assert box_res.json()["objects"][0]["rle"] is None

        # 4. Polygon 与 Mask 提示（可空分数 score=null 合法透传）
        poly_res = client.post(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples/{seg_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-inter",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_draft_revision": seg_sample["revision"],
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "polygon",
                "polygon_xy": [[2.0, 2.0], [28.0, 2.0], [28.0, 28.0]],
            },
        )
        assert poly_res.status_code == 200

        mask_b64 = base64.b64encode(_hollow_mask_png(32, 32)).decode("ascii")
        mask_res = client.post(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples/{seg_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-inter",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_draft_revision": seg_sample["revision"],
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "mask",
                "mask_base64": mask_b64,
            },
        )
        assert mask_res.status_code == 200
        assert mask_res.json()["scores"] == [None]

        # 5. 严格 409 冲突拒绝：未启动应用 / worker 重启换代 / 过期草稿修订 / 过期规则修订
        stopped_call = client.post(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples/{seg_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-stopped",
                "expected_source_revision": stopped_src["revision"],
                "expected_worker_epoch": None,
                "expected_draft_revision": seg_sample["revision"],
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "point",
                "points": [{"x": 8.0, "y": 8.0, "label": "positive"}],
            },
        )
        assert stopped_call.status_code == 409

        stale_draft_call = client.post(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples/{seg_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-inter",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_draft_revision": seg_sample["revision"] + 1,
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "point",
                "points": [{"x": 8.0, "y": 8.0, "label": "positive"}],
            },
        )
        assert stale_draft_call.status_code == 409

        stale_epoch_call = client.post(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples/{seg_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-inter",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": "worker-epoch-old",
                "expected_draft_revision": seg_sample["revision"],
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "point",
                "points": [{"x": 8.0, "y": 8.0, "label": "positive"}],
            },
        )
        assert stale_epoch_call.status_code == 409

        # 模拟 worker 重启更换 worker_instance_id 后，旧 expected_source_revision 同样被拒绝
        from backend.service.infrastructure.persistence.workflow_runtime_orm import (
            WorkflowAppRuntimeRecord,
        )

        with factory.create_session() as session:
            row = session.get(WorkflowAppRuntimeRecord, "wf-rt-inter")
            row.worker_instance_id = "worker-epoch-2"
            session.commit()

        restarted_call = client.post(
            f"/api/v1/annotations/jobs/{seg_job_id}/samples/{seg_sample['id']}/assist/predict",
            headers=headers,
            json={
                "workflow_runtime_id": "wf-rt-inter",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": "worker-epoch-1",
                "expected_draft_revision": seg_sample["revision"],
                "expected_rules_revision": 1,
                "image_input": "image",
                "prompt_input": "prompts",
                "output_binding": "regions",
                "category_id": 0,
                "prompt_kind": "point",
                "points": [{"x": 8.0, "y": 8.0, "label": "positive"}],
            },
        )
        assert restarted_call.status_code == 409


def test_phase6_sample_candidates_and_quick_predict(tmp_path):
    """验证单样本候选聚合（去重、过期状态）与编辑器内单图预标入口。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="quick-p6.db"
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    app.state.async_inference_service_id = "async-quick-p6"
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )

    model_version_id = seed_yolox_model_version(
        session_factory=factory,
        dataset_storage=storage,
        source_prefix="p6-training",
        training_task_id="p6-training",
        model_name="p6-training",
        dataset_version_id="dataset-p6",
        checkpoint_file_id="p6-ckpt",
        labels_file_id="p6-labels",
    )
    dep = SqlAlchemyDeploymentInstanceService(
        session_factory=factory, dataset_storage=storage
    ).create_deployment_instance(
        DeploymentInstanceCreateRequest(
            project_id="project-1",
            model_version_id=model_version_id,
            display_name="Quick Detect",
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
        with Image.open(storage.resolve(request.input_uri)) as image:
            width, height = image.size
        return {
            "execution_result": {
                "image_width": width,
                "image_height": height,
                "detections": [
                    {
                        "bbox_xyxy": [1, 1, width - 1, height - 1],
                        "class_id": 0,
                        "score": 0.87,
                    }
                ],
            }
        }

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="quick-p6-worker",
    )

    def work():
        QueueOutboxDispatcher(
            session_factory=factory, queue_backend=queue
        ).dispatch_once()
        assert worker.run_once()

    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="p6-quick-user",
            scopes=(
                "annotations:read",
                "annotations:write",
                "annotations:run",
                "models:read",
            ),
            project_ids=("project-1",),
        )
    )
    archive_buf = BytesIO()
    with ZipFile(archive_buf, "w") as archive:
        archive.writestr("sample.png", _solid_rgb_png(32, 32))

    client = TestClient(app)
    with client, ExitStack() as resources:
        dispatcher = AsyncInferenceGatewayDispatcher(
            queue_backend=queue,
            execution_handler=execute_inference,
            service_id="async-quick-p6",
            deployment_instance_id=dep.deployment_instance_id,
        )
        dispatcher.dataset_storage = storage
        dispatcher.start()
        resources.callback(dispatcher.stop)

        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=headers,
            files={"file": ("quick.zip", archive_buf.getvalue())},
        ).json()
        job = client.post(
            "/api/v1/annotations/jobs",
            headers=headers,
            json={
                "request_id": "create-quick-job",
                "project_id": "project-1",
                "name": "Quick Predict Job",
                "task_type": "detection",
                "source_kind": "image_batch",
                "image_batch_id": batch["image_batch_id"],
                "rules": {"categories": [{"id": 0, "name": "object"}]},
            },
        ).json()
        work()

        job_id = job["job_id"]
        src = client.get(
            f"/api/v1/annotations/jobs/{job_id}/auto-label-sources",
            headers=headers,
        ).json()["items"][0]
        sample = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers
        ).json()["items"][0]

        quick = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/{sample['id']}/quick-predict",
            headers=headers,
            json={
                "request_id": "quick-1",
                "source_kind": "deployment",
                "deployment_instance_id": dep.deployment_instance_id,
                "source_revision": src["revision"],
                "expected_draft_revision": sample["revision"],
                "expected_rules_revision": 1,
                "category_mapping": {"0": 0},
                "score_threshold": 0.3,
            },
        )
        assert quick.status_code == 202
        work()

        cand_res = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{sample['id']}/candidates",
            headers=headers,
        )
        assert cand_res.status_code == 200
        groups = cand_res.json()["groups"]
        assert len(groups) == 1
        assert groups[0]["stale"] is False
        assert groups[0]["pending_count"] == 1
        assert groups[0]["candidates"][0]["state"] == "pending"

        # 人工修改草稿后，未应用的候选应立即显示为 stale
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
                            "id": "manual-1",
                            "category_id": 0,
                            "bbox": [2, 2, 10, 10],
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
        stale_res = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{sample['id']}/candidates",
            headers=headers,
        ).json()
        assert stale_res["groups"][0]["stale"] is True
        assert stale_res["groups"][0]["candidates"][0]["state"] == "stale"
