"""Detection DeploymentInstance API 行为测试。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.service.application.errors import OperationTimeoutError
from backend.service.application.models.registry.yolov8_model_service import (
    SqlAlchemyYoloV8ModelService,
    YoloV8TrainingOutputRegistration,
)
from backend.service.application.models.registry.yolo11_model_service import (
    SqlAlchemyYolo11ModelService,
)
from backend.service.application.models.registry.model_service import (
    TrainingOutputRegistration,
)
from backend.service.infrastructure.persistence.model_orm import (
    ModelRecord,
    ModelVersionRecord,
)
from backend.service.domain.files.detection_model_file_types import (
    YOLOV8_DETECTION_FILE_TYPES,
)
from backend.service.domain.files.yolox_file_types import (
    YOLOX_ONNX_FILE,
    YOLOX_OPENVINO_IR_FILE,
    YOLOX_TENSORRT_ENGINE_FILE,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.deployment_repository import (
    SqlAlchemyDeploymentInstanceRepository,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from tests.api_test_support import build_test_headers
from tests.yolox_test_support import (
    create_yolox_api_test_context,
    seed_yolox_model_build,
    seed_yolox_model_version,
)


def _runtime_configuration(instance_count: int) -> dict[str, object]:
    """构造默认 backend 的当前部署运行时配置。"""

    return {
        "execution": {
            "instance_count": instance_count,
            "isolation_level": "session",
            "overflow_policy": "reject",
            "performance_goal": "latency",
        },
        "lifecycle": {},
        "backend_options": {"kind": "default"},
    }


def _openvino_gpu_runtime_configuration(
    *,
    inference_precision: str,
) -> dict[str, object]:
    """构造显式区分模型文件精度与 GPU 执行精度的配置。"""

    return {
        "execution": {
            "instance_count": 1,
            "isolation_level": "session",
            "overflow_policy": "reject",
            "performance_goal": "latency",
        },
        "lifecycle": {},
        "backend_options": {
            "kind": "openvino-gpu",
            "performance_hint": "latency",
            "num_streams": 1,
            "num_requests": "auto",
            "inference_precision": inference_precision,
            "queue_priority": "auto",
            "queue_throttle": "auto",
        },
    }


def test_create_list_and_get_detection_deployment_instance(tmp_path: Path) -> None:
    """验证 DeploymentInstance create、list 和 detail 可以闭环。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    try:
        with client:
            capabilities_response = client.get(
                "/api/v1/models/deployment-runtime-capabilities"
                "?runtime_backend=openvino&device_name=cpu",
                headers=_build_headers(),
            )
            assert capabilities_response.status_code == 200
            capabilities = capabilities_response.json()
            physical_core_count = capabilities["hardware"]["cpu_physical_core_count"]
            assert physical_core_count >= 1
            assert (
                capabilities["default_runtime_configuration"]["backend_options"][
                    "inference_num_threads"
                ]
                == physical_core_count
            )

            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "runtime_backend": "pytorch",
                    "device_name": "cpu",
                    "runtime_configuration": _runtime_configuration(3),
                    "display_name": "yolox bolt deployment",
                },
            )

            assert create_response.status_code == 201
            payload = create_response.json()
            deployment_instance_id = payload["deployment_instance_id"]
            assert payload["project_id"] == "project-1"
            assert payload["model_version_id"] == model_version_id
            assert payload["model_build_id"] is None
            assert payload["model_display_name"] == "yolox-nano-deployment"
            assert payload["model_version_number"] == 1
            assert payload["runtime_backend"] == "pytorch"
            assert payload["device_name"] == "cpu"
            assert payload["runtime_precision"] == "fp32"
            assert payload["runtime_execution_mode"] == "pytorch:fp32:cpu"
            assert payload["runtime_configuration"]["execution"]["instance_count"] == 3
            assert payload["input_size"] == {"width": 64, "height": 64}
            assert payload["labels"] == ["bolt"]

            list_response = client.get(
                "/api/v1/models/detection/deployment-instances?project_id=project-1",
                headers=_build_headers(),
            )
            assert list_response.status_code == 200
            list_payload = list_response.json()
            assert len(list_payload) == 1
            assert list_payload[0]["deployment_instance_id"] == deployment_instance_id
            assert list_payload[0]["model_display_name"] == "yolox-nano-deployment"
            assert list_payload[0]["model_version_number"] == 1

            for task_type in ("classification", "segmentation", "pose", "obb"):
                cross_task_list_response = client.get(
                    f"/api/v1/models/{task_type}/deployment-instances?project_id=project-1",
                    headers=_build_headers(),
                )
                assert cross_task_list_response.status_code == 200
                assert cross_task_list_response.json() == []

            detail_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}",
                headers=_build_headers(),
            )
            assert detail_response.status_code == 200
            detail_payload = detail_response.json()
            assert detail_payload["display_name"] == "yolox bolt deployment"
            assert detail_payload["model_name"] == "yolox-nano-deployment"
            assert detail_payload["model_display_name"] == "yolox-nano-deployment"
            assert detail_payload["model_version_number"] == 1
            assert detail_payload["status"] == "active"
            assert (
                detail_payload["runtime_configuration"]["execution"]["instance_count"]
                == 3
            )
            assert isinstance(detail_payload["metadata"], dict)
            assert (
                detail_payload["metadata"]["runtime_summary"]["model_type"] == "yolox"
            )

        session = session_factory.create_session()
        try:
            saved_instance = SqlAlchemyDeploymentInstanceRepository(
                session
            ).get_deployment_instance(deployment_instance_id)
        finally:
            session.close()

        assert saved_instance is not None
        assert saved_instance.runtime_configuration.execution.instance_count == 3
        snapshot = saved_instance.metadata.get("runtime_target_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["model_version_id"] == model_version_id
        assert snapshot["checkpoint_storage_uri"] == (
            "projects/project-1/models/deployment-source-1/artifacts/checkpoints/best_ckpt.pth"
        )
    finally:
        session_factory.engine.dispose()


def test_workflow_and_http_share_deployment_channels(tmp_path: Path) -> None:
    """两个应用与 HTTP 共用同一管理方，跨项目和预览不能改变部署。"""
    from contextlib import ExitStack
    from queue import Queue

    from backend.service.application.deployments.published_inference_gateway import (
        PublishedInferenceGatewayClient,
        PublishedInferenceGatewayDispatcher,
        PublishedInferenceGatewayEventChannel,
    )
    from backend.service.application.errors import ServiceError

    client, sessions, storage = _create_test_client(tmp_path)
    try:
        version = _seed_model_version(session_factory=sessions, dataset_storage=storage)
        with client, ExitStack() as stack:
            root = "/api/v1/models/detection/deployment-instances"
            created = client.post(root, headers=_build_headers(), json={
                "project_id": "project-1", "model_type": "yolox",
                "model_version_id": version, "display_name": "shared control",
            })
            assert created.status_code == 201, created.text
            deployment_id = created.json()["deployment_instance_id"]
            owner = client.app.state.published_inference_gateway

            def connect(allow=True):
                channel = PublishedInferenceGatewayEventChannel(Queue(), Queue())
                dispatcher = PublishedInferenceGatewayDispatcher(
                    channel=channel, gateway=owner, deployment_project_id="project-1" if allow else None,
                )
                dispatcher.start()
                stack.callback(dispatcher.stop)
                proxy = PublishedInferenceGatewayClient(channel)
                stack.callback(proxy.close)
                return proxy.deployment_action

            first, second, preview = connect(), connect(), connect(False)
            for mode in ("sync", "async"):
                params = dict(project_id="project-1", task_type="detection",
                              deployment_instance_id=deployment_id, runtime_mode=mode)
                url = f"{root}/{deployment_id}/{mode}"
                started = first(**params, action="start")
                assert started["process_id"] is not None
                with pytest.raises(ServiceError):
                    second(**dict(params, project_id="other"), action="stop")
                with pytest.raises(ServiceError):
                    preview(**params, action="stop")
                with pytest.raises(ServiceError):
                    first(**dict(params, task_type="classification"), action="start")
                wrong_type = client.post(f"{url}/start".replace("/detection/", "/classification/"),
                                         headers=_build_headers())
                assert wrong_type.status_code == 400, wrong_type.text
                response = client.get(f"{url}/status", headers=_build_headers())
                assert response.status_code == 200, response.text
                assert response.json() == second(**params, action="status") == started
                if mode == "async":
                    assert second(**params, action="prepare_async")["owner_id"] == (
                        client.app.state.async_inference_service_id
                    )
                warm = client.post(f"{url}/warmup", headers=_build_headers())
                assert warm.status_code == 200, warm.text
                health = second(**params, action="health")
                assert health["process_id"] == started["process_id"]
                assert health["warmed_instance_count"] > 0
                assert health == client.get(f"{url}/health", headers=_build_headers()).json()
                assert first(**params, action="reset")["warmed_instance_count"] == 0
                stopped = second(**params, action="stop")
                assert stopped["desired_state"] == "stopped"
                assert first(**params, action="status") == client.get(
                    f"{url}/status", headers=_build_headers()
                ).json()
    finally:
        sessions.engine.dispose()


def test_detection_deployment_events_api_and_websocket_stream_live_events(
    tmp_path: Path,
) -> None:
    """验证 deployment 事件支持历史读取并通过 WebSocket 推送实时事件。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "deployment events runtime",
                },
            )
            assert create_response.status_code == 201
            deployment_instance_id = create_response.json()["deployment_instance_id"]

            sync_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_headers(),
            )
            assert sync_start_response.status_code == 200
            assert "events" not in sync_start_response.json()
            assert "sequence" not in sync_start_response.json()

            warmup_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/warmup",
                headers=_build_headers(),
            )
            assert warmup_response.status_code == 200
            assert "events" not in warmup_response.json()
            assert "sequence" not in warmup_response.json()

            events_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/events",
                headers=_build_headers(),
            )
            limited_events_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/events?limit=1",
                headers=_build_headers(),
            )
            assert events_response.status_code == 200
            events_payload = events_response.json()
            assert limited_events_response.status_code == 200
            assert [item["event_type"] for item in limited_events_response.json()] == [
                "deployment.started"
            ]
            assert [item["event_type"] for item in events_payload] == [
                "deployment.started",
                "deployment.warmup.completed",
            ]
            assert all(item["runtime_mode"] == "sync" for item in events_payload)

            with_websocket = client.websocket_connect(
                f"/ws/v1/deployments/events?deployment_instance_id={deployment_instance_id}&runtime_mode=async&after_cursor={events_payload[-1]['sequence']}",
                headers=_build_headers(),
            )
            with with_websocket as websocket:
                connected_message = websocket.receive_json()
                assert connected_message["event_type"] == "deployments.connected"
                assert (
                    connected_message["payload"]["filters"]["runtime_mode"] == "async"
                )

                async_start_response = client.post(
                    f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                    headers=_build_headers(),
                )
                assert async_start_response.status_code == 200

                live_event = websocket.receive_json()
                assert live_event["stream"] == "deployments.events"
                assert live_event["event_type"] == "deployment.started"
                assert live_event["resource_id"] == deployment_instance_id
                assert live_event["payload"]["runtime_mode"] == "async"
                assert "data" not in live_event["payload"]
                assert "process_state" in live_event["payload"]

            async_events_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/events?runtime_mode=async",
                headers=_build_headers(),
            )
            assert async_events_response.status_code == 200
            assert [item["event_type"] for item in async_events_response.json()] == [
                "deployment.started"
            ]
    finally:
        session_factory.engine.dispose()


def test_detection_deployment_event_replay_does_not_depend_on_supervisor_instances(
    tmp_path: Path,
) -> None:
    """验证 deployment 历史回放不依赖 sync 或 async supervisor 实例。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "deployment replay runtime",
                },
            )
            assert create_response.status_code == 201
            deployment_instance_id = create_response.json()["deployment_instance_id"]

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_headers(),
            )
            assert async_start_response.status_code == 200, async_start_response.text

            client.app.state.detection_sync_deployment_process_supervisor = object()
            client.app.state.detection_async_deployment_process_supervisor = object()

            async_events_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/events?runtime_mode=async",
                headers=_build_headers(),
            )
            assert async_events_response.status_code == 200
            assert [item["event_type"] for item in async_events_response.json()] == [
                "deployment.started"
            ]
            assert all(
                item["runtime_mode"] == "async" for item in async_events_response.json()
            )

            with client.websocket_connect(
                f"/ws/v1/deployments/events?deployment_instance_id={deployment_instance_id}&runtime_mode=async",
                headers=_build_headers(),
            ) as websocket:
                connected_message = websocket.receive_json()
                replay_event = websocket.receive_json()

            assert connected_message["event_type"] == "deployments.connected"
            assert connected_message["payload"]["filters"]["runtime_mode"] == "async"
            assert replay_event["stream"] == "deployments.events"
            assert replay_event["event_type"] == "deployment.started"
            assert replay_event["resource_id"] == deployment_instance_id
            assert replay_event["payload"]["runtime_mode"] == "async"
            assert "data" not in replay_event["payload"]
            assert "process_state" in replay_event["payload"]
    finally:
        session_factory.engine.dispose()


def test_create_detection_deployment_instance_uses_model_build_snapshot(
    tmp_path: Path,
) -> None:
    """验证 DeploymentInstance 绑定 ModelBuild 时会固化 build 文件快照。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    model_build_id = _seed_model_build(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        model_version_id=model_version_id,
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_build_id": model_build_id,
                    "display_name": "yolox onnx deployment",
                },
            )

            assert create_response.status_code == 201
            payload = create_response.json()
            deployment_instance_id = payload["deployment_instance_id"]
            assert payload["model_version_id"] == model_version_id
            assert payload["model_build_id"] == model_build_id
            assert payload["runtime_backend"] == "onnxruntime"
            assert payload["runtime_precision"] == "fp32"
            assert payload["runtime_execution_mode"] == "onnxruntime:fp32:cpu"

        session = session_factory.create_session()
        try:
            saved_instance = SqlAlchemyDeploymentInstanceRepository(
                session
            ).get_deployment_instance(deployment_instance_id)
        finally:
            session.close()

        assert saved_instance is not None
        snapshot = saved_instance.metadata.get("runtime_target_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["model_build_id"] == model_build_id
        assert snapshot["runtime_backend"] == "onnxruntime"
        assert snapshot["runtime_precision"] == "fp32"
        assert snapshot["runtime_artifact_file_type"] == YOLOX_ONNX_FILE
        assert (
            snapshot["runtime_artifact_storage_uri"]
            == "projects/project-1/models/builds/build-1/yolox.onnx"
        )
        assert snapshot["checkpoint_storage_uri"] == (
            "projects/project-1/models/deployment-source-1/artifacts/checkpoints/best_ckpt.pth"
        )
    finally:
        session_factory.engine.dispose()


@pytest.mark.parametrize("device_name", ["gpu", "npu"])
def test_create_openvino_deployment_instance_allows_fp16_on_gpu_or_npu(
    tmp_path: Path,
    device_name: str,
) -> None:
    """验证 OpenVINO Deployment 在 gpu 或 npu 上允许使用 fp16 runtime。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    model_build_id = _seed_model_build(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        model_version_id=model_version_id,
        build_format="openvino-ir",
        build_uri="projects/project-1/models/builds/build-1/yolox.openvino.xml",
        runtime_precision="fp16",
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_build_id": model_build_id,
                    "runtime_backend": "openvino",
                    "runtime_precision": "fp16",
                    "device_name": device_name,
                    "display_name": f"yolox openvino {device_name} fp16 deployment",
                },
            )

            assert create_response.status_code == 201
            payload = create_response.json()
            assert payload["runtime_backend"] == "openvino"
            assert payload["runtime_precision"] == "fp16"
            assert payload["runtime_execution_mode"] == f"openvino:fp16:{device_name}"
            assert payload["model_build_id"] == model_build_id

        session = session_factory.create_session()
        try:
            saved_instance = SqlAlchemyDeploymentInstanceRepository(
                session
            ).get_deployment_instance(payload["deployment_instance_id"])
        finally:
            session.close()

        assert saved_instance is not None
        snapshot = saved_instance.metadata.get("runtime_target_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["runtime_backend"] == "openvino"
        assert snapshot["runtime_precision"] == "fp16"
        assert snapshot["runtime_artifact_file_type"] == YOLOX_OPENVINO_IR_FILE
    finally:
        session_factory.engine.dispose()


def test_stopped_detection_runtime_status_does_not_contact_daemon(
    tmp_path: Path,
) -> None:
    """验证已确认 stopped 的实例只读持久化状态，不探测 daemon。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "stopped persistent status",
                },
            )
            deployment_instance_id = create_response.json()["deployment_instance_id"]
            client.app.state.detection_sync_deployment_process_supervisor = (
                _UnavailableDeploymentSupervisor()
            )
            status_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/status",
                headers=_build_headers(),
            )
            health_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/health",
                headers=_build_headers(),
            )
    finally:
        session_factory.engine.dispose()

    for response in (status_response, health_response):
        assert response.status_code == 200
        payload = response.json()
        assert payload["desired_state"] == "stopped"
        assert payload["observed_state"] == "stopped"
        assert payload["process_state"] == "stopped"
        assert payload["process_id"] is None
        assert payload["last_error"] is None


def test_detection_runtime_status_remains_readable_when_daemon_is_unavailable(
    tmp_path: Path,
) -> None:
    """验证 daemon 故障时状态和 health 仍返回持久化期望状态。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "display_name": "daemon unavailable status",
                },
            )
            deployment_instance_id = create_response.json()["deployment_instance_id"]
            start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_headers(),
            )
            client.app.state.detection_sync_deployment_process_supervisor = (
                _UnavailableDeploymentSupervisor()
            )
            status_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/status",
                headers=_build_headers(),
            )
            health_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/health",
                headers=_build_headers(),
            )
    finally:
        session_factory.engine.dispose()

    assert create_response.status_code == 201
    assert start_response.status_code == 200
    assert status_response.status_code == 200
    assert health_response.status_code == 200
    for response in (status_response, health_response):
        payload = response.json()
        assert payload["desired_state"] == "running"
        assert payload["observed_state"] == "running"
        assert payload["process_state"] == "unavailable"
        assert payload["process_id"] is None
        assert "daemon 不可达" in payload["last_error"]


class _UnavailableDeploymentSupervisor(DeploymentProcessSupervisor):
    """模拟控制队列无法连接到 inference daemon。"""

    def __init__(self) -> None:
        """不创建真实 supervisor 资源。"""

    def get_status(self, config):
        raise OperationTimeoutError("control queue timeout")

    def get_health(self, config):
        raise OperationTimeoutError("control queue timeout")


def test_create_openvino_gpu_deployment_keeps_fp32_artifact_with_fp16_execution_hint(
    tmp_path: Path,
) -> None:
    """验证 FP32 IR 可独立选择 FP16 GPU 执行精度提示。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    model_build_id = _seed_model_build(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        model_version_id=model_version_id,
        build_format="openvino-ir",
        build_uri="projects/project-1/models/builds/build-1/yolox.openvino.xml",
        runtime_precision="fp32",
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_build_id": model_build_id,
                    "runtime_backend": "openvino",
                    "runtime_precision": "fp32",
                    "device_name": "gpu",
                    "runtime_configuration": _openvino_gpu_runtime_configuration(
                        inference_precision="f16",
                    ),
                    "display_name": "yolox fp32 artifact fp16 gpu execution",
                },
            )

            assert create_response.status_code == 201
            payload = create_response.json()
            assert payload["runtime_precision"] == "fp32"
            assert (
                payload["runtime_configuration"]["backend_options"][
                    "inference_precision"
                ]
                == "f16"
            )

        session = session_factory.create_session()
        try:
            saved_instance = SqlAlchemyDeploymentInstanceRepository(
                session
            ).get_deployment_instance(payload["deployment_instance_id"])
        finally:
            session.close()

        assert saved_instance is not None
        snapshot = saved_instance.metadata.get("runtime_target_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["runtime_precision"] == "fp32"
        assert (
            saved_instance.runtime_configuration.backend_options.inference_precision
            == "f16"
        )
    finally:
        session_factory.engine.dispose()


@pytest.mark.parametrize("device_name", ["auto", "cpu"])
def test_create_openvino_deployment_instance_allows_fp16_artifact_on_auto_or_cpu(
    tmp_path: Path,
    device_name: str,
) -> None:
    """FP16 IR 权重压缩不限制 CPU/AUTO 计算设备。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    model_build_id = _seed_model_build(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        model_version_id=model_version_id,
        build_format="openvino-ir",
        build_uri="projects/project-1/models/builds/build-1/yolox.openvino.xml",
        runtime_precision="fp16",
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_build_id": model_build_id,
                    "runtime_backend": "openvino",
                    "runtime_precision": "fp16",
                    "device_name": device_name,
                    "display_name": f"yolox openvino {device_name} fp16 deployment",
                },
            )

            assert create_response.status_code == 201, create_response.text
            payload = create_response.json()
            assert payload["runtime_backend"] == "openvino"
            assert payload["runtime_precision"] == "fp16"
            assert payload["device_name"] == device_name
    finally:
        session_factory.engine.dispose()


def test_create_tensorrt_deployment_instance_defaults_to_engine_precision(
    tmp_path: Path,
) -> None:
    """验证 TensorRT Deployment 会继承 ModelBuild runtime_precision。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    model_build_id = _seed_model_build(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        model_version_id=model_version_id,
        build_format="tensorrt-engine",
        build_uri="projects/project-1/models/builds/build-1/yolox.tensorrt.engine",
        metadata={"tensorrt_version": "10.13.2.6"},
        runtime_precision="fp16",
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_build_id": model_build_id,
                    "runtime_backend": "tensorrt",
                    "display_name": "yolox tensorrt fp16 deployment",
                },
            )

            assert create_response.status_code == 201
            payload = create_response.json()
            assert payload["runtime_backend"] == "tensorrt"
            assert payload["device_name"] == "cuda:0"
            assert payload["runtime_precision"] == "fp16"
            assert payload["runtime_execution_mode"] == "tensorrt:fp16:cuda:0"

        session = session_factory.create_session()
        try:
            saved_instance = SqlAlchemyDeploymentInstanceRepository(
                session
            ).get_deployment_instance(payload["deployment_instance_id"])
        finally:
            session.close()

        assert saved_instance is not None
        snapshot = saved_instance.metadata.get("runtime_target_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["runtime_backend"] == "tensorrt"
        assert snapshot["runtime_precision"] == "fp16"
        assert snapshot["runtime_artifact_file_type"] == YOLOX_TENSORRT_ENGINE_FILE
    finally:
        session_factory.engine.dispose()


def test_create_tensorrt_deployment_instance_rejects_precision_mismatch(
    tmp_path: Path,
) -> None:
    """验证 TensorRT Deployment 不允许 runtime_precision 与 ModelBuild 记录不一致。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    model_build_id = _seed_model_build(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        model_version_id=model_version_id,
        build_format="tensorrt-engine",
        build_uri="projects/project-1/models/builds/build-1/yolox.tensorrt.engine",
        metadata={"tensorrt_version": "10.13.2.6"},
        runtime_precision="fp16",
    )
    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_build_id": model_build_id,
                    "runtime_backend": "tensorrt",
                    "runtime_precision": "fp32",
                    "device_name": "cuda",
                    "display_name": "yolox tensorrt mismatch deployment",
                },
            )

            assert create_response.status_code == 400
            payload = create_response.json()["error"]
            assert payload["code"] == "invalid_request"
            assert payload["message"] == "runtime_precision 与 ModelBuild 记录不一致"
            assert payload["details"] == {
                "model_build_id": model_build_id,
                "runtime_precision": "fp32",
                "model_build_runtime_precision": "fp16",
            }
    finally:
        session_factory.engine.dispose()


def test_sync_and_async_runtime_pools_are_isolated(
    tmp_path: Path,
) -> None:
    """验证 deployment 的 sync/async 进程监督彼此独立。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    sync_supervisor = client.app.state.detection_sync_deployment_process_supervisor
    async_supervisor = client.app.state.detection_async_deployment_process_supervisor

    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolox",
                    "model_version_id": model_version_id,
                    "runtime_configuration": _runtime_configuration(2),
                    "display_name": "managed deployment",
                },
            )
            assert create_response.status_code == 201
            deployment_instance_id = create_response.json()["deployment_instance_id"]

            sync_status_before_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/status",
                headers=_build_headers(),
            )
            assert sync_status_before_response.status_code == 200
            assert sync_status_before_response.json()["process_state"] == "stopped"

            sync_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_headers(),
            )
            assert sync_start_response.status_code == 200
            sync_start_payload = sync_start_response.json()
            assert "events" not in sync_start_payload
            assert "sequence" not in sync_start_payload
            assert sync_start_payload["runtime_mode"] == "sync"
            assert sync_start_payload["process_state"] == "running"
            assert sync_start_payload["process_id"] is not None

            warmup_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/warmup",
                headers=_build_headers(),
            )
            assert warmup_response.status_code == 200
            warmup_payload = warmup_response.json()
            assert "events" not in warmup_payload
            assert "sequence" not in warmup_payload
            assert warmup_payload["runtime_mode"] == "sync"
            assert warmup_payload["warmed_instance_count"] == 2
            assert warmup_payload["healthy_instance_count"] == 2
            assert len(warmup_payload["instances"]) == 2
            assert all(item["warmed"] is True for item in warmup_payload["instances"])
            assert len(sync_supervisor.load_calls) == 2

            health_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/health",
                headers=_build_headers(),
            )
            assert health_response.status_code == 200
            health_payload = health_response.json()
            assert health_payload["warmed_instance_count"] == 2
            assert all(item["healthy"] is True for item in health_payload["instances"])

            infer_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=build_test_headers(scopes="models:read"),
                json={
                    "image_base64": "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAE0lEQVQIHWNk+M8ABIwM/xmAAAAREgIB9FemLQAAAABJRU5ErkJggg==",
                },
            )
            assert infer_response.status_code == 200
            assert len(sync_supervisor.load_calls) == 2

            async_health_before_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/health",
                headers=_build_headers(),
            )
            assert async_health_before_response.status_code == 200
            assert async_health_before_response.json()["warmed_instance_count"] == 0
            assert async_health_before_response.json()["process_state"] == "stopped"

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_headers(),
            )
            assert async_start_response.status_code == 200
            assert async_start_response.json()["process_state"] == "running"

            async_warmup_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/warmup",
                headers=_build_headers(),
            )
            assert async_warmup_response.status_code == 200
            async_warmup_payload = async_warmup_response.json()
            assert "events" not in async_warmup_payload
            assert "sequence" not in async_warmup_payload
            assert async_warmup_payload["runtime_mode"] == "async"
            assert async_warmup_payload["warmed_instance_count"] == 2
            assert len(async_supervisor.load_calls) == 2

            reset_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/reset",
                headers=_build_headers(),
            )
            assert reset_response.status_code == 200
            reset_payload = reset_response.json()
            assert "events" not in reset_payload
            assert "sequence" not in reset_payload
            assert reset_payload["healthy_instance_count"] == 2
            assert reset_payload["warmed_instance_count"] == 0
            assert all(item["warmed"] is False for item in reset_payload["instances"])

            health_after_reset_response = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/health",
                headers=_build_headers(),
            )
            assert health_after_reset_response.status_code == 200
            assert health_after_reset_response.json()["warmed_instance_count"] == 0

            async_health_after_sync_reset = client.get(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/health",
                headers=_build_headers(),
            )
            assert async_health_after_sync_reset.status_code == 200
            assert async_health_after_sync_reset.json()["warmed_instance_count"] == 2

            sync_stop_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/stop",
                headers=_build_headers(),
            )
            assert sync_stop_response.status_code == 200
            sync_stop_payload = sync_stop_response.json()
            assert "events" not in sync_stop_payload
            assert "sequence" not in sync_stop_payload
            assert sync_stop_payload["process_state"] == "stopped"
            assert sync_stop_payload["process_id"] is None
    finally:
        session_factory.engine.dispose()


def test_yolov8_detection_deployment_sync_async_control_plane_smoke(
    tmp_path: Path,
) -> None:
    """验证 YOLOv8 detection 可以走 deployment sync / async 控制面。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    model_version_id = _seed_yolov8_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    sync_supervisor = client.app.state.detection_sync_deployment_process_supervisor
    async_supervisor = client.app.state.detection_async_deployment_process_supervisor

    try:
        with client:
            create_response = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolov8",
                    "model_version_id": model_version_id,
                    "runtime_backend": "pytorch",
                    "device_name": "cpu",
                    "display_name": "yolov8 detection deployment",
                },
            )
            assert create_response.status_code == 201
            deployment_instance_id = create_response.json()["deployment_instance_id"]

            sync_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/start",
                headers=_build_headers(),
            )
            assert sync_start_response.status_code == 200
            assert sync_start_response.json()["runtime_mode"] == "sync"

            sync_warmup_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/sync/warmup",
                headers=_build_headers(),
            )
            assert sync_warmup_response.status_code == 200
            assert sync_warmup_response.json()["warmed_instance_count"] == 1

            infer_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/infer",
                headers=build_test_headers(scopes="models:read"),
                json={
                    "image_base64": "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAE0lEQVQIHWNk+M8ABIwM/xmAAAAREgIB9FemLQAAAABJRU5ErkJggg==",
                    "save_result_image": True,
                },
            )
            assert infer_response.status_code == 200
            assert sync_supervisor.load_calls == [
                "projects/project-1/models/yolov8-deployment-source/artifacts/checkpoints/best.pt"
            ]
            assert sync_supervisor.inference_requests[-1].save_result_image is True

            async_start_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/start",
                headers=_build_headers(),
            )
            assert async_start_response.status_code == 200
            assert async_start_response.json()["runtime_mode"] == "async"

            async_warmup_response = client.post(
                f"/api/v1/models/detection/deployment-instances/{deployment_instance_id}/async/warmup",
                headers=_build_headers(),
            )
            assert async_warmup_response.status_code == 200
            assert async_warmup_response.json()["warmed_instance_count"] == 1
            assert async_supervisor.load_calls == [
                "projects/project-1/models/yolov8-deployment-source/artifacts/checkpoints/best.pt"
            ]

        session = session_factory.create_session()
        try:
            saved_instance = SqlAlchemyDeploymentInstanceRepository(
                session
            ).get_deployment_instance(deployment_instance_id)
        finally:
            session.close()

        assert saved_instance is not None
        snapshot = saved_instance.metadata.get("runtime_target_snapshot")
        assert isinstance(snapshot, dict)
        assert snapshot["model_type"] == "yolov8"
        assert snapshot["task_type"] == "detection"
        assert (
            snapshot["runtime_artifact_file_type"]
            == YOLOV8_DETECTION_FILE_TYPES.checkpoint_file_type
        )
    finally:
        session_factory.engine.dispose()


def _create_test_client(
    tmp_path: Path,
) -> tuple[TestClient, SessionFactory, LocalDatasetStorage]:
    """创建绑定测试数据库和本地文件存储的 API 客户端。"""

    context = create_yolox_api_test_context(
        tmp_path,
        database_name="amvision-deployments-api.db",
        attach_fake_deployment_supervisors=True,
    )
    return context.client, context.session_factory, context.dataset_storage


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
        training_task_id="training-deployment-source-1",
        model_name="yolox-nano-deployment",
        dataset_version_id="dataset-version-deployment-source-1",
        checkpoint_file_id="checkpoint-file-deployment-1",
        labels_file_id="labels-file-deployment-1",
    )


def _seed_model_build(
    *,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    model_version_id: str,
    build_format: str = "onnx",
    build_uri: str | None = None,
    metadata: dict[str, object] | None = None,
    runtime_backend: str | None = None,
    runtime_precision: str | None = None,
) -> str:
    """写入一个与 ModelVersion 绑定的最小 ModelBuild。"""

    return seed_yolox_model_build(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        model_version_id=model_version_id,
        build_format=build_format,
        build_uri=build_uri,
        metadata=metadata,
        runtime_backend=runtime_backend,
        runtime_precision=runtime_precision,
    )


def _seed_yolov8_model_version(
    *,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
) -> str:
    """写入一个 YOLOv8 detection 测试用 ModelVersion。"""

    checkpoint_uri = "projects/project-1/models/yolov8-deployment-source/artifacts/checkpoints/best.pt"
    labels_uri = (
        "projects/project-1/models/yolov8-deployment-source/artifacts/labels.txt"
    )
    dataset_storage.write_bytes(checkpoint_uri, b"fake-yolov8-checkpoint")
    dataset_storage.write_text(labels_uri, "bolt\n")

    service = SqlAlchemyYoloV8ModelService(session_factory=session_factory)
    return service.register_training_output(
        YoloV8TrainingOutputRegistration(
            project_id="project-1",
            training_task_id="training-yolov8-deployment-source",
            model_name="yolov8-s-deployment",
            model_scale="s",
            dataset_version_id="dataset-version-yolov8-deployment-source",
            checkpoint_file_id="checkpoint-file-yolov8-deployment-source",
            checkpoint_file_uri=checkpoint_uri,
            labels_file_id="labels-file-yolov8-deployment-source",
            labels_file_uri=labels_uri,
            metadata={
                "category_names": ["bolt"],
                "input_size": {"width": 64, "height": 64},
                "training_config": {
                    "input_size": {"width": 64, "height": 64}
                },
            },
        )
    )


def _build_headers() -> dict[str, str]:
    """构建具备 deployment API 所需 scope 的测试请求头。"""

    return build_test_headers(scopes="models:read,models:write")


def test_deployment_instances_expose_model_display_name_and_version_number_and_tolerate_deletions(
    tmp_path: Path,
) -> None:
    """验证 detection 与 task deployment 返回模型展示名与版本序号，且在模型/版本被删除后安全降级。"""

    client, session_factory, dataset_storage = _create_test_client(tmp_path)
    checkpoint_v1_uri = "projects/project-1/models/cls-chain/v1/best.pt"
    checkpoint_v2_uri = "projects/project-1/models/cls-chain/v2/best.pt"
    labels_uri = "projects/project-1/models/cls-chain/labels.txt"
    dataset_storage.write_bytes(checkpoint_v1_uri, b"fake-cls-v1")
    dataset_storage.write_bytes(checkpoint_v2_uri, b"fake-cls-v2")
    dataset_storage.write_text(labels_uri, "ok\nng\n")

    cls_service = SqlAlchemyYolo11ModelService(session_factory=session_factory)
    cls_v1 = cls_service.register_training_output(
        TrainingOutputRegistration(
            project_id="project-1",
            training_task_id="training-cls-v1",
            model_name="cls-tech-name",
            model_scale="s",
            task_type="classification",
            dataset_version_id="ds-v1",
            checkpoint_file_id="ckpt-cls-v1",
            checkpoint_file_uri=checkpoint_v1_uri,
            labels_file_id="labels-cls-1",
            labels_file_uri=labels_uri,
            metadata={
                "category_names": ["ok", "ng"],
                "input_size": {"width": 224, "height": 224},
            },
        )
    )
    cls_v2 = cls_service.register_training_output(
        TrainingOutputRegistration(
            project_id="project-1",
            training_task_id="training-cls-v2",
            model_name="cls-tech-name",
            model_scale="s",
            task_type="classification",
            dataset_version_id="ds-v2",
            checkpoint_file_id="ckpt-cls-v2",
            checkpoint_file_uri=checkpoint_v2_uri,
            labels_file_id="labels-cls-1",
            labels_file_uri=labels_uri,
            metadata={
                "category_names": ["ok", "ng"],
                "input_size": {"width": 224, "height": 224},
            },
        )
    )
    cls_model_id = cls_service.get_model_version(cls_v2).model_id
    cls_service.update_project_presentation(
        project_id="project-1",
        model_id=cls_model_id,
        display_name="4570塑盒 YOLO11-s",
        description="",
        expected_revision=0,
    )

    det_v1 = _seed_yolov8_model_version(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
    )
    det_model_id = cls_service.get_model_version(det_v1).model_id
    cls_service.update_project_presentation(
        project_id="project-1",
        model_id=det_model_id,
        display_name="定位检测 YOLOv8-s",
        description="",
        expected_revision=0,
    )

    try:
        with client:
            cls_create_1 = client.post(
                "/api/v1/models/classification/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolo11",
                    "model_version_id": cls_v1,
                    "display_name": "cls-deploy-1",
                },
            )
            cls_create_2 = client.post(
                "/api/v1/models/classification/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolo11",
                    "model_version_id": cls_v2,
                    "display_name": "cls-deploy-2",
                },
            )
            det_create = client.post(
                "/api/v1/models/detection/deployment-instances",
                headers=_build_headers(),
                json={
                    "project_id": "project-1",
                    "model_type": "yolov8",
                    "model_version_id": det_v1,
                    "display_name": "det-deploy-1",
                },
            )
            assert cls_create_1.status_code == 201
            assert cls_create_2.status_code == 201
            assert det_create.status_code == 201

            assert cls_create_1.json()["model_display_name"] == "4570塑盒 YOLO11-s"
            assert cls_create_1.json()["model_version_number"] == 1
            assert cls_create_2.json()["model_display_name"] == "4570塑盒 YOLO11-s"
            assert cls_create_2.json()["model_version_number"] == 2
            assert det_create.json()["model_display_name"] == "定位检测 YOLOv8-s"
            assert det_create.json()["model_version_number"] == 1

            cls_list = client.get(
                "/api/v1/models/classification/deployment-instances?project_id=project-1",
                headers=_build_headers(),
            )
            assert cls_list.status_code == 200
            cls_by_version = {
                item["model_version_id"]: item for item in cls_list.json()
            }
            assert cls_by_version[cls_v1]["model_display_name"] == "4570塑盒 YOLO11-s"
            assert cls_by_version[cls_v1]["model_version_number"] == 1
            assert cls_by_version[cls_v2]["model_display_name"] == "4570塑盒 YOLO11-s"
            assert cls_by_version[cls_v2]["model_version_number"] == 2

            # 模拟关联 ModelVersion 与 Model 被删除后的历史部署实例查询降级。
            with session_factory.create_session() as session:
                session.delete(session.get(ModelVersionRecord, cls_v2))
                session.delete(session.get(ModelRecord, det_model_id))
                session.commit()

            cls_detail_after_delete = client.get(
                f"/api/v1/models/classification/deployment-instances/{cls_create_2.json()['deployment_instance_id']}",
                headers=_build_headers(),
            )
            assert cls_detail_after_delete.status_code == 200
            assert (
                cls_detail_after_delete.json()["model_display_name"]
                == "4570塑盒 YOLO11-s"
            )
            assert cls_detail_after_delete.json()["model_version_number"] is None

            det_list_after_delete = client.get(
                "/api/v1/models/detection/deployment-instances?project_id=project-1",
                headers=_build_headers(),
            )
            assert det_list_after_delete.status_code == 200
            assert det_list_after_delete.json()[0]["model_display_name"] == (
                "yolov8-s-deployment"
            )
            assert det_list_after_delete.json()[0]["model_version_number"] is None
    finally:
        session_factory.engine.dispose()
