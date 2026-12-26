"""无效推理请求不得启动部署、创建调度器或提交任务。"""

from dataclasses import replace
from types import SimpleNamespace as Row

import pytest

from backend.service.application.deployments import (
    DetectionDeploymentPublishedInferenceGateway,
    PublishedInferenceBatchRequest,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.inference.batch_inference_task_service import (
    CreateBatchInferenceTaskCommand,
    SqlAlchemyBatchInferenceTaskService,
    UploadedBatchImageInput,
)
from backend.service.application.workflows.host_operations.service.model_tasks.model_inference_submit import (
    CORE_NODE_SPEC,
)
from backend.service.application.workflows.service_runtime.context import (
    WorkflowServiceNodeRuntimeContext,
)
from tests.api_test_support import build_valid_test_png_bytes
from tests.test_published_inference_gateway import (
    _build_gateway_request,
    _FakeDeploymentService,
    _FakeDeploymentSupervisor,
)
from tests.test_workflow_project_scope import submission


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("invalid", [{"image_payload": {}}, {"score_threshold": 1.1}])
def test_published_preflight_before_prepare(batch, invalid):
    """末张输入也必须在准备部署前校验。"""
    supervisor = _FakeDeploymentSupervisor()
    gateway = DetectionDeploymentPublishedInferenceGateway(
        deployment_service=_FakeDeploymentService(),
        deployment_process_supervisor=supervisor,
    )
    req = replace(_build_gateway_request("bad"), auto_start_process=True)
    bad = replace(req, **invalid)
    with pytest.raises(InvalidRequestError):
        if batch:
            gateway.infer_batch(
                PublishedInferenceBatchRequest(requests=(bad if "score_threshold" in invalid else req, bad))
            )
        else:
            gateway.infer(bad)
    assert not supervisor.ensure_calls and not supervisor.start_calls
    assert not supervisor.inference_calls and not supervisor.batch_inference_calls


@pytest.mark.parametrize("corrupt_last", [False, True])
def test_batch_missing_files_does_not_open_dispatcher(corrupt_last):
    """异步通道已经就绪时，无输入也不能创建监听。"""
    calls = []
    service = SqlAlchemyBatchInferenceTaskService(
        session_factory=None,
        dataset_storage=None,
        queue_backend=None,
        spawn_background=False,
    )
    service.deployments = Row(resolve_visible_process_context=lambda *a, **kw: (Row(), Row()))
    supervisor = Row(
        ensure_deployment=lambda _: None,
        get_status=lambda _: Row(process_state="running"),
    )
    uploads = (
        (
            UploadedBatchImageInput("one.png", build_valid_test_png_bytes()),
            UploadedBatchImageInput("two.png", b"invalid"),
        )
        if corrupt_last
        else ()
    )
    with pytest.raises(InvalidRequestError):
        service.create_batch_task(
            CreateBatchInferenceTaskCommand(
                "current", "classification", "d", "", "upload", uploaded_images=uploads
            ),
            async_supervisor=supervisor,
            async_gateway_registry=Row(ensure_dispatcher_for_deployment=calls.append),
        )
    assert not calls


def test_batch_http_and_sdk_reject_invalid_input_before_dispatch(tmp_path, monkeypatch):
    """工作台的上传和 SDK 使用的 JSON 入口都不得提早准备调度器。"""
    from tests.test_non_detection_inference_api import (
        _TASK_SPECS,
        _build_inference_headers,
        _build_model_headers,
        _create_deployment_instance,
        _create_test_client,
        _seed_model_version,
    )

    spec = _TASK_SPECS[0]
    client, factory, storage = _create_test_client(tmp_path, task_type=spec.task_type)
    try:
        version = _seed_model_version(session_factory=factory, dataset_storage=storage, spec=spec)
        with client:
            did = _create_deployment_instance(client=client, spec=spec, model_version_id=version)
            root = "/api/v1/models/classification"
            assert client.post(
                f"{root}/deployment-instances/{did}/async/start",
                headers=_build_model_headers(),
            ).is_success
            calls = []
            registry = client.app.state.classification_async_inference_gateway_dispatcher_registry
            monkeypatch.setattr(registry, "ensure_dispatcher_for_deployment", calls.append)
            headers = _build_inference_headers()
            fields = {"deployment_instance_id": did, "project_id": "project-1"}
            batch = dict(fields, task_type="classification", runtime_mode="async")
            for bad in (
                {"top_k": "0"},
                {"mask_threshold": "nan"},
                {"extra_options": "[]"},
            ):
                res = client.post(
                    "/api/v1/inference-batches",
                    headers=headers,
                    data={**batch, **bad},
                    files={
                        "input_images": (
                            "bad.png",
                            build_valid_test_png_bytes(),
                            "image/png",
                        )
                    },
                )
                assert res.status_code == 400, res.text
            res = client.post(
                "/api/v1/inference-batches",
                headers=headers,
                json={
                    **batch,
                    "source_kind": "project_files",
                    "input_file_ids": ["bad"],
                    "dataset_id": "mixed",
                },
            )
            assert res.status_code == 400, res.text
            storage.write_bytes("projects/other/inputs/test.png", build_valid_test_png_bytes())
            storage.write_bytes("projects/project-1/inputs/broken.png", b"bad")
            for uri in (
                "projects/other/inputs/test.png",
                "projects/project-1/inputs/broken.png",
            ):
                res = client.post(
                    f"{root}/inference-tasks",
                    headers=headers,
                    json={**fields, "input_uri": uri},
                )
                assert res.status_code == 400, res.text
            assert not calls
    finally:
        factory.engine.dispose()


def test_invalid_threshold_is_not_coerced_by_ipc():
    """不能将布尔类型误当作合法的 1.0。"""
    from backend.service.application.deployments.published_inference_gateway import (
        _deserialize_request,
        _serialize_request,
    )

    supervisor = _FakeDeploymentSupervisor()
    gateway = DetectionDeploymentPublishedInferenceGateway(
        deployment_service=_FakeDeploymentService(),
        deployment_process_supervisor=supervisor,
    )
    bad = replace(_build_gateway_request("bad"), auto_start_process=True, score_threshold=True)
    with pytest.raises(InvalidRequestError, match="score_threshold"):
        gateway.infer(_deserialize_request(_serialize_request(bad)))
    assert not supervisor.start_calls and not supervisor.ensure_calls


@pytest.mark.parametrize("state", ["stopped", "running"])
def test_missing_image_never_prepares_channel(state):
    """无图像时，连可能启动调度器的 prepare_async 都不能调用。"""
    calls = []

    def control(**kw):
        calls.append(kw["action"])
        return {"process_state": state, "owner_id": "service"}

    ctx = WorkflowServiceNodeRuntimeContext(
        session_factory=None,
        dataset_storage=None,
        published_inference_gateway=Row(deployment_action=control),
    )
    req = replace(
        submission(
            {
                "task_type": "anomaly",
                "model_type": "patchcore",
                "deployment_instance_id": "d",
            },
            {},
        ),
        node_definition=CORE_NODE_SPEC.node_definition,
        runtime_context=ctx,
    )
    with pytest.raises(InvalidRequestError):
        CORE_NODE_SPEC.handler(req)
    assert not calls


@pytest.mark.parametrize(
    "bad",
    [
        {"input_uri": "inputs/missing.png"},
        {"input_uri": "inputs/bad.png"},
        {"input_uri": "inputs/good.png", "input_file_id": "f"},
        {"input_uri": "inputs/good.png", "gray_zone_margin": 0.6},
        {"input_uri": "inputs/good.png", "gray_zone_margin": float("nan")},
        {"input_uri": "projects/other/inputs/good.png"},
    ],
)
def test_workflow_inputs_rejected_before_control(tmp_path, monkeypatch, bad):
    """复用实际任务服务验证存储输入和模型参数，不经过部署控制。"""
    from backend.service.application.models.inference.anomaly_inference_task_service import (
        SqlAlchemyAnomalyInferenceTaskService,
    )
    from backend.service.infrastructure.object_store.local_dataset_storage import (
        DatasetStorageSettings,
        LocalDatasetStorage,
    )

    calls = []
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path)))
    storage.write_bytes("inputs/bad.png", b"not-an-image")
    storage.write_bytes("inputs/good.png", build_valid_test_png_bytes())
    storage.write_bytes("projects/other/inputs/good.png", build_valid_test_png_bytes())

    def resolve(did, *, visible_project_ids, expected_task_type):
        assert did == "d" and visible_project_ids == ("current",) and expected_task_type == "anomaly"
        return None, Row(deployment_instance_id=did, runtime_target=Row(model_type="patchcore"))

    monkeypatch.setattr(
        SqlAlchemyAnomalyInferenceTaskService,
        "_build_deployment_service",
        lambda _: Row(resolve_visible_process_context=resolve),
    )
    ctx = WorkflowServiceNodeRuntimeContext(
        session_factory=None,
        dataset_storage=storage,
        published_inference_gateway=Row(deployment_action=lambda **kw: calls.append(kw)),
    )
    req = replace(
        submission(
            {
                "task_type": "anomaly",
                "model_type": "patchcore",
                "deployment_instance_id": "d",
                **bad,
            },
            {},
        ),
        node_definition=CORE_NODE_SPEC.node_definition,
        runtime_context=ctx,
    )
    with pytest.raises(InvalidRequestError):
        CORE_NODE_SPEC.handler(req)
    assert not calls


@pytest.mark.parametrize(
    "task_type,field,value",
    [
        ("classification", "top_k", 1.5),
        ("detection", "score_threshold", True),
        ("obb", "score_threshold", -0.01),
        ("segmentation", "mask_threshold", float("nan")),
        ("pose", "keypoint_confidence_threshold", float("inf")),
        ("anomaly", "gray_zone_margin", 0.51),
    ],
)
def test_common_task_parameters(task_type, field, value):
    """逐类拒绝越界或非有限参数，并保留合法边界值。"""
    from backend.service.application.models.inference.parameters import (
        validate_inference_parameters,
    )

    options = Row(
        top_k=1,
        score_threshold=0,
        mask_threshold=1,
        keypoint_confidence_threshold=0,
        gray_zone_margin=0,
    )
    validate_inference_parameters(task_type, options)
    setattr(options, field, value)
    with pytest.raises(InvalidRequestError, match=field):
        validate_inference_parameters(task_type, options)
