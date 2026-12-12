"""阶段 6D 测试：关键帧 + SAM3 跨帧掩膜传播到连续视频帧待审候选。"""

import json
from io import BytesIO
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.service.api.error_handlers import register_exception_handlers
from backend.service.api.rest.v1.routes.annotations import router as annotations_router
from backend.service.api.rest.v1.routes import auto_annotations as auto_annotation_routes
from backend.service.api.rest.v1.routes.auto_annotations import (
    router as auto_annotations_router,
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


class _StubPropagationRuntimeService:
    """模拟主服务侧 WorkflowRuntimeService，记录跨帧传播入参与调用次数。"""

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
                workflow_run_id=f"wf-prop-run-{len(self.calls)}",
                workflow_runtime_id=workflow_runtime_id,
                project_id="project-1",
                application_id="app-video-prop",
                state="succeeded",
                outputs=raw_outputs,
            ),
            raw_outputs=raw_outputs,
        )


def _solid_rgb_png(width: int = 32, height: int = 32) -> bytes:
    img = Image.new("RGB", (width, height), (80, 110, 140))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _filled_mask_png(width: int, height: int, box: tuple[int, int, int, int]) -> bytes:
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    draw.rectangle(list(box), fill=255)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _seed_contracts(storage) -> tuple[str, str]:
    propagation_key = "workflows/projects/project-1/app-video-prop/contract-v1.json"
    interactive_key = "workflows/projects/project-1/app-interactive/contract-v1.json"
    storage.write_bytes(
        propagation_key,
        json.dumps(
            {
                "format_id": "amvision.workflow-app-contract.v1",
                "application_id": "app-video-prop",
                "inputs": [
                    {
                        "binding_id": "frames",
                        "display_name": "视频帧窗口",
                        "binding_kind": "frame_window",
                        "payload_type_id": "frame-window.v1",
                        "required": True,
                    },
                    {
                        "binding_id": "prompts",
                        "display_name": "关键帧目标提示",
                        "binding_kind": "prompt",
                        "payload_type_id": "prompt-regions.v1",
                        "required": True,
                    },
                ],
                "outputs": [
                    {
                        "binding_id": "tracks",
                        "display_name": "跨帧追踪掩膜",
                        "payload_type_id": "tracks.v1",
                    }
                ],
            }
        ).encode("utf-8"),
    )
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
    return propagation_key, interactive_key


def _seed_runtimes(factory, propagation_key: str, interactive_key: str) -> None:
    unit = SqlAlchemyUnitOfWork(factory.create_session())
    try:
        specs = (
            (
                "app-video-prop",
                "wf-ver-prop",
                propagation_key,
                "wf-rev-prop",
                "wf-rt-prop",
                "SAM3 视频跨帧传播",
                "running",
                "worker-epoch-prop",
            ),
            (
                "app-video-prop-stopped",
                "wf-ver-prop-stopped",
                propagation_key,
                "wf-rev-prop-stopped",
                "wf-rt-prop-stopped",
                "SAM3 视频传播（未启动）",
                "stopped",
                None,
            ),
            (
                "app-interactive",
                "wf-ver-inter",
                interactive_key,
                "wf-rev-inter",
                "wf-rt-inter",
                "SAM3 单图交互辅助",
                "running",
                "worker-epoch-inter",
            ),
        )
        for app_id, ver_id, contract_key, rev_id, rt_id, name, state, epoch in specs:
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


def test_stage6d_propagation_sources_and_keyframe_mask_propagation(tmp_path, monkeypatch):
    """验证 propagation-sources 过滤、forward/backward 跨帧传播持久化及严格前置校验。"""
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="video-prop-6d.db"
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

    propagation_key, interactive_key = _seed_contracts(storage)
    _seed_runtimes(factory, propagation_key, interactive_key)

    recorded_windows: list[list[str]] = []

    def handle_propagate_invoke(_runtime_id, invoke_req):
        frames_payload = invoke_req.input_bindings["frames"]
        prompts_payload = invoke_req.input_bindings["prompts"]
        frame_items = frames_payload["items"]
        recorded_windows.append([item["image"]["object_key"] for item in frame_items])
        assert frame_items[0]["image"]["object_key"] == prompts_payload["source_image"]["object_key"]
        seed_prompt = prompts_payload["items"][0]

        items = []
        for idx in range(1, len(frame_items)):
            offset = idx * 2
            box = (4 + offset, 4 + offset, 18 + offset, 18 + offset)
            mask_receipt = storage.write_immutable_object(
                object_prefix=f"workflows/runtime-outputs/test-prop-f{idx}",
                content=_filled_mask_png(32, 32, box),
                media_type="image/png",
                extension="png",
            )
            items.append(
                {
                    "track_id": "trk-1",
                    "prompt_id": seed_prompt["prompt_id"],
                    "frame_index": idx,
                    "class_id": seed_prompt["class_id"],
                    "class_name": seed_prompt["display_name"],
                    "score": 0.92 - idx * 0.05,
                    "bbox_xyxy": list(box),
                    "mask_image": {
                        "transport_kind": "storage",
                        "object_key": mask_receipt.metadata.object_key,
                        "media_type": "image/png",
                    },
                }
            )
        return {
            "tracks": {"items": items},
            "summary": {"frame_count": len(frame_items), "track_count": len(items)},
        }

    stub_runtime = _StubPropagationRuntimeService(handle_propagate_invoke)
    app.state.workflow_runtime_service = stub_runtime

    headers = build_bearer_headers(
        issue_test_user_token(
            factory,
            username="prop-editor",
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
        archive.writestr("frame_001.png", _solid_rgb_png(32, 32))
        archive.writestr("frame_002.png", _solid_rgb_png(32, 32))
        archive.writestr("frame_003.png", _solid_rgb_png(32, 32))
        archive.writestr("frame_004.png", _solid_rgb_png(32, 32))
        archive.writestr("frame_005_diff.png", _solid_rgb_png(48, 48))

    worker = DatasetWorkspaceQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        worker_id="prop-prepare-worker",
    )

    client = TestClient(app)
    with client:
        batch = client.post(
            "/api/v1/annotations/image-batches?project_id=project-1",
            headers=headers,
            files={"file": ("frames.zip", archive_buf.getvalue())},
        )
        assert batch.status_code == 201
        job = client.post(
            "/api/v1/annotations/jobs",
            headers=headers,
            json={
                "request_id": "create-prop-seg",
                "project_id": "project-1",
                "name": "视频帧分割传播",
                "task_type": "segmentation",
                "source_kind": "image_batch",
                "image_batch_id": batch.json()["image_batch_id"],
                "rules": {"categories": [{"id": 0, "name": "焊缝"}]},
            },
        ).json()
        job_id = job["job_id"]

        QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
        assert worker.run_once()

        # 停用时即使项目有运行中的传播实例，也不对标注页提供来源。
        disabled_sources = client.get(
            f"/api/v1/annotations/jobs/{job_id}/propagation-sources", headers=headers
        )
        assert disabled_sources.status_code == 200
        assert disabled_sources.json() == {"items": []}
        monkeypatch.setattr(auto_annotation_routes, "ANNOTATION_VIDEO_PROPAGATION_ENABLED", True)

        # 保留对停用前传播链路的回归验证。
        src_res = client.get(
            f"/api/v1/annotations/jobs/{job_id}/propagation-sources", headers=headers
        )
        assert src_res.status_code == 200
        sources = src_res.json()["items"]
        assert {item["workflow_runtime_id"] for item in sources} == {
            "wf-rt-prop",
            "wf-rt-prop-stopped",
        }
        ready_src = next(item for item in sources if item["workflow_runtime_id"] == "wf-rt-prop")
        stopped_src = next(
            item for item in sources if item["workflow_runtime_id"] == "wf-rt-prop-stopped"
        )
        assert ready_src["ready"] is True
        assert stopped_src["ready"] is False

        samples = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples", headers=headers
        ).json()["items"]
        samples_by_name = {item["file_name"]: item for item in samples}
        f1 = samples_by_name["frame_001.png"]
        f2 = samples_by_name["frame_002.png"]
        f3 = samples_by_name["frame_003.png"]
        f4 = samples_by_name["frame_004.png"]

        # 2. 关键帧无人工对象时拒绝传播
        empty_err = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f2['id']}/propagate",
            headers=headers,
            json={
                "request_id": "prop-empty-keyframe",
                "workflow_runtime_id": "wf-rt-prop",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_rules_revision": 1,
                "frame_input": "frames",
                "prompt_input": "prompts",
                "output_binding": "tracks",
                "direction": "forward",
                "window_size": 3,
            },
        )
        assert empty_err.status_code == 400

        # 为 frame_002（多边形种子）与 frame_004（边框种子）保存人工标注
        save_f2 = client.put(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f2['id']}/draft",
            headers=headers,
            json={
                "expected_revision": f2["revision"],
                "expected_rules_revision": 1,
                "draft": {
                    "disposition": "normal",
                    "reason": "",
                    "objects": [
                        {
                            "id": "seed-poly-2",
                            "category_id": 0,
                            "bbox": [4, 4, 14, 14],
                            "polygons": [[4, 4, 18, 4, 18, 18, 4, 18]],
                            "rle": None,
                            "keypoints": [],
                            "rotation": 0,
                        }
                    ],
                },
            },
        )
        assert save_f2.status_code == 200
        f2_rev_after_save = save_f2.json()["revision"]

        # 3. A14 硬门禁：未启动应用返回 409 且绝不触发推理
        stopped_err = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f2['id']}/propagate",
            headers=headers,
            json={
                "request_id": "prop-stopped-rt",
                "workflow_runtime_id": "wf-rt-prop-stopped",
                "expected_source_revision": stopped_src["revision"],
                "expected_worker_epoch": stopped_src["worker_epoch"],
                "expected_rules_revision": 1,
                "frame_input": "frames",
                "prompt_input": "prompts",
                "output_binding": "tracks",
                "direction": "forward",
                "window_size": 3,
            },
        )
        assert stopped_err.status_code == 409
        assert len(stub_runtime.calls) == 0

        # 4. 正向传播：frame_002 -> frame_003, frame_004（直接写回目标帧并记录可撤销批次）
        fwd_path = f"/api/v1/annotations/jobs/{job_id}/samples/{f2['id']}/propagate"
        fwd_request = {
            "request_id": "prop-fwd-1",
            "workflow_runtime_id": "wf-rt-prop",
            "expected_source_revision": ready_src["revision"],
            "expected_worker_epoch": ready_src["worker_epoch"],
            "expected_rules_revision": 1,
            "frame_input": "frames",
            "prompt_input": "prompts",
            "output_binding": "tracks",
            "direction": "forward",
            "window_size": 3,
        }
        with monkeypatch.context() as paused:
            paused.setattr(auto_annotation_routes, "ANNOTATION_VIDEO_PROPAGATION_ENABLED", False)
            disabled = client.post(fwd_path, headers=headers, json=fwd_request)
            assert disabled.status_code == 409
            assert disabled.json()["error"]["code"] == "annotation_video_propagation_disabled"
            assert not stub_runtime.calls
            unchanged = client.get(f"/api/v1/annotations/jobs/{job_id}/samples/{f3['id']}", headers=headers).json()
            assert unchanged["revision"] == f3["revision"]

        fwd_res = client.post(fwd_path, headers=headers, json=fwd_request)
        assert fwd_res.status_code == 200, fwd_res.text
        fwd_body = fwd_res.json()
        assert fwd_body["direction"] == "forward"
        assert fwd_body["window_size"] == 3
        assert fwd_body["propagated_frames"] == 2
        assert fwd_body["applied_frames"] == 2
        assert fwd_body["object_count"] == 2
        assert fwd_body["run_id"]
        assert stub_runtime.calls[0][1].input_bindings["prompts"]["items"][0]["prompt_kind"] == "polygon"

        # 确认目标帧收到带 mask_rle 的直接写入结果（annotation_source="interactive"），且关键帧未改变
        f2_latest = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f2['id']}", headers=headers
        ).json()
        f3_latest = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f3['id']}", headers=headers
        ).json()
        assert f2_latest["revision"] == f2_rev_after_save
        assert f3_latest["status"] == "annotated"
        assert f3_latest["annotation_source"] == "interactive"
        assert len(f3_latest["draft"]["objects"]) == 1
        written_obj = f3_latest["draft"]["objects"][0]
        assert written_obj["rle"] is not None
        assert written_obj["rle"]["size"] == [32, 32]
        assert sum(written_obj["rle"]["counts"]) == 32 * 32

        # 支持按 run_id 整批撤销刚传播的目标帧结果
        undo_prop = client.post(
            f"/api/v1/annotations/jobs/{job_id}/auto-label-runs/{fwd_body['run_id']}/undo",
            headers=headers,
            json={"request_id": "undo-fwd-prop"},
        )
        assert undo_prop.status_code == 200, undo_prop.text
        assert undo_prop.json()["reverted_samples"] == 2
        f3_reverted = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f3['id']}", headers=headers
        ).json()
        assert f3_reverted["status"] == "unannotated"
        assert f3_reverted["draft"]["objects"] == []

        # 5. 反向传播：frame_004 -> frame_003, frame_002（多边形提示）
        f4_cur = client.get(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f4['id']}", headers=headers
        ).json()
        save_f4 = client.put(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f4['id']}/draft",
            headers=headers,
            json={
                "expected_revision": f4_cur["revision"],
                "expected_rules_revision": 1,
                "draft": {
                    "disposition": "normal",
                    "reason": "",
                    "objects": [
                        {
                            "id": "seed-poly-4",
                            "category_id": 0,
                            "bbox": [6, 6, 12, 12],
                            "polygons": [[6, 6, 18, 6, 18, 18, 6, 18]],
                            "rle": None,
                            "keypoints": [],
                            "rotation": 0,
                        }
                    ],
                },
            },
        )
        assert save_f4.status_code == 200
        bwd_res = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f4['id']}/propagate",
            headers=headers,
            json={
                "request_id": "prop-bwd-1",
                "workflow_runtime_id": "wf-rt-prop",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_rules_revision": 1,
                "frame_input": "frames",
                "prompt_input": "prompts",
                "output_binding": "tracks",
                "direction": "backward",
                "window_size": 3,
            },
        )
        assert bwd_res.status_code == 200
        assert bwd_res.json()["propagated_frames"] == 2
        assert stub_runtime.calls[1][1].input_bindings["frames"]["items"][0]["frame_index"] == 0

        # 6. 目标检测作业：验证纯 bbox 提示编码为 prompt_kind == "box" 并写入检测候选
        det_job = client.post(
            "/api/v1/annotations/jobs",
            headers=headers,
            json={
                "request_id": "create-prop-det",
                "project_id": "project-1",
                "name": "视频帧检测传播",
                "task_type": "detection",
                "source_kind": "image_batch",
                "image_batch_id": batch.json()["image_batch_id"],
                "rules": {"categories": [{"id": 0, "name": "焊缝"}]},
            },
        ).json()
        det_job_id = det_job["job_id"]
        QueueOutboxDispatcher(session_factory=factory, queue_backend=queue).dispatch_once()
        assert worker.run_once()
        det_samples = {
            item["file_name"]: item
            for item in client.get(
                f"/api/v1/annotations/jobs/{det_job_id}/samples", headers=headers
            ).json()["items"]
        }
        det_f2 = det_samples["frame_002.png"]
        save_det_f2 = client.put(
            f"/api/v1/annotations/jobs/{det_job_id}/samples/{det_f2['id']}/draft",
            headers=headers,
            json={
                "expected_revision": det_f2["revision"],
                "expected_rules_revision": 1,
                "draft": {
                    "disposition": "normal",
                    "reason": "",
                    "objects": [
                        {
                            "id": "seed-box-2",
                            "category_id": 0,
                            "bbox": [6, 6, 12, 12],
                            "polygons": [],
                            "rle": None,
                            "keypoints": [],
                            "rotation": 0,
                        }
                    ],
                },
            },
        )
        assert save_det_f2.status_code == 200
        det_fwd = client.post(
            f"/api/v1/annotations/jobs/{det_job_id}/samples/{det_f2['id']}/propagate",
            headers=headers,
            json={
                "request_id": "prop-det-fwd-1",
                "workflow_runtime_id": "wf-rt-prop",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_rules_revision": 1,
                "frame_input": "frames",
                "prompt_input": "prompts",
                "output_binding": "tracks",
                "direction": "forward",
                "window_size": 3,
            },
        )
        assert det_fwd.status_code == 200
        assert stub_runtime.calls[2][1].input_bindings["prompts"]["items"][0]["prompt_kind"] == "box"

        # 7. 边界校验：首帧向前传播（不足 2 帧）与跨分辨率传播均返回 400
        save_f1 = client.put(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f1['id']}/draft",
            headers=headers,
            json={
                "expected_revision": f1["revision"],
                "expected_rules_revision": 1,
                "draft": {
                    "disposition": "normal",
                    "reason": "",
                    "objects": [
                        {
                            "id": "seed-poly-1",
                            "category_id": 0,
                            "bbox": [2, 2, 10, 10],
                            "polygons": [[2, 2, 12, 2, 12, 12, 2, 12]],
                            "rle": None,
                            "keypoints": [],
                            "rotation": 0,
                        }
                    ],
                },
            },
        )
        assert save_f1.status_code == 200
        short_err = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f1['id']}/propagate",
            headers=headers,
            json={
                "request_id": "prop-short",
                "workflow_runtime_id": "wf-rt-prop",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_rules_revision": 1,
                "frame_input": "frames",
                "prompt_input": "prompts",
                "output_binding": "tracks",
                "direction": "backward",
                "window_size": 4,
            },
        )
        assert short_err.status_code == 400

        mismatch_err = client.post(
            f"/api/v1/annotations/jobs/{job_id}/samples/{f4['id']}/propagate",
            headers=headers,
            json={
                "request_id": "prop-mismatch",
                "workflow_runtime_id": "wf-rt-prop",
                "expected_source_revision": ready_src["revision"],
                "expected_worker_epoch": ready_src["worker_epoch"],
                "expected_rules_revision": 1,
                "frame_input": "frames",
                "prompt_input": "prompts",
                "output_binding": "tracks",
                "direction": "forward",
                "window_size": 2,
            },
        )
        assert mismatch_err.status_code == 400
