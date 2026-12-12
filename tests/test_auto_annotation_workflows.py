"""本地 Workflow 应用自动标注的权限、契约、掩膜持久化与重试边界回归。"""

import json
from contextlib import ExitStack
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
)
from backend.service.application.auto_annotation_workflows import (
    AutoAnnotationWorkflows,
    WorkflowAutoAnnotationGatewayDispatcher,
    materialize_annotation_workflow_result,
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
from backend.service.settings import BackendServiceSettings
from backend.workers.datasets.workspace_queue_worker import DatasetWorkspaceQueueWorker
from tests.api_test_support import (
    build_bearer_headers,
    create_test_runtime,
    issue_test_user_token,
)


class _StubWorkflowRuntimeService:
    """模拟主服务侧 WorkflowRuntimeService，验证 gateway 调起、清理与掩膜物化。"""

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
        self.calls.append((workflow_runtime_id, request, created_by, execution_acquisition_mode))
        raw_outputs = self.handler(workflow_runtime_id, request)
        return WorkflowRuntimeSyncInvokeResult(
            workflow_run=WorkflowRun(
                workflow_run_id="wf-run-1",
                workflow_runtime_id=workflow_runtime_id,
                project_id="project-1",
                application_id="app-1",
                state="succeeded",
                outputs=raw_outputs,
            ),
            raw_outputs=raw_outputs,
        )


def _seed_contract(storage, key: str) -> None:
    storage.write_bytes(
        key,
        json.dumps(
            {
                "format_id": "amvision.workflow-app-contract.v1",
                "application_id": "app-1",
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
                        "display_name": "目标提示词",
                        "binding_kind": "text",
                        "payload_type_id": "text.v1",
                        "required": False,
                    },
                ],
                "outputs": [
                    {
                        "binding_id": "regions",
                        "display_name": "分割区域",
                        "payload_type_id": "regions.v1",
                    }
                ],
            }
        ).encode("utf-8"),
    )


def _build_test_rgb_png(width: int = 32, height: int = 32) -> bytes:
    image = Image.new("RGB", (width, height), (90, 110, 130))
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_workflow_annotation_reports_run_error_before_reading_outputs(tmp_path):
    """失败的同步调用没有输出时，保留具体运行错误。"""
    import pytest

    from backend.service.application.errors import ServiceError

    _, storage, _ = create_test_runtime(tmp_path, database_name="workflow-result.db")
    error_message = "等待 workflow runtime worker 同步调用结果超时"
    result = WorkflowRuntimeSyncInvokeResult(
        workflow_run=WorkflowRun(
            workflow_run_id="wf-run-timeout",
            workflow_runtime_id="wf-rt-1",
            project_id="project-1",
            application_id="app-1",
            state="timed_out",
            error_message=error_message,
        ),
    )

    with pytest.raises(ServiceError) as error:
        materialize_annotation_workflow_result(result, expected_size=(32, 32), dataset_storage=storage)

    assert error.value.code == "annotation_workflow_execution_failed"
    assert str(error.value) == error_message


def test_single_image_text_assist_selects_output_for_job_geometry(tmp_path):
    """使用公开绑定挑选定位框或串联轮廓，仅有 SAM3 节点不足以证明串联。"""
    factory, storage, _ = create_test_runtime(tmp_path, database_name="text-assist.db")
    examples = Path(__file__).resolve().parents[1] / "docs" / "examples" / "workflows"
    workflows = AutoAnnotationWorkflows(factory, storage)
    for name, detection, segmentation in (
        ("annotation_locateanything_text_locate", "regions", None),
        ("annotation_locateanything_sam3_pipeline", None, "regions"),
    ):
        graph = (examples / f"{name}.template.json").read_bytes()
        app = json.loads((examples / f"{name}.application.json").read_text(encoding="utf-8"))
        outputs = [
            {**item, "payload_type_id": item["config"]["payload_type_id"]}
            for item in app["bindings"] if item["direction"] == "output"
        ]
        key = f"workflows/{name}.json"
        storage.write_bytes(key, graph)
        assert workflows._text_assist_output(key, outputs, "detection") == detection
        assert workflows._text_assist_output(key, outputs, "segmentation") == segmentation
        assert workflows._batch_output_ids(key, outputs, "classification") == set()
        assert workflows._batch_output_ids(key, outputs, "detection") == {
            item["binding_id"] for item in outputs
        }
        assert workflows._batch_output_ids(key, outputs, "segmentation") == (
            {segmentation} if segmentation else set()
        )
        if segmentation:
            disconnected = json.loads(graph)
            disconnected["edges"] = [
                edge for edge in disconnected["edges"] if edge["edge_id"] != "edge-sam3-box-prompts"
            ]
            storage.write_bytes(key, json.dumps(disconnected).encode("utf-8"))
            assert workflows._text_assist_output(key, outputs, "segmentation") is None


def _build_hollow_mask_png(width: int, height: int) -> bytes:
    image = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(image)
    draw.rectangle([4, 4, max(6, width - 5), max(6, height - 5)], fill=255)
    # 中央留洞，校验无损 RLE 不丢失内部空洞。
    if width >= 20 and height >= 20:
        draw.rectangle([width // 3, height // 3, (width * 2) // 3, (height * 2) // 3], fill=0)
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_workflow_auto_annotation_sources_stopped_guard_and_e2e_masks(tmp_path):
    """验证 Workflow 来源发现、未启动拒绝、检测可空分数、分割 RLE 保真及换版拒绝重试。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="auto-wf-tests.db"
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(annotations_router, prefix="/api/v1")
    app.include_router(auto_annotations_router, prefix="/api/v1")
    app.state.backend_service_settings = BackendServiceSettings()
    app.state.session_factory = factory
    app.state.dataset_storage = storage
    app.state.workflow_auto_annotation_service_id = "wf-auto-test"
    LocalProjectBootstrapService(
        session_factory=factory, dataset_storage=storage
    ).bootstrap_project(
        ProjectBootstrapRequest(project_id="project-1"), initialized_by="test"
    )

    contract_key = "workflows/projects/project-1/app-1/contract-v1.json"
    _seed_contract(storage, contract_key)
    point_contract_key = "workflows/projects/project-1/app-point/contract-v1.json"
    point_contract = json.loads(storage.resolve(contract_key).read_text(encoding="utf-8"))
    point_contract["inputs"][1].update(payload_type_id="prompt-regions.v1", required=True)
    storage.write_bytes(point_contract_key, json.dumps(point_contract).encode("utf-8"))

    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        unit.workflow_runtime.add_workflow_app_version(
            WorkflowAppVersion(
                workflow_app_version_id="wf-ver-1",
                project_id="project-1",
                application_id="app-1",
                version_number=1,
                display_version="v1",
                release_notes="",
                application_snapshot_object_key="app-snap",
                template_snapshot_object_key="tpl-snap",
                contract_snapshot_object_key=contract_key,
                dependency_manifest_object_key="dep-snap",
                content_fingerprint="c" * 64,
                contract_fingerprint="d" * 64,
                state="published",
            )
        )
        unit.commit()
        unit.workflow_runtime.save_workflow_app_runtime(
            WorkflowAppRuntime(
                workflow_runtime_id="wf-rt-ready",
                project_id="project-1",
                application_id="app-1",
                display_name="SAM3 文本分割应用",
                application_snapshot_object_key="app-snap",
                template_snapshot_object_key="tpl-snap",
                active_revision_id="wf-rev-ready",
                desired_revision_id="wf-rev-ready",
                revision_generation=1,
                desired_state="running",
                observed_state="running",
                health_summary={
                    "model_sessions": {
                        "sessions": [
                            {
                                "loader_node_id": "load_locateanything",
                                "model_family": "locateanything",
                                "model_asset_id": "locateanything/default",
                                "device": "cuda:0",
                                "precision": "nf4",
                                "quantization_mode": "nf4-full",
                                "state": "ready",
                                "capabilities": ["text-locate"],
                            },
                            {
                                "loader_node_id": "load_sam3",
                                "model_family": "sam3",
                                "model_asset_id": "sam3/default",
                                "device": "cuda:0",
                                "precision": "fp16",
                                "state": "ready",
                                "capabilities": ["interactive"],
                            },
                        ]
                    }
                },
            )
        )
        unit.workflow_runtime.add_workflow_runtime_revision(
            WorkflowRuntimeRevision(
                workflow_runtime_revision_id="wf-rev-ready",
                workflow_runtime_id="wf-rt-ready",
                generation=1,
                workflow_app_version_id="wf-ver-1",
                execution_policy_snapshot_object_key=None,
                expected_snapshot_fingerprint="c" * 64,
                state="active",
            )
        )
        unit.session.flush()
        point_version = unit.workflow_runtime.get_workflow_app_version("wf-ver-1")
        point_runtime = unit.workflow_runtime.get_workflow_app_runtime("wf-rt-ready")
        unit.workflow_runtime.add_workflow_app_version(replace(
            point_version, workflow_app_version_id="wf-ver-point", application_id="app-point",
            contract_snapshot_object_key=point_contract_key,
        ))
        unit.workflow_runtime.save_workflow_app_runtime(replace(
            point_runtime, workflow_runtime_id="wf-rt-point", application_id="app-point",
            display_name="A SAM3 点框", active_revision_id="wf-rev-point", desired_revision_id="wf-rev-point",
        ))
        unit.workflow_runtime.add_workflow_runtime_revision(WorkflowRuntimeRevision(
            workflow_runtime_revision_id="wf-rev-point", workflow_runtime_id="wf-rt-point",
            generation=1, workflow_app_version_id="wf-ver-point", expected_snapshot_fingerprint="c" * 64,
            execution_policy_snapshot_object_key=None, state="active",
        ))
        unit.workflow_runtime.save_workflow_app_runtime(
            WorkflowAppRuntime(
                workflow_runtime_id="wf-rt-stopped",
                project_id="project-1",
                application_id="app-1",
                display_name="已停止定位应用",
                application_snapshot_object_key="app-snap",
                template_snapshot_object_key="tpl-snap",
                active_revision_id="wf-rev-stopped",
                desired_revision_id="wf-rev-stopped",
                revision_generation=1,
                desired_state="stopped",
                observed_state="stopped",
            )
        )
        unit.workflow_runtime.add_workflow_runtime_revision(
            WorkflowRuntimeRevision(
                workflow_runtime_revision_id="wf-rev-stopped",
                workflow_runtime_id="wf-rt-stopped",
                generation=1,
                workflow_app_version_id="wf-ver-1",
                execution_policy_snapshot_object_key=None,
                expected_snapshot_fingerprint="c" * 64,
                state="active",
            )
        )
        unit.commit()
    finally:
        unit.close()

    unmapped_mode = {"active": False}

    def handle_invoke(runtime_id, request):
        assert runtime_id == "wf-rt-ready"
        assert request.input_bindings["prompts"] == {
            "text": "metal bolt",
            "media_type": "text/plain",
            "charset": "utf-8",
        }
        img_ref = request.input_bindings["image"]
        with Image.open(storage.resolve(img_ref["object_key"])) as im:
            width, height = im.size
        mask_key = f"projects/project-1/results/wf-mask-{len(stub_runtime.calls)}.png"
        storage.write_bytes(mask_key, _build_hollow_mask_png(width, height))
        if unmapped_mode["active"]:
            return {
                "regions": {
                    "items": [
                        {
                            "class_name": "unknown_part",
                            "bbox_xyxy": [2, 2, width - 2, height - 2],
                            "score": None,
                        }
                    ]
                }
            }
        return {
            "regions": {
                "items": [
                    {
                        "class_name": "metal bolt",
                        "score": None,
                        "polygon_xy": [[4, 4], [width - 5, 4], [width - 5, height - 5], [4, height - 5]],
                        "mask_image": {
                            "transport_kind": "storage",
                            "object_key": mask_key,
                            "media_type": "image/png",
                            "width": width,
                            "height": height,
                        },
                    }
                ]
            }
        }

    stub_runtime = _StubWorkflowRuntimeService(handle_invoke)
    client = TestClient(app)

    def token(name, scopes, project_id="project-1"):
        return build_bearer_headers(
            issue_test_user_token(
                factory, username=name, scopes=scopes, project_ids=(project_id,)
            )
        )

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="wf-auto-worker",
    )

    def work():
        QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
        assert worker.run_once()

    with client, ExitStack() as stack:
        runner = token(
            "wf-runner",
            ("annotations:read", "annotations:write", "annotations:run", "workflows:read"),
        )
        model_only_runner = token(
            "model-only",
            ("annotations:read", "annotations:run", "models:read"),
        )
        outsider = token(
            "outsider",
            ("annotations:read", "annotations:run", "workflows:read"),
            "project-2",
        )

        dispatcher = WorkflowAutoAnnotationGatewayDispatcher(
            queue_backend=queue,
            dataset_storage=storage,
            runtime_service=stub_runtime,
            service_id="wf-auto-test",
        )
        dispatcher.start()
        stack.callback(dispatcher.stop)

        content = BytesIO()
        with ZipFile(content, "w") as archive:
            for name in ("a", "b"):
                archive.writestr(f"{name}.png", _build_test_rgb_png(32, 32))
        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=runner,
            files={"file": ("images.zip", content.getvalue())},
        )
        assert batch.status_code == 201
        seg_job = client.post(
            "/api/v1/annotations/jobs",
            headers=runner,
            json={
                "request_id": "wf-seg-job",
                "project_id": "project-1",
                "name": "Workflow 分割测试",
                "source_kind": "image_batch",
                "image_batch_id": batch.json()["image_batch_id"],
                "task_type": "segmentation",
                "rules": {"categories": [{"id": 0, "name": "bolt"}]},
            },
        )
        assert seg_job.status_code == 202
        work()
        job_id = seg_job.json()["job_id"]
        job_path = f"/api/v1/annotations/jobs/{job_id}"
        samples = client.get(job_path + "/samples", headers=runner).json()["items"]

        # 权限检查：无 workflows:read 或非本项目均被拒绝。
        assert client.get(job_path + "/auto-label-workflow-sources", headers=model_only_runner).status_code == 403
        assert client.get(job_path + "/auto-label-workflow-sources", headers=outsider).status_code == 404

        sources_res = client.get(job_path + "/auto-label-workflow-sources", headers=runner)
        assert sources_res.status_code == 200
        source_map = {item["workflow_runtime_id"]: item for item in sources_res.json()["items"]}
        assert "wf-rt-point" not in source_map
        first = client.get(job_path + "/auto-label-workflow-sources?limit=1", headers=runner)
        assert first.json()["items"][0]["workflow_runtime_id"] == "wf-rt-ready"
        assert source_map["wf-rt-ready"]["ready"] is True
        assert source_map["wf-rt-ready"]["model_sessions"] == [
            {
                "loader_node_id": "load_locateanything",
                "model_family": "locateanything",
                "model_asset_id": "locateanything/default",
                "device": "cuda:0",
                "precision": "nf4",
                "quantization_mode": "nf4-full",
                "state": "ready",
                "capabilities": ["text-locate"],
            },
            {
                "loader_node_id": "load_sam3",
                "model_family": "sam3",
                "model_asset_id": "sam3/default",
                "device": "cuda:0",
                "precision": "fp16",
                "quantization_mode": None,
                "state": "ready",
                "capabilities": ["interactive"],
            },
        ]
        assert source_map["wf-rt-stopped"]["ready"] is False
        assert source_map["wf-rt-stopped"]["model_sessions"] == []

        ready_src = source_map["wf-rt-ready"]
        stopped_src = source_map["wf-rt-stopped"]

        # 未启动应用必须明确拒绝，不得自动唤醒。
        stopped_err = client.post(
            job_path + "/auto-label-runs",
            headers=runner,
            json={
                "source_kind": "workflow-app",
                "request_id": "wf-stopped-run",
                "workflow_runtime_id": stopped_src["workflow_runtime_id"],
                "source_revision": stopped_src["revision"],
                "write_strategy": "unannotated_only",
                "sample_ids": [samples[0]["id"]],
                "image_input": "image",
                "text_inputs": {"prompts": "metal bolt"},
                "output_binding": "regions",
                "category_field": "class_name",
                "category_mapping": {"metal bolt": 0},
                "expected_rules_revision": 1,
            },
        )
        assert stopped_err.status_code == 409

        # 无 workflows:read 权限不能发起 workflow-app 运行。
        base_payload = {
            "source_kind": "workflow-app",
            "workflow_runtime_id": ready_src["workflow_runtime_id"],
            "source_revision": ready_src["revision"],
            "write_strategy": "unannotated_only",
            "image_input": "image",
            "text_inputs": {"prompts": "metal bolt"},
            "output_binding": "regions",
            "category_field": "class_name",
            "category_mapping": {"metal bolt": 0},
            "score_threshold": None,
            "expected_rules_revision": 1,
        }
        assert client.post(
            job_path + "/auto-label-runs",
            headers=model_only_runner,
            json={**base_payload, "request_id": "wf-forbidden", "sample_ids": [samples[0]["id"]]},
        ).status_code == 403

        # 单张批量运行：直接将无损 RLE 掩膜写入样本草稿（annotation_source="auto"）。
        single_res = client.post(
            job_path + "/auto-label-runs",
            headers=runner,
            json={**base_payload, "request_id": "wf-single-1", "sample_ids": [samples[0]["id"]]},
        )
        assert single_res.status_code == 202, single_res.text
        work()
        single_id = single_res.json()["id"]
        single_detail = client.get(f"{job_path}/auto-label-runs/{single_id}", headers=runner).json()
        assert single_detail["state"] == "succeeded", single_detail
        assert single_detail["score_threshold"] is None
        assert single_detail["applied_samples"] == 1

        # 批量执行剩余样本：直接落稿且无损保存 RLE + polygons。
        batch_res = client.post(
            job_path + "/auto-label-runs",
            headers=runner,
            json={**base_payload, "request_id": "wf-batch-1", "sample_ids": []},
        )
        assert batch_res.status_code == 202, batch_res.text
        work()
        batch_id = batch_res.json()["id"]
        batch_detail = client.get(f"{job_path}/auto-label-runs/{batch_id}", headers=runner).json()
        assert batch_detail["state"] == "succeeded", batch_detail
        saved_sample = client.get(f"{job_path}/samples/{samples[0]['id']}", headers=runner).json()
        assert saved_sample["status"] == "annotated"
        assert saved_sample["annotation_source"] == "auto"
        assert saved_sample["draft"]["objects"][0]["rle"] is not None
        assert saved_sample["draft"]["objects"][0]["polygons"]

        # 未映射类别必须明确报错为样本失败，不静默建类。
        unmapped_mode["active"] = True
        bad_det_job = client.post(
            "/api/v1/annotations/jobs",
            headers=runner,
            json={
                "request_id": "wf-det-job",
                "project_id": "project-1",
                "name": "Workflow 未映射测试",
                "source_kind": "image_batch",
                "image_batch_id": batch.json()["image_batch_id"],
                "task_type": "detection",
                "rules": {"categories": [{"id": 0, "name": "bolt"}]},
            },
        ).json()["job_id"]
        work()
        det_samples = client.get(f"/api/v1/annotations/jobs/{bad_det_job}/samples", headers=runner).json()["items"]
        bad_run = client.post(
            f"/api/v1/annotations/jobs/{bad_det_job}/auto-label-runs",
            headers=runner,
            json={**base_payload, "request_id": "wf-unmapped-run", "sample_ids": [det_samples[0]["id"]]},
        )
        assert bad_run.status_code == 202
        work()
        bad_detail = client.get(
            f"/api/v1/annotations/jobs/{bad_det_job}/auto-label-runs/{bad_run.json()['id']}",
            headers=runner,
        ).json()
        assert bad_detail["state"] == "failed"

        # 模拟运行版本代次变化后，重试旧运行必须被拒绝（409）。
        from backend.service.infrastructure.persistence.workflow_runtime_orm import (
            WorkflowAppRuntimeRecord,
        )

        with factory.create_session() as session:
            record = session.get(WorkflowAppRuntimeRecord, "wf-rt-ready")
            assert record is not None
            record.revision_generation = 2
            session.commit()
        stale_retry = client.post(
            f"/api/v1/annotations/jobs/{bad_det_job}/auto-label-runs/{bad_run.json()['id']}/retry",
            headers=runner,
            json={"request_id": "wf-stale-retry", "scope": "failed"},
        )
        assert stale_retry.status_code == 409


def test_encode_workflow_text_input_binding_covers_supported_payload_types() -> None:
    """验证表单文本按 Workflow 契约类型封装，且对已封装字典保持幂等。"""
    from backend.service.application.auto_annotation_workflows import (
        encode_workflow_text_input_binding,
    )

    assert encode_workflow_text_input_binding("metal part, circle", "text.v1") == {
        "text": "metal part, circle",
        "media_type": "text/plain",
        "charset": "utf-8",
    }
    assert encode_workflow_text_input_binding("metal part", "value.v1") == {
        "value": "metal part"
    }
    assert encode_workflow_text_input_binding("metal part, circle", "text-prompts.v1") == {
        "items": [
            {"prompt_id": "prompt-1", "text": "metal part", "display_name": "metal part"},
            {"prompt_id": "prompt-2", "text": "circle", "display_name": "circle"},
        ]
    }
    already_wrapped = {"text": "kept", "media_type": "text/plain", "charset": "utf-8"}
    assert encode_workflow_text_input_binding(already_wrapped, "text.v1") is already_wrapped


def test_workflow_auto_annotation_client_propagates_error_code_and_timeout(tmp_path) -> None:
    """验证 QueueBackedWorkflowAutoAnnotationClient 透传业务错误码及超时状态而不触发 TypeError。"""
    import pytest

    from backend.service.application.auto_annotation_workflows import (
        WORKFLOW_AUTO_ANNOTATION_QUEUE_PREFIX,
        QueueBackedWorkflowAutoAnnotationClient,
    )
    from backend.service.application.errors import ServiceError

    _, storage, queue = create_test_runtime(tmp_path, database_name="wf-client-err.db")
    client = QueueBackedWorkflowAutoAnnotationClient(
        queue_backend=queue,
        dataset_storage=storage,
        request_timeout_seconds=0.05,
        response_poll_interval_seconds=0.01,
    )

    # 1. 超时分支：应返回 504 ServiceError(code="workflow_auto_annotation_timeout")
    with pytest.raises(ServiceError) as timeout_exc:
        client.execute_workflow(
            workflow_runtime_id="wf-rt-1",
            project_id="project-1",
            input_bindings={},
            image_input_binding="image",
            image_key="dummy.png",
            image_width=32,
            image_height=32,
            output_binding="regions",
            expected_app_version_id=None,
            expected_runtime_generation=None,
            created_by="tester",
            owner_id="svc-timeout",
        )
    assert timeout_exc.value.code == "workflow_auto_annotation_timeout"
    assert timeout_exc.value.status_code == 504

    # 2. 下游 409/busy 错误透传：应保留 workflow_runtime_busy 以支持 worker 重试
    req_msg = queue.claim_next(
        queue_name=f"{WORKFLOW_AUTO_ANNOTATION_QUEUE_PREFIX}-svc-busy",
        worker_id="fake-dispatcher",
    )
    if req_msg is not None:
        queue.complete(req_msg, metadata={})

    client_busy = QueueBackedWorkflowAutoAnnotationClient(
        queue_backend=queue,
        dataset_storage=storage,
        request_timeout_seconds=2.0,
        response_poll_interval_seconds=0.01,
    )
    from threading import Thread

    def respond_busy() -> None:
        from time import sleep

        for _ in range(100):
            msg = queue.claim_next(
                queue_name=f"{WORKFLOW_AUTO_ANNOTATION_QUEUE_PREFIX}-svc-busy",
                worker_id="fake-dispatcher",
            )
            if msg is not None:
                queue.enqueue(
                    queue_name=str(msg.payload["response_queue_name"]),
                    payload={
                        "request_id": msg.payload["request_id"],
                        "ok": False,
                        "error": {
                            "error_code": "workflow_runtime_busy",
                            "error_message": "Workflow runtime 繁忙",
                            "status_code": 409,
                        },
                    },
                )
                queue.complete(msg, metadata={})
                return
            sleep(0.01)

    responder = Thread(target=respond_busy, daemon=True)
    responder.start()
    with pytest.raises(ServiceError) as busy_exc:
        client_busy.execute_workflow(
            workflow_runtime_id="wf-rt-1",
            project_id="project-1",
            input_bindings={},
            image_input_binding="image",
            image_key="dummy.png",
            image_width=32,
            image_height=32,
            output_binding="regions",
            expected_app_version_id=None,
            expected_runtime_generation=None,
            created_by="tester",
            owner_id="svc-busy",
        )
    responder.join(timeout=2.0)
    assert busy_exc.value.code == "workflow_runtime_busy"
    assert busy_exc.value.status_code == 409
