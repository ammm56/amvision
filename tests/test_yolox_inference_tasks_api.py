"""YOLOX 推理任务 API 行为测试。"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from threading import Event

from anyio import CapacityLimiter
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import backend.service.application.models.inference.detection_inference_task_service as detection_inference_task_service_module
from backend.service.api.rest.v1.routes.task_inference.requests import run_direct_inference
from backend.service.application.tasks.task_service import SqlAlchemyTaskService
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.object_store.object_key_layout import (
    build_public_project_file_id,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueBackend
from backend.workers.inference.detection_inference_queue_worker import (
    DetectionInferenceQueueWorker,
)
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend
from tests.api_test_support import (
    build_test_headers,
    build_valid_test_png_bytes,
    dispatch_queue_outbox,
)
from tests.yolox_test_support import (
    create_yolox_api_test_context,
    seed_yolox_model_version,
)

_VALID_TEST_IMAGE_BASE64 = base64.b64encode(build_valid_test_png_bytes()).decode(
    "ascii"
)
_PROJECT_INFERENCE_INPUT_URI = "projects/project-1/inputs/inference/inference-image.jpg"


def test_sync_inference_work_preserves_one_worker_and_leaves_event_loop_responsive() -> None:
    """第一个同步请求阻塞时，事件循环可继续调度，第二个请求等待限流器。"""

    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        app = FastAPI()
        app.state.direct_inference_limiter = CapacityLimiter(1)
        request = Request({"type": "http", "app": app})
        first_entered = asyncio.Event()
        release_first = Event()
        second_entered = Event()

        def first() -> str:
            loop.call_soon_threadsafe(first_entered.set)
            assert release_first.wait(5)
            return "first"

        def second() -> str:
            second_entered.set()
            return "second"

        first_task = asyncio.create_task(run_direct_inference(request, first))
        second_task = None
        try:
            await asyncio.wait_for(first_entered.wait(), timeout=5)
            second_task = asyncio.create_task(run_direct_inference(request, second))
            async with asyncio.timeout(2):
                while app.state.direct_inference_limiter.statistics().tasks_waiting == 0:
                    assert not second_entered.is_set()
                    await asyncio.sleep(0.001)
            assert not second_entered.is_set()
        finally:
            release_first.set()
            await first_task
            if second_task is not None:
                assert await second_task == "second"

    asyncio.run(exercise())


def test_create_yolox_inference_task_and_read_result_after_worker(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证正式推理任务可以创建、执行，并返回 detail 与 result。"""

    client, session_factory, dataset_storage, queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    dataset_storage.write_bytes(_PROJECT_INFERENCE_INPUT_URI, build_valid_test_png_bytes())
    worker = DetectionInferenceQueueWorker(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=TaskAttemptClaimingQueueBackend(
            queue_backend=queue_backend,
            session_factory=session_factory,
        ),
        async_inference_queue_backend=queue_backend,
        worker_id="test-detection-inference-worker",
    )

    def fake_run(**_kwargs):
        return detection_inference_task_service_module.DetectionInferenceExecutionResult(
            instance_id="deployment-instance-test:instance-0",
            detections=(
                {
                    "bbox_xyxy": [12.0, 12.0, 40.0, 40.0],
                    "score": 0.93,
                    "class_id": 0,
                    "class_name": "bolt",
                },
            ),
            latency_ms=8.5,
            image_width=64,
            image_height=64,
            preview_image_bytes=b"preview-jpg",
            runtime_session_info={
                "backend_name": "pytorch",
                "model_uri": "projects/project-1/models/deployment-source-1/artifacts/checkpoints/best_ckpt.pth",
                "device_name": "cpu",
                "input_spec": {
                    "name": "images",
                    "shape": [1, 3, 64, 64],
                    "dtype": "float32",
                },
                "output_spec": {
                    "name": "detections",
                    "shape": [-1, 7],
                    "dtype": "float32",
                },
                "metadata": {"model_version_id": model_version_id},
            },
        )

    monkeypatch.setattr(
        detection_inference_task_service_module,
        "run_detection_inference_task",
        fake_run,
    )

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "runtime_backend": "pytorch",
                    "device_name": "cpu",
                    "display_name": "yolox inference deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_model_headers(),
            )
            assert async_start_response.status_code == 200

            create_response = client.post(
                "/api/v1/models/detection/inference-tasks",
                headers=_build_inference_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "deployment_instance_id": deployment_instance_id,
                    "input_uri": _PROJECT_INFERENCE_INPUT_URI,
                    "score_threshold": 0.2,
                    "save_result_image": True,
                },
            )
            assert create_response.status_code == 202
            submission = create_response.json()
            task_id = submission["task_id"]
            assert submission["input_source_kind"] == "input_uri"

            task_detail = SqlAlchemyTaskService(session_factory).get_task(
                task_id, include_events=False
            )
            runtime_target_snapshot = task_detail.task.task_spec.get(
                "runtime_target_snapshot"
            )
            assert isinstance(runtime_target_snapshot, dict)
            assert runtime_target_snapshot["model_version_id"] == model_version_id

            def fail_if_resolve_inference_target(*_args, **_kwargs):
                raise AssertionError(
                    "worker 不应在执行阶段重新解析 deployment runtime target"
                )

            monkeypatch.setattr(
                detection_inference_task_service_module.SqlAlchemyDetectionDeploymentService,
                "resolve_inference_target",
                fail_if_resolve_inference_target,
            )

            pending_result_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}/result",
                headers=_build_task_headers(),
            )
            assert pending_result_response.status_code == 200
            assert pending_result_response.json()["file_status"] == "pending"

            assert _dispatch_and_run_once(
                session_factory=session_factory,
                queue_backend=queue_backend,
                worker=worker,
            ) is True

            detail_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}",
                headers=_build_task_headers(),
            )
            assert detail_response.status_code == 200
            detail_payload = detail_response.json()
            assert detail_payload["state"] == "succeeded"
            assert detail_payload["deployment_instance_id"] == deployment_instance_id
            assert (
                detail_payload["instance_id"] == "deployment-instance-test:instance-0"
            )
            assert detail_payload["detection_count"] == 1
            assert detail_payload["latency_ms"] == 8.5

            result_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}/result",
                headers=_build_task_headers(),
            )
            assert result_response.status_code == 200
            result_payload = result_response.json()
            assert result_payload["file_status"] == "ready"
            assert (
                result_payload["payload"]["instance_id"]
                == "deployment-instance-test:instance-0"
            )
            assert result_payload["payload"]["detections"][0]["class_name"] == "bolt"
            assert result_payload["payload"]["input_source_kind"] == "input_uri"
            assert result_payload["payload"]["preview_image_uri"].endswith(
                "preview.jpg"
            )

        task_detail = SqlAlchemyTaskService(session_factory).get_task(
            task_id, include_events=True
        )
        assert any(
            event.message == "detection inference started"
            for event in task_detail.events
        )
        assert any(
            event.message == "detection inference completed"
            for event in task_detail.events
        )
    finally:
        session_factory.engine.dispose()


def test_create_yolox_inference_task_accepts_public_project_file_id(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证正式推理任务可以直接消费 Project 公开文件 id。"""

    client, session_factory, dataset_storage, queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    input_object_key = "projects/project-1/inputs/inference/input-file-id.jpg"
    dataset_storage.write_bytes(input_object_key, build_valid_test_png_bytes())
    input_file_id = build_public_project_file_id(
        project_id="project-1",
        object_key=input_object_key,
    )
    worker = DetectionInferenceQueueWorker(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        worker_id="test-detection-inference-file-id-worker",
    )

    def fake_run(**_kwargs):
        return detection_inference_task_service_module.DetectionInferenceExecutionResult(
            instance_id="deployment-instance-test:instance-0",
            detections=(),
            latency_ms=7.5,
            image_width=64,
            image_height=64,
            preview_image_bytes=None,
            runtime_session_info={
                "backend_name": "pytorch",
                "model_uri": "projects/project-1/models/deployment-source-1/artifacts/checkpoints/best_ckpt.pth",
                "device_name": "cpu",
                "input_spec": {
                    "name": "images",
                    "shape": [1, 3, 64, 64],
                    "dtype": "float32",
                },
                "output_spec": {
                    "name": "detections",
                    "shape": [-1, 7],
                    "dtype": "float32",
                },
                "metadata": {"model_version_id": model_version_id},
            },
        )

    monkeypatch.setattr(
        detection_inference_task_service_module,
        "run_detection_inference_task",
        fake_run,
    )

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "runtime_backend": "pytorch",
                    "device_name": "cpu",
                    "display_name": "yolox inference file id deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_model_headers(),
            )
            assert async_start_response.status_code == 200

            create_response = client.post(
                "/api/v1/models/detection/inference-tasks",
                headers=_build_inference_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "deployment_instance_id": deployment_instance_id,
                    "input_file_id": input_file_id,
                },
            )
            assert create_response.status_code == 202
            submission = create_response.json()
            task_id = submission["task_id"]
            assert submission["input_source_kind"] == "input_file_id"
            assert submission["input_uri"] == input_object_key

            task_detail = SqlAlchemyTaskService(session_factory).get_task(
                task_id, include_events=False
            )
            assert task_detail.task.task_spec["input_file_id"] == input_file_id
            assert task_detail.task.task_spec["input_uri"] == input_object_key

            assert _dispatch_and_run_once(
                session_factory=session_factory,
                queue_backend=queue_backend,
                worker=worker,
            ) is True

            result_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}/result",
                headers=_build_task_headers(),
            )

        assert result_response.status_code == 200
        payload = result_response.json()["payload"]
        assert payload["input_source_kind"] == "input_file_id"
        assert payload["input_file_id"] == input_file_id
        assert payload["input_uri"] == input_object_key
    finally:
        session_factory.engine.dispose()


def test_async_inference_task_accepts_base64_input(
    tmp_path: Path,
) -> None:
    """验证正式推理任务支持 image_base64 输入，并走 async runtime pool。"""

    client, session_factory, dataset_storage, queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    async_supervisor = client.app.state.detection_async_deployment_process_supervisor
    worker = DetectionInferenceQueueWorker(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        worker_id="test-detection-inference-base64-worker",
    )

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "yolox inference base64 deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_model_headers(),
            )
            assert async_start_response.status_code == 200

            create_response = client.post(
                "/api/v1/models/detection/inference-tasks",
                headers=_build_inference_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "deployment_instance_id": deployment_instance_id,
                    "image_base64": _VALID_TEST_IMAGE_BASE64,
                },
            )
            assert create_response.status_code == 202
            submission = create_response.json()
            task_id = submission["task_id"]
            assert submission["input_source_kind"] == "image_base64"
            assert submission["input_uri"].startswith("runtime/inputs/inference/")

            assert _dispatch_and_run_once(
                session_factory=session_factory,
                queue_backend=queue_backend,
                worker=worker,
            ) is True

            result_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}/result",
                headers=_build_task_headers(),
            )

        assert result_response.status_code == 200
        payload = result_response.json()["payload"]
        assert payload["input_source_kind"] == "image_base64"
        assert payload["input_uri"].startswith("runtime/inputs/inference/")
        assert async_supervisor.inference_requests[-1].input_uri == payload["input_uri"]
        assert async_supervisor.inference_requests[-1].input_image_bytes is None
    finally:
        session_factory.engine.dispose()


def test_async_inference_task_memory_transport_uses_temporary_storage_reference(
    tmp_path: Path,
) -> None:
    """验证异步任务只在持久队列传临时图片引用，并在完成后清理。"""

    client, session_factory, dataset_storage, queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    async_supervisor = client.app.state.detection_async_deployment_process_supervisor
    worker = DetectionInferenceQueueWorker(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        worker_id="test-detection-inference-memory-base64-worker",
    )
    runtime_input_dir = dataset_storage.root_dir / "runtime" / "inputs" / "inference"

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "yolox inference memory base64 deployment",
                    "runtime_configuration": {
                        "execution": {
                            "instance_count": 1,
                            "isolation_level": "session",
                            "overflow_policy": "reject",
                            "performance_goal": "latency",
                        },
                        "lifecycle": {
                            "keep_warm_enabled": True,
                            "keep_warm_interval_seconds": 0.1,
                        },
                        "backend_options": {"kind": "default"},
                    },
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_model_headers(),
            )
            assert async_start_response.status_code == 200

            create_response = client.post(
                "/api/v1/models/detection/inference-tasks",
                headers=_build_inference_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "deployment_instance_id": deployment_instance_id,
                    "image_base64": _VALID_TEST_IMAGE_BASE64,
                    "input_transport_mode": "memory",
                    "return_preview_image_base64": True,
                },
            )
            assert create_response.status_code == 202
            submission = create_response.json()
            task_id = submission["task_id"]
            assert submission["input_source_kind"] == "image_base64"
            assert submission["input_uri"].startswith("memory://")

            task_detail = SqlAlchemyTaskService(session_factory).get_task(
                task_id, include_events=False
            )
            assert task_detail.task.task_spec["input_transport_mode"] == "memory"
            assert (
                task_detail.task.task_spec["async_inference_owner_id"]
                == client.app.state.detection_async_inference_service_id
            )
            runtime_configuration = task_detail.task.task_spec["runtime_configuration"]
            assert runtime_configuration["lifecycle"]["keep_warm_enabled"] is True
            assert (
                runtime_configuration["lifecycle"]["keep_warm_interval_seconds"] == 0.1
            )
            restored_process_config = detection_inference_task_service_module.SqlAlchemyDetectionInferenceTaskService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            )._build_process_config_from_task_record(
                task_record=task_detail.task,
                dataset_storage=dataset_storage,
            )
            assert (
                restored_process_config.runtime_configuration.lifecycle.keep_warm_enabled
                is True
            )
            assert (
                restored_process_config.runtime_configuration.lifecycle.keep_warm_interval_seconds
                == 0.1
            )
            normalized_input = task_detail.task.task_spec.get("normalized_input")
            assert isinstance(normalized_input, dict)
            assert normalized_input["input_transport_mode"] == "memory"
            assert normalized_input["input_uri"].startswith("memory://")

            assert _dispatch_and_run_once(
                session_factory=session_factory,
                queue_backend=queue_backend,
                worker=worker,
            ) is True

            result_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}/result",
                headers=_build_task_headers(),
            )

        assert result_response.status_code == 200
        payload = result_response.json()["payload"]
        assert payload["input_source_kind"] == "image_base64"
        assert payload["input_uri"].startswith("memory://")
        assert payload["preview_image_base64"] is not None
        transferred_input_uri = async_supervisor.inference_requests[-1].input_uri
        assert isinstance(transferred_input_uri, str)
        assert transferred_input_uri.startswith("runtime/transfers/async-inference/")
        assert async_supervisor.inference_requests[-1].input_image_bytes is None
        assert not dataset_storage.resolve(transferred_input_uri).exists()
        assert not runtime_input_dir.exists()
    finally:
        session_factory.engine.dispose()


def test_async_inference_task_memory_transport_accepts_multipart_reference(
    tmp_path: Path,
) -> None:
    """验证 multipart 图片通过临时引用进入 daemon 且完成后不残留。"""

    client, session_factory, dataset_storage, queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    async_supervisor = client.app.state.detection_async_deployment_process_supervisor
    worker = DetectionInferenceQueueWorker(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        worker_id="test-detection-inference-memory-upload-worker",
    )
    runtime_input_dir = dataset_storage.root_dir / "runtime" / "inputs" / "inference"

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "yolox inference memory upload deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_model_headers(),
            )
            assert async_start_response.status_code == 200

            create_response = client.post(
                "/api/v1/models/detection/inference-tasks",
                headers=_build_inference_headers(),
                data={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "deployment_instance_id": deployment_instance_id,
                    "input_transport_mode": "memory",
                    "return_preview_image_base64": "true",
                },
                files={
                    "input_image": (
                        "upload.png",
                        _build_valid_test_image_bytes(),
                        "image/png",
                    )
                },
            )
            assert create_response.status_code == 202
            submission = create_response.json()
            task_id = submission["task_id"]
            assert submission["input_source_kind"] == "multipart"
            assert submission["input_uri"].startswith("memory://")

            assert _dispatch_and_run_once(
                session_factory=session_factory,
                queue_backend=queue_backend,
                worker=worker,
            ) is True

            result_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}/result",
                headers=_build_task_headers(),
            )

        assert result_response.status_code == 200
        payload = result_response.json()["payload"]
        assert payload["input_source_kind"] == "multipart"
        assert payload["input_uri"].startswith("memory://")
        assert payload["preview_image_base64"] is not None
        transferred_input_uri = async_supervisor.inference_requests[-1].input_uri
        assert isinstance(transferred_input_uri, str)
        assert transferred_input_uri.startswith("runtime/transfers/async-inference/")
        assert async_supervisor.inference_requests[-1].input_image_bytes is None
        assert not dataset_storage.resolve(transferred_input_uri).exists()
        assert not runtime_input_dir.exists()
    finally:
        session_factory.engine.dispose()


def test_direct_inference_accepts_base64_and_round_robins_instances(
    tmp_path: Path,
) -> None:
    """验证同步直返推理支持 base64 输入，并按简单轮转选择实例。"""

    client, session_factory, dataset_storage, _queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    sync_supervisor = client.app.state.detection_sync_deployment_process_supervisor

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "runtime_configuration": {
                        "execution": {
                            "instance_count": 2,
                            "isolation_level": "session",
                            "overflow_policy": "reject",
                            "performance_goal": "latency",
                        },
                        "lifecycle": {},
                        "backend_options": {"kind": "default"},
                    },
                    "display_name": "direct inference deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_payload = deployment_response.json()
            deployment_instance_id = deployment_payload["deployment_instance_id"]
            assert (
                deployment_payload["runtime_configuration"]["execution"][
                    "instance_count"
                ]
                == 2
            )

            start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_model_headers(),
            )
            assert start_response.status_code == 200

            image_base64 = _VALID_TEST_IMAGE_BASE64
            response_1 = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={
                    "image_base64": image_base64,
                    "save_result_image": True,
                    "return_preview_image_base64": True,
                },
            )
            response_2 = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={
                    "image_base64": image_base64,
                    "save_result_image": True,
                    "return_preview_image_base64": True,
                },
            )
            response_3 = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={
                    "image_base64": image_base64,
                    "save_result_image": True,
                    "return_preview_image_base64": True,
                },
            )

        assert response_1.status_code == 200
        assert response_2.status_code == 200
        assert response_3.status_code == 200
        payload_1 = response_1.json()
        payload_2 = response_2.json()
        payload_3 = response_3.json()
        assert payload_1["input_source_kind"] == "image_base64"
        assert payload_1["input_uri"].startswith("runtime/inputs/inference/")
        assert payload_1["preview_image_base64"] is not None
        assert payload_1["decode_ms"] == 0.8
        assert payload_1["preprocess_ms"] == 1.2
        assert payload_1["infer_ms"] == 6.1
        assert payload_1["postprocess_ms"] == 1.6
        assert payload_1["latency_ms"] == 9.7
        assert isinstance(payload_1["serialize_ms"], float)
        assert payload_1["serialize_ms"] >= 0.0
        assert payload_1["instance_id"] != payload_2["instance_id"]
        assert payload_3["instance_id"] == payload_1["instance_id"]
        assert len(sync_supervisor.load_calls) == 2
    finally:
        session_factory.engine.dispose()


def test_direct_inference_accepts_public_project_file_id(tmp_path: Path) -> None:
    """验证同步直返推理可以直接消费 Project 公开文件 id。"""

    client, session_factory, dataset_storage, _queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    sync_supervisor = client.app.state.detection_sync_deployment_process_supervisor
    input_object_key = "projects/project-1/inputs/inference/direct-file-id.png"
    dataset_storage.write_bytes(input_object_key, _build_valid_test_image_bytes())
    input_file_id = build_public_project_file_id(
        project_id="project-1",
        object_key=input_object_key,
    )

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "direct inference file id deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_model_headers(),
            )
            assert start_response.status_code == 200

            response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={"input_file_id": input_file_id},
            )

        assert response.status_code == 200
        payload = response.json()
        assert payload["input_source_kind"] == "input_file_id"
        assert payload["input_file_id"] == input_file_id
        assert payload["input_uri"] == input_object_key
        assert sync_supervisor.inference_requests[-1].input_uri == input_object_key
    finally:
        session_factory.engine.dispose()


def test_direct_inference_memory_transport_uses_in_memory_base64_bytes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证同步推理的 memory 模式会直接把 base64 图片字节送入 deployment，而不会写输入文件或 raw-result。"""

    client, session_factory, dataset_storage, _queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    sync_supervisor = client.app.state.detection_sync_deployment_process_supervisor

    def fail_write_bytes(*_args, **_kwargs):
        raise AssertionError("memory 模式不应写入输入或预览图片文件")

    def fail_write_json(*_args, **_kwargs):
        raise AssertionError("memory 模式不应写入同步 raw-result.json")

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "direct inference memory base64 deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_model_headers(),
            )
            assert start_response.status_code == 200

            monkeypatch.setattr(dataset_storage, "write_bytes", fail_write_bytes)
            monkeypatch.setattr(dataset_storage, "write_json", fail_write_json)

            response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={
                    "image_base64": _VALID_TEST_IMAGE_BASE64,
                    "input_transport_mode": "memory",
                    "save_result_image": False,
                    "return_preview_image_base64": True,
                },
            )

        assert response.status_code == 200
        payload = response.json()
        assert payload["input_uri"].startswith("memory://")
        assert payload["result_object_key"] is None
        assert payload["preview_image_base64"] is not None
        assert sync_supervisor.inference_requests[-1].input_uri is None
        assert (
            sync_supervisor.inference_requests[-1].input_image_bytes
            == _build_valid_test_image_bytes()
        )
    finally:
        session_factory.engine.dispose()


def test_direct_inference_accepts_data_uri_and_rejects_invalid_image_without_breaking_runtime(
    tmp_path: Path,
) -> None:
    """验证 data URI 形式可用，损坏图片会返回 invalid_request，且不会影响后续推理。"""

    client, session_factory, dataset_storage, _queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "data uri inference deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_model_headers(),
            )
            assert start_response.status_code == 200

            invalid_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={
                    "image_base64": f"data:image/png;base64,{base64.b64encode(b'invalid-image-bytes').decode('ascii')}",
                },
            )
            valid_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={
                    "image_base64": f"data:image/png;base64,{_VALID_TEST_IMAGE_BASE64}",
                    "return_preview_image_base64": True,
                },
            )

        assert invalid_response.status_code == 400
        invalid_payload = invalid_response.json()["error"]
        assert invalid_payload["code"] == "invalid_request"
        assert invalid_payload["message"] == "image_base64 不是可读取的图片内容"

        assert valid_response.status_code == 200
        valid_payload = valid_response.json()
        assert valid_payload["input_source_kind"] == "image_base64"
        assert valid_payload["preview_image_base64"] is not None
    finally:
        session_factory.engine.dispose()


def test_direct_inference_memory_transport_accepts_multipart_without_input_disk_write(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证同步推理的 memory 模式可以直接处理 multipart 上传图片，而不会写输入文件或 raw-result。"""

    client, session_factory, dataset_storage, _queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    sync_supervisor = client.app.state.detection_sync_deployment_process_supervisor

    def fail_write_bytes(*_args, **_kwargs):
        raise AssertionError("memory 模式不应写入输入或预览图片文件")

    def fail_write_json(*_args, **_kwargs):
        raise AssertionError("memory 模式不应写入同步 raw-result.json")

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "direct inference memory multipart deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_model_headers(),
            )
            assert start_response.status_code == 200

            monkeypatch.setattr(dataset_storage, "write_bytes", fail_write_bytes)
            monkeypatch.setattr(dataset_storage, "write_json", fail_write_json)

            response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                data={
                    "input_transport_mode": "memory",
                    "save_result_image": "false",
                    "return_preview_image_base64": "true",
                },
                files={
                    "input_image": (
                        "upload.png",
                        _build_valid_test_image_bytes(),
                        "image/png",
                    )
                },
            )

        assert response.status_code == 200
        payload = response.json()
        assert payload["input_source_kind"] == "multipart"
        assert payload["input_uri"].startswith("memory://")
        assert payload["result_object_key"] is None
        assert payload["preview_image_base64"] is not None
        assert sync_supervisor.inference_requests[-1].input_uri is None
        assert (
            sync_supervisor.inference_requests[-1].input_image_bytes
            == _build_valid_test_image_bytes()
        )
    finally:
        session_factory.engine.dispose()


def test_create_yolox_inference_task_requires_running_async_process(
    tmp_path: Path,
) -> None:
    """验证 inference task 创建前必须先启动 async deployment 子进程。"""

    client, session_factory, dataset_storage, _queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    dataset_storage.write_bytes(_PROJECT_INFERENCE_INPUT_URI, build_valid_test_png_bytes())

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "async process required deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            create_response = client.post(
                "/api/v1/models/detection/inference-tasks",
                headers=_build_inference_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "deployment_instance_id": deployment_instance_id,
                    "input_uri": _PROJECT_INFERENCE_INPUT_URI,
                },
            )

        assert create_response.status_code == 400
        error_payload = create_response.json()["error"]
        assert error_payload["code"] == "invalid_request"
        assert error_payload["details"]["runtime_mode"] == "async"
    finally:
        session_factory.engine.dispose()


def test_async_inference_task_accepts_multipart_and_uses_async_runtime_pool(
    tmp_path: Path,
) -> None:
    """验证 multipart 推理任务使用独立的 async deployment 进程。"""

    client, session_factory, dataset_storage, queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    sync_supervisor = client.app.state.detection_sync_deployment_process_supervisor
    async_supervisor = client.app.state.detection_async_deployment_process_supervisor

    worker = DetectionInferenceQueueWorker(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
        worker_id="test-yolox-runtime-process-worker",
    )

    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "shared runtime pool deployment",
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            sync_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_model_headers(),
            )
            assert sync_start_response.status_code == 200

            warmup_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={"image_base64": _VALID_TEST_IMAGE_BASE64},
            )
            assert warmup_response.status_code == 200
            assert len(sync_supervisor.load_calls) == 1

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_model_headers(),
            )
            assert async_start_response.status_code == 200

            create_response = client.post(
                "/api/v1/models/detection/inference-tasks",
                headers=_build_inference_headers(),
                data={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "deployment_instance_id": deployment_instance_id,
                    "return_preview_image_base64": "true",
                },
                files={
                    "input_image": (
                        "upload.png",
                        _build_valid_test_image_bytes(),
                        "image/png",
                    )
                },
            )
            assert create_response.status_code == 202
            submission = create_response.json()
            assert submission["input_source_kind"] == "multipart"
            task_id = submission["task_id"]

            assert _dispatch_and_run_once(
                session_factory=session_factory,
                queue_backend=queue_backend,
                worker=worker,
            ) is True

            result_response = client.get(
                f"/api/v1/models/detection/inference-tasks/{task_id}/result",
                headers=_build_task_headers(),
            )

        assert result_response.status_code == 200
        payload = result_response.json()["payload"]
        assert payload["input_source_kind"] == "multipart"
        assert payload["preview_image_base64"] is not None
        assert len(sync_supervisor.load_calls) == 1
        assert len(async_supervisor.load_calls) == 1
    finally:
        session_factory.engine.dispose()


def test_direct_inference_rejects_multiple_input_sources(tmp_path: Path) -> None:
    """验证同步推理会拒绝同时提供多个输入来源。"""

    client, session_factory, dataset_storage, _queue_backend = _create_test_client(
        tmp_path
    )
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    try:
        with client:
            deployment_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_model_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                },
            )
            assert deployment_response.status_code == 201
            deployment_instance_id = deployment_response.json()[
                "deployment_instance_id"
            ]

            response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=_build_model_read_headers(),
                json={
                    "input_uri": "projects/project-1/inputs/inference/image.jpg",
                    "image_base64": _VALID_TEST_IMAGE_BASE64,
                },
            )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_request"
    finally:
        session_factory.engine.dispose()


def _create_test_client(
    tmp_path: Path,
) -> tuple[TestClient, SessionFactory, LocalDatasetStorage, LocalFileQueueBackend]:
    """创建绑定测试数据库、本地文件存储和队列的 API 客户端。"""

    context = create_yolox_api_test_context(
        tmp_path,
        database_name="amvision-inference-api.db",
        attach_fake_deployment_supervisors=True,
        enable_queue_outbox_dispatcher=False,
    )
    return (
        context.client,
        context.session_factory,
        context.dataset_storage,
        context.queue_backend,
    )


def _dispatch_and_run_once(
    *,
    session_factory: SessionFactory,
    queue_backend: LocalFileQueueBackend,
    worker: DetectionInferenceQueueWorker,
) -> bool:
    """先投递事务 Outbox，再执行一轮 inference worker。"""

    assert (
        dispatch_queue_outbox(
            session_factory=session_factory,
            queue_backend=queue_backend,
        )
        == 1
    )
    return worker.run_once()


def _build_valid_test_image_bytes() -> bytes:
    """返回可被 OpenCV 正常读取的最小 PNG 图片字节。"""

    return build_valid_test_png_bytes()


def _seed_model_version(
    *,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
) -> str:
    """写入一个带 checkpoint 和 labels 的最小训练输出 ModelVersion。"""

    return seed_yolox_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        source_prefix="deployment-source-1",
        training_task_id="training-inference-source-1",
        model_name="yolox-nano-inference",
        dataset_version_id="dataset-version-inference-source-1",
        checkpoint_file_id="checkpoint-file-inference-1",
        labels_file_id="labels-file-inference-1",
    )


def _build_model_headers() -> dict[str, str]:
    """构建 deployment API 所需请求头。"""

    return build_test_headers(scopes="models:read,models:write")


def _build_task_headers() -> dict[str, str]:
    """构建 task 读取接口请求头。"""

    return build_test_headers(scopes="tasks:read")


def _build_inference_headers() -> dict[str, str]:
    """构建 inference create 接口请求头。"""

    return build_test_headers(scopes="models:read,tasks:write")


def _build_model_read_headers() -> dict[str, str]:
    """构建具备 models:read 的测试请求头。"""

    return build_test_headers(scopes="models:read")
