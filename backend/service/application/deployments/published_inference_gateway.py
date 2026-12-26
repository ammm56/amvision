"""已发布推理服务调用网关。"""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from queue import Empty
from threading import Event, Lock, Thread
from time import perf_counter
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from backend.nodes.runtime_support import (
    IMAGE_TRANSPORT_MEMORY,
    IMAGE_TRANSPORT_STORAGE,
    require_image_payload,
)
from backend.service.application.anomaly_decision import require_anomaly_decision
from backend.service.application.errors import (
    InvalidRequestError,
    OperationTimeoutError,
    ServiceConfigurationError,
    ServiceError,
)
from backend.service.application.models.inference.parameters import (
    validate_inference_parameters,
)
from backend.service.application.runtime.contracts.anomaly.prediction import (
    AnomalyPredictionRequest,
)
from backend.service.application.runtime.contracts.classification.prediction import (
    ClassificationPredictionRequest,
)
from backend.service.application.runtime.contracts.detection.prediction import (
    DetectionPredictionRequest,
)
from backend.service.application.runtime.contracts.obb.prediction import (
    ObbPredictionRequest,
)
from backend.service.application.runtime.contracts.pose.prediction import (
    PosePredictionRequest,
)
from backend.service.application.runtime.contracts.segmentation.prediction import (
    SegmentationPredictionRequest,
)
from backend.service.application.runtime.deployment.deployment_runtime_pool import (
    MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS,
)
from backend.service.application.runtime.serialization.classification.prediction import (
    serialize_classification_category,
    serialize_classification_runtime_session_info,
)
from backend.service.application.runtime.serialization.detection.prediction import (
    serialize_detection,
    serialize_runtime_session_info,
)
from backend.service.application.runtime.serialization.obb.prediction import (
    serialize_obb_instance,
    serialize_obb_runtime_session_info,
)
from backend.service.application.runtime.serialization.pose.prediction import (
    serialize_pose_instance,
    serialize_pose_runtime_session_info,
)
from backend.service.application.runtime.serialization.segmentation.prediction import (
    serialize_segmentation_instance,
    serialize_segmentation_runtime_session_info,
)
from backend.service.domain.models.model_task_types import (
    ANOMALY_TASK_TYPE,
    CLASSIFICATION_TASK_TYPE,
    DETECTION_TASK_TYPE,
    OBB_TASK_TYPE,
    POSE_TASK_TYPE,
    SEGMENTATION_TASK_TYPE,
)

if TYPE_CHECKING:
    from backend.service.application.runtime.deployment.deployment_process_supervisor import (
        DeploymentProcessSupervisor,
    )
    from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
        DeploymentRuntimeStateService,
    )


_SUPPORTED_TASK_TYPES: tuple[str, ...] = (
    DETECTION_TASK_TYPE,
    CLASSIFICATION_TASK_TYPE,
    SEGMENTATION_TASK_TYPE,
    POSE_TASK_TYPE,
    OBB_TASK_TYPE,
    ANOMALY_TASK_TYPE,
)
_DEFAULT_SCORE_THRESHOLD = 0.3
_DEFAULT_MASK_THRESHOLD = 0.5
_DEFAULT_TOP_K = 5
_DEFAULT_KEYPOINT_CONFIDENCE_THRESHOLD = 0.3
_MAX_PREPARED_EXECUTION_CONTEXTS = 256


@dataclass(frozen=True)
class PublishedInferenceRequest:
    """描述 workflow 节点调用已发布推理服务的一次请求。"""

    task_type: str
    deployment_instance_id: str
    image_payload: dict[str, object]
    input_image_bytes: bytes | None = None
    score_threshold: float | None = None
    top_k: int | None = None
    mask_threshold: float | None = None
    keypoint_confidence_threshold: float | None = None
    gray_zone_margin: float | None = None
    auto_start_process: bool = False
    runtime_mode: str = "sync"
    save_result_image: bool = False
    return_preview_image_base64: bool = False
    extra_options: dict[str, object] = field(default_factory=dict)
    trace_id: str | None = None
    execution_scope_id: str | None = None
    # 由执行上下文传入，在准备或复用部署进程前核对。
    expected_project_id: str | None = None


@dataclass(frozen=True)
class PublishedInferenceResult:
    """描述已发布推理服务返回的标准结果。"""

    task_type: str
    deployment_instance_id: str
    latency_ms: float | None
    image_width: int
    image_height: int
    detections: tuple[dict[str, object], ...] = ()
    categories: tuple[dict[str, object], ...] = ()
    top_category: dict[str, object] | None = None
    instances: tuple[dict[str, object], ...] = ()
    anomaly: dict[str, object] | None = None
    preview_image_payload: dict[str, object] | None = None
    runtime_session_info: dict[str, object] = field(default_factory=dict)
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PublishedInferenceBatchRequest:
    """描述一组使用完全相同部署参数的有序同步推理请求。"""

    requests: tuple[PublishedInferenceRequest, ...]


@dataclass(frozen=True)
class PublishedInferenceBatchResult:
    """描述由同一部署实例顺序完成的批量推理结果。"""

    task_type: str
    deployment_instance_id: str
    instance_id: str
    batch_latency_ms: float
    results: tuple[PublishedInferenceResult, ...]
    metadata: dict[str, object] = field(default_factory=dict)


class PublishedInferenceGateway(Protocol):
    """定义 workflow 调用已发布推理服务的稳定边界。"""

    def deployment_action(
        self, *, project_id: str, task_type: str, deployment_instance_id: str,
        runtime_mode: str, action: str,
    ) -> dict[str, object]:
        """通过服务持有的部署通道执行控制或查询。"""
        ...

    def infer(self, request: PublishedInferenceRequest) -> PublishedInferenceResult:
        """执行一次已发布推理服务调用。"""

        ...

    def infer_batch(
        self, request: PublishedInferenceBatchRequest
    ) -> PublishedInferenceBatchResult:
        """执行一次不排队、不拆分的有序批量推理调用。"""

        ...


@dataclass(frozen=True)
class PublishedInferenceGatewayEventChannel:
    """描述父子进程之间的 PublishedInferenceGateway 事件通道。"""

    request_queue: Any
    response_queue: Any
    request_timeout_seconds: float = 30.0


@dataclass
class _PendingGatewayResponse:
    """保存一个 PublishedInferenceGateway client 请求的待返回响应。"""

    event: Event = field(default_factory=Event)
    response: dict[str, object] | None = None


@dataclass
class _PreparedContextFlight:
    """协调同一 Workflow Run 首批并发推理只准备一次 deployment 上下文。"""

    event: Event = field(default_factory=Event)


@dataclass(frozen=True)
class TaskTypeDeploymentPublishedInferenceGateway:
    """按 task_type 调用长期运行 deployment worker 的 PublishedInferenceGateway。"""

    deployment_services_by_task_type: dict[str, object]
    deployment_process_supervisors_by_task_type: dict[str, DeploymentProcessSupervisor]
    runtime_mode: str = "sync"
    async_deployment_process_supervisors_by_task_type: dict[
        str, DeploymentProcessSupervisor
    ] = field(default_factory=dict)
    runtime_state_service: DeploymentRuntimeStateService | None = None
    manual_deployments: tuple[str, ...] = ()
    _prepared_process_configs: OrderedDict[tuple[str, str, str, str], object] = field(
        default_factory=OrderedDict,
        init=False,
        repr=False,
        compare=False,
    )
    _prepared_process_configs_lock: Lock = field(
        default_factory=Lock,
        init=False,
        repr=False,
        compare=False,
    )
    _prepared_process_config_flights: dict[
        tuple[str, str, str, str], _PreparedContextFlight
    ] = field(default_factory=dict, init=False, repr=False, compare=False)

    # 控制请求只传部署标识。进程配置、异步调度和管理方均由服务端决定。
    async_dispatchers: dict[str, object] = field(default_factory=dict)
    async_owner_id: str | None = None

    def deployment_action(
        self, *, project_id: str, task_type: str, deployment_instance_id: str,
        runtime_mode: str, action: str,
    ) -> dict[str, object]:
        """在工作台同一管理方上执行部署操作，按当前项目重新解析部署。"""
        from backend.service.application.deployments.runtime_controls import (
            run_deployment_process_health_action,
            run_deployment_process_status_action,
        )

        if not isinstance(project_id, str) or not project_id.strip() or runtime_mode not in ("sync", "async"):
            raise InvalidRequestError("部署操作缺少有效项目或调用通道")
        supervisor = self._resolve_deployment_process_supervisor(
            task_type, runtime_mode, raw_runtime_mode=runtime_mode,
        )
        registry = self.async_dispatchers.get(task_type)
        prepare = action == "prepare_async"
        if prepare and (runtime_mode != "async" or not self.async_owner_id):
            raise ServiceConfigurationError("未配置异步推理管理方")
        control = (run_deployment_process_health_action if action in ("health", "reset", "warmup")
                   else run_deployment_process_status_action)
        result = control(
            deployment_instance_id=deployment_instance_id,
            visible_project_ids=(project_id,),
            task_type=task_type,
            deployment_service=self._require_deployment_service(task_type),
            supervisor=supervisor,
            gateway_dispatcher_registry=registry,
            runtime_mode=runtime_mode,
            action="status" if prepare else action,
        )
        if prepare:
            if result.process_state == "running" and registry is not None:
                registry.ensure_dispatcher_for_deployment(deployment_instance_id)
            return {"process_state": result.process_state, "owner_id": self.async_owner_id}
        return result.model_dump(mode="json")

    def infer(self, request: PublishedInferenceRequest) -> PublishedInferenceResult:
        """执行一次已发布推理。"""

        gateway_started_at = perf_counter()
        timings: dict[str, object] = {}
        normalized_task_type = _normalize_task_type(request.task_type)
        normalized_runtime_mode = request.runtime_mode.strip().lower()
        deployment_process_supervisor = self._resolve_deployment_process_supervisor(
            normalized_task_type,
            normalized_runtime_mode,
            raw_runtime_mode=request.runtime_mode,
        )
        deployment_service = self._require_deployment_service(normalized_task_type)
        normalized_image_payload = require_image_payload(request.image_payload)
        prediction_request = _build_prediction_request(
            task_type=normalized_task_type,
            request=request,
            normalized_image_payload=normalized_image_payload,
            deployment_service=deployment_service,
        )
        process_config, prepared_context_reused = self._resolve_process_context(
            requests=(request,),
            normalized_task_type=normalized_task_type,
            normalized_runtime_mode=normalized_runtime_mode,
            deployment_service=deployment_service,
            deployment_process_supervisor=deployment_process_supervisor,
            timings=timings,
        )
        timings["published_inference_gateway_context_reused"] = prepared_context_reused
        infer_started_at = perf_counter()
        try:
            execution = deployment_process_supervisor.run_inference(
                config=process_config,
                request=prediction_request,
            )
        except InvalidRequestError as exc:
            if (
                not prepared_context_reused
                or not request.auto_start_process
                or not _is_process_stopped_error(exc)
            ):
                raise
            self._forget_prepared_process_config(
                request=request,
                normalized_task_type=normalized_task_type,
                normalized_runtime_mode=normalized_runtime_mode,
            )
            process_config, _ = self._resolve_process_context(
                requests=(request,),
                normalized_task_type=normalized_task_type,
                normalized_runtime_mode=normalized_runtime_mode,
                deployment_service=deployment_service,
                deployment_process_supervisor=deployment_process_supervisor,
                timings=timings,
            )
            timings["published_inference_gateway_context_recovered"] = True
            execution = deployment_process_supervisor.run_inference(
                config=process_config,
                request=prediction_request,
            )
        timings["published_inference_gateway_run_inference_ms"] = _elapsed_ms(
            infer_started_at
        )
        execution_result = execution.execution_result
        result = _build_published_inference_result(
            task_type=normalized_task_type,
            deployment_instance_id=execution.deployment_instance_id,
            instance_id=execution.instance_id,
            execution_result=execution_result,
        )
        timings["published_inference_gateway_total_ms"] = _elapsed_ms(
            gateway_started_at
        )
        return _merge_inference_result_timings(result, timings)

    def infer_batch(
        self, request: PublishedInferenceBatchRequest
    ) -> PublishedInferenceBatchResult:
        """在一个 deployment instance 上顺序执行完整批次。"""

        gateway_started_at = perf_counter()
        requests = _validate_batch_request(request)
        first_request = requests[0]
        normalized_task_type = _normalize_task_type(first_request.task_type)
        normalized_runtime_mode = first_request.runtime_mode.strip().lower()
        deployment_process_supervisor = self._resolve_deployment_process_supervisor(
            normalized_task_type,
            normalized_runtime_mode,
            raw_runtime_mode=first_request.runtime_mode,
        )
        deployment_service = self._require_deployment_service(normalized_task_type)
        timings: dict[str, object] = {}
        prediction_request_items = []
        for item_index, item_request in enumerate(requests):
            try:
                prediction_request_items.append(
                    _build_prediction_request(
                        task_type=normalized_task_type,
                        request=item_request,
                        deployment_service=deployment_service,
                        normalized_image_payload=require_image_payload(
                            item_request.image_payload
                        ),
                    )
                )
            except ServiceError as error:
                error.details.setdefault("item_index", item_index)
                raise
        prediction_requests = tuple(prediction_request_items)
        process_config, prepared_context_reused = self._resolve_process_context(
            requests=requests,
            normalized_task_type=normalized_task_type,
            normalized_runtime_mode=normalized_runtime_mode,
            deployment_service=deployment_service,
            deployment_process_supervisor=deployment_process_supervisor,
            timings=timings,
        )
        timings["published_inference_gateway_context_reused"] = (
            prepared_context_reused
        )
        infer_started_at = perf_counter()
        execution = deployment_process_supervisor.run_inference_batch(
            config=process_config,
            requests=prediction_requests,
        )
        batch_latency_ms = _elapsed_ms(infer_started_at)
        timings["published_inference_gateway_run_inference_batch_ms"] = (
            batch_latency_ms
        )
        results = tuple(
            _build_published_inference_result(
                task_type=normalized_task_type,
                deployment_instance_id=execution.deployment_instance_id,
                instance_id=execution.instance_id,
                execution_result=execution_result,
            )
            for execution_result in execution.execution_results
        )
        timings["published_inference_gateway_total_ms"] = _elapsed_ms(
            gateway_started_at
        )
        return PublishedInferenceBatchResult(
            task_type=normalized_task_type,
            deployment_instance_id=execution.deployment_instance_id,
            instance_id=execution.instance_id,
            batch_latency_ms=batch_latency_ms,
            results=results,
            metadata={
                "instance_id": execution.instance_id,
                "execution_mode": "sequential-reserved-instance",
                "count": len(results),
                "timings": timings,
            },
        )

    def _resolve_process_context(
        self,
        *,
        requests: tuple[PublishedInferenceRequest, ...],
        normalized_task_type: str,
        normalized_runtime_mode: str,
        deployment_service: object,
        deployment_process_supervisor: DeploymentProcessSupervisor,
        timings: dict[str, object],
    ) -> tuple[object, bool]:
        """在单次执行作用域内复用已校验的 deployment 配置和运行状态。"""

        request = requests[0]
        cache_key = self._build_prepared_context_key(
            request=request,
            normalized_task_type=normalized_task_type,
            normalized_runtime_mode=normalized_runtime_mode,
        )
        flight: _PreparedContextFlight | None = None
        flight_owner = False
        if cache_key is not None:
            while True:
                with self._prepared_process_configs_lock:
                    cached_process_config = self._prepared_process_configs.get(cache_key)
                    if cached_process_config is not None:
                        self._check_project(request, cached_process_config)
                        self._prepared_process_configs.move_to_end(cache_key)
                        timings["published_inference_gateway_resolve_config_ms"] = 0.0
                        timings["published_inference_gateway_ensure_process_ms"] = 0.0
                        return cached_process_config, True
                    flight = self._prepared_process_config_flights.get(cache_key)
                    if flight is None:
                        flight = _PreparedContextFlight()
                        self._prepared_process_config_flights[cache_key] = flight
                        flight_owner = True
                        break
                wait_started_at = perf_counter()
                if not flight.event.wait(timeout=300.0):
                    raise OperationTimeoutError(
                        "等待 deployment 运行上下文准备超时",
                        details={
                            "execution_scope_id": cache_key[0],
                            "deployment_instance_id": request.deployment_instance_id,
                        },
                    )
                timings["published_inference_gateway_context_wait_ms"] = _elapsed_ms(
                    wait_started_at
                )

        resolve_started_at = perf_counter()
        try:
            if request.expected_project_id is None:
                process_config = deployment_service.resolve_process_config(request.deployment_instance_id)
            else:
                _, process_config = deployment_service.resolve_visible_process_context(
                    request.deployment_instance_id, visible_project_ids=(request.expected_project_id,),
                    expected_task_type=normalized_task_type,
                )
            timings["published_inference_gateway_resolve_config_ms"] = _elapsed_ms(
                resolve_started_at
            )
            self._check_project(request, process_config)
            self._validate_process_config_task_type(
                request=request,
                normalized_task_type=normalized_task_type,
                process_config=process_config,
            )
            ensure_started_at = perf_counter()
            deployment_process_supervisor.ensure_deployment(process_config)
            self._ensure_running_process(
                deployment_process_supervisor=deployment_process_supervisor,
                process_config=process_config,
                requests=requests,
                runtime_mode=normalized_runtime_mode,
            )
            timings["published_inference_gateway_ensure_process_ms"] = _elapsed_ms(
                ensure_started_at
            )
            if cache_key is not None:
                self._remember_prepared_process_config(cache_key, process_config)
            return process_config, False
        finally:
            if cache_key is not None and flight_owner and flight is not None:
                with self._prepared_process_configs_lock:
                    self._prepared_process_config_flights.pop(cache_key, None)
                flight.event.set()

    @staticmethod
    def _build_prepared_context_key(
        *,
        request: PublishedInferenceRequest,
        normalized_task_type: str,
        normalized_runtime_mode: str,
    ) -> tuple[str, str, str, str] | None:
        """构造只在一个 Workflow Run 内有效的 deployment 上下文缓存键。"""

        execution_scope_id = request.execution_scope_id
        if not isinstance(execution_scope_id, str) or not execution_scope_id.strip():
            return None
        return (
            execution_scope_id.strip(),
            normalized_task_type,
            normalized_runtime_mode,
            request.deployment_instance_id.strip(),
        )

    def _remember_prepared_process_config(
        self,
        cache_key: tuple[str, str, str, str],
        process_config: object,
    ) -> None:
        """保存有界的执行作用域缓存，避免长期服务持续增长。"""

        with self._prepared_process_configs_lock:
            self._prepared_process_configs[cache_key] = process_config
            self._prepared_process_configs.move_to_end(cache_key)
            while (
                len(self._prepared_process_configs) > _MAX_PREPARED_EXECUTION_CONTEXTS
            ):
                self._prepared_process_configs.popitem(last=False)

    def _forget_prepared_process_config(
        self,
        *,
        request: PublishedInferenceRequest,
        normalized_task_type: str,
        normalized_runtime_mode: str,
    ) -> None:
        """在 deployment 进程失效时移除当前作用域缓存。"""

        cache_key = self._build_prepared_context_key(
            request=request,
            normalized_task_type=normalized_task_type,
            normalized_runtime_mode=normalized_runtime_mode,
        )
        if cache_key is None:
            return
        with self._prepared_process_configs_lock:
            self._prepared_process_configs.pop(cache_key, None)

    @staticmethod
    def _check_project(request: PublishedInferenceRequest, config: object) -> None:
        """同一运行作用域的缓存命中也必须符合当前项目。"""
        project = request.expected_project_id
        if project is not None and (not project or project != getattr(config, "project_id", None)):
            raise InvalidRequestError("推理部署不属于当前工作流项目")

    @staticmethod
    def _validate_process_config_task_type(
        *,
        request: PublishedInferenceRequest,
        normalized_task_type: str,
        process_config: object,
    ) -> None:
        """校验 deployment 配置中的 task_type 与调用入口一致。"""

        resolved_runtime_target = getattr(process_config, "runtime_target", None)
        resolved_task_type = getattr(resolved_runtime_target, "task_type", None)
        if not isinstance(resolved_task_type, str) or not resolved_task_type.strip():
            return
        normalized_resolved_task_type = _normalize_task_type(resolved_task_type)
        if normalized_resolved_task_type == normalized_task_type:
            return
        raise InvalidRequestError(
            "当前 deployment_instance_id 与 task_type 不匹配",
            details={
                "deployment_instance_id": request.deployment_instance_id,
                "request_task_type": normalized_task_type,
                "deployment_task_type": normalized_resolved_task_type,
            },
        )

    def _require_deployment_service(self, task_type: str) -> object:
        """按 task_type 读取 deployment service。"""

        service = self.deployment_services_by_task_type.get(task_type)
        if service is None:
            raise ServiceConfigurationError(
                "PublishedInferenceGateway 缺少指定 task_type 的 deployment service",
                details={"task_type": task_type},
            )
        return service

    def _require_deployment_process_supervisor(
        self,
        task_type: str,
    ) -> DeploymentProcessSupervisor:
        """按 task_type 读取同步 deployment supervisor。"""

        supervisor = self.deployment_process_supervisors_by_task_type.get(task_type)
        if supervisor is None:
            raise ServiceConfigurationError(
                "PublishedInferenceGateway 缺少指定 task_type 的 deployment supervisor",
                details={"task_type": task_type},
            )
        return supervisor

    def _resolve_deployment_process_supervisor(
        self,
        task_type: str,
        normalized_runtime_mode: str,
        *,
        raw_runtime_mode: str,
    ) -> DeploymentProcessSupervisor:
        """按 runtime_mode 与 task_type 选择对应的 deployment supervisor。"""

        if normalized_runtime_mode == self.runtime_mode:
            return self._require_deployment_process_supervisor(task_type)
        if (
            normalized_runtime_mode == "async"
            and task_type in self.async_deployment_process_supervisors_by_task_type
        ):
            return self.async_deployment_process_supervisors_by_task_type[task_type]
        raise InvalidRequestError(
            "PublishedInferenceGateway 当前只支持指定 deployment runtime_mode",
            details={
                "runtime_mode": raw_runtime_mode,
                "supported_runtime_mode": self.runtime_mode,
            },
        )

    def _ensure_running_process(
        self,
        *,
        deployment_process_supervisor: DeploymentProcessSupervisor,
        process_config: object,
        requests: tuple[PublishedInferenceRequest, ...],
        runtime_mode: str | None = None,
    ) -> None:
        """确保目标 deployment worker 已运行。"""

        effective_mode = runtime_mode or self.runtime_mode
        status = deployment_process_supervisor.get_status(process_config)
        if (status.process_state == "stopped" and requests[0].auto_start_process
                and request_fallback_id(process_config) not in self.manual_deployments):
            # 仅冷启动前解码检查，运行中的通道沿用 Worker 的单次解码。
            for index, item in enumerate(requests):
                try:
                    _validate_cold_image(item, self._require_deployment_service(_normalize_task_type(item.task_type)))
                except ServiceError as error:
                    error.details.setdefault("item_index", index)
                    raise
            if self.runtime_state_service is not None:
                # daemon 会拒绝与持久化期望状态不一致的启动命令。
                deployment_id = request_fallback_id(process_config)
                state = self.runtime_state_service.get_runtime_state(
                    deployment_instance_id=deployment_id, runtime_mode=effective_mode
                )
                if state.desired_state != "running":
                    self.runtime_state_service.set_desired_state(
                        deployment_instance_id=deployment_id,
                        runtime_mode=effective_mode,
                        desired_state="running",
                        expected_generation=state.generation,
                    )
            deployment_process_supervisor.start_deployment(process_config)
            status = deployment_process_supervisor.get_status(process_config)
        if status.process_state == "running":
            return
        raise InvalidRequestError(
            "当前 deployment 进程尚未启动，请先调用 start 或 warmup 接口",
            details={
                "deployment_instance_id": request_fallback_id(process_config),
                "runtime_mode": effective_mode,
                "process_state": status.process_state,
                "required_actions": [
                    f"{effective_mode}/start",
                    f"{effective_mode}/warmup",
                ],
            },
        )


class DetectionDeploymentPublishedInferenceGateway(
    TaskTypeDeploymentPublishedInferenceGateway
):
    """兼容 detection-only 调用方式的 PublishedInferenceGateway 包装。"""

    def __init__(
        self,
        *,
        deployment_service: object,
        deployment_process_supervisor: DeploymentProcessSupervisor,
        runtime_mode: str = "sync",
    ) -> None:
        """初始化 detection-only gateway 包装。"""

        super().__init__(
            deployment_services_by_task_type={
                DETECTION_TASK_TYPE: deployment_service,
            },
            deployment_process_supervisors_by_task_type={
                DETECTION_TASK_TYPE: deployment_process_supervisor,
            },
            runtime_mode=runtime_mode,
        )


class PublishedInferenceGatewayClient:
    """通过父进程事件 dispatcher 调用 PublishedInferenceGateway。"""

    def __init__(self, channel: PublishedInferenceGatewayEventChannel) -> None:
        """初始化 gateway client。"""

        self.channel = channel
        self._pending_responses: dict[str, _PendingGatewayResponse] = {}
        self._pending_responses_lock = Lock()
        self._response_stop_event = Event()
        self._response_thread = Thread(
            target=self._route_responses,
            name="published-inference-gateway-client-responses",
            daemon=True,
        )
        self._response_thread.start()

    def deployment_action(self, **payload: str) -> dict[str, object]:
        """把控制请求交回服务进程，未收到回执时不自动重发。"""
        return self._send_request(action="deployment", payload=payload)

    def infer(self, request: PublishedInferenceRequest) -> PublishedInferenceResult:
        """执行一次 gateway 推理请求。"""

        request_started_at = perf_counter()
        payload = self._send_request(
            action="infer", payload=_serialize_request(request)
        )
        result = _deserialize_result(payload)
        return _merge_inference_result_timings(
            result,
            {
                "published_inference_gateway_client_roundtrip_ms": _elapsed_ms(
                    request_started_at
                ),
            },
        )

    def infer_batch(
        self, request: PublishedInferenceBatchRequest
    ) -> PublishedInferenceBatchResult:
        """通过一条父进程事件执行批量推理。"""

        request_started_at = perf_counter()
        payload = self._send_request(
            action="infer_batch",
            payload=_serialize_batch_request(request),
        )
        result = _deserialize_batch_result(payload)
        metadata = dict(result.metadata)
        timings = metadata.get("timings")
        merged_timings = dict(timings) if isinstance(timings, dict) else {}
        merged_timings["published_inference_gateway_client_roundtrip_ms"] = (
            _elapsed_ms(request_started_at)
        )
        metadata["timings"] = merged_timings
        return replace(result, metadata=metadata)

    def get_status(self) -> dict[str, object]:
        """读取 gateway dispatcher 状态。"""

        return self._send_request(action="status", payload={})

    def close(self) -> None:
        """停止响应路由线程并释放仍在等待的调用。"""

        self._response_stop_event.set()
        self._response_thread.join(timeout=1.0)
        with self._pending_responses_lock:
            pending_responses = tuple(self._pending_responses.values())
            self._pending_responses.clear()
        for pending_response in pending_responses:
            pending_response.event.set()

    def _send_request(
        self, *, action: str, payload: dict[str, object]
    ) -> dict[str, object]:
        """发送一条 gateway 事件并等待同通道响应。"""

        request_id = f"gateway-{uuid4().hex}"
        pending_response = _PendingGatewayResponse()
        with self._pending_responses_lock:
            self._pending_responses[request_id] = pending_response
        try:
            self.channel.request_queue.put(
                {"request_id": request_id, "action": action, "payload": dict(payload)}
            )
        except Exception:
            with self._pending_responses_lock:
                self._pending_responses.pop(request_id, None)
            raise
        completed = pending_response.event.wait(
            timeout=max(0.1, self.channel.request_timeout_seconds)
        )
        if not completed:
            with self._pending_responses_lock:
                self._pending_responses.pop(request_id, None)
            raise OperationTimeoutError(
                "等待 PublishedInferenceGateway 事件响应超时",
                details={
                    "action": action,
                    "timeout_seconds": self.channel.request_timeout_seconds,
                },
            )
        response = pending_response.response
        if response is None:
            raise ServiceConfigurationError(
                "PublishedInferenceGateway client 已停止",
                details={"action": action, "request_id": request_id},
            )
        return _deserialize_control_response(
            response, action=action, request_id=request_id
        )

    def _route_responses(self) -> None:
        """按 request_id 把可乱序返回的响应投递给对应调用线程。"""

        while not self._response_stop_event.is_set():
            try:
                response = self.channel.response_queue.get(timeout=0.1)
            except Empty:
                continue
            except Exception:
                if self._response_stop_event.is_set():
                    return
                continue
            if not isinstance(response, dict):
                continue
            request_id = response.get("request_id")
            if not isinstance(request_id, str) or not request_id:
                continue
            with self._pending_responses_lock:
                pending_response = self._pending_responses.pop(request_id, None)
            if pending_response is None:
                continue
            pending_response.response = response
            pending_response.event.set()


class PublishedInferenceGatewayDispatcher:
    """在 backend-service 父进程中处理子进程 gateway 事件。"""

    def __init__(
        self,
        *,
        channel: PublishedInferenceGatewayEventChannel,
        gateway: PublishedInferenceGateway,
        deployment_project_id: str | None = None,
    ) -> None:
        """初始化事件 dispatcher。"""

        self.channel = channel
        self.gateway = gateway
        self.deployment_project_id = deployment_project_id
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._lock = Lock()

    @property
    def is_running(self) -> bool:
        """返回 dispatcher 线程是否存活。"""

        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        """启动事件 dispatcher。"""

        with self._lock:
            if self.is_running:
                return
            self._stop_event.clear()
            self._executor = ThreadPoolExecutor(
                max_workers=16,
                thread_name_prefix="published-inference-gateway",
            )
            self._thread = Thread(
                target=self._run_loop,
                name="published-inference-gateway-dispatcher",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        """停止事件 dispatcher。"""

        self._stop_event.set()
        _safe_put(
            self.channel.request_queue,
            {"request_id": f"stop-{uuid4().hex}", "action": "shutdown", "payload": {}},
        )
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)
        executor = self._executor
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=False)
        with self._lock:
            self._thread = None
            self._executor = None

    def _run_loop(self) -> None:
        """循环处理子进程发出的 gateway 事件。"""

        while not self._stop_event.is_set():
            try:
                message = self.channel.request_queue.get(timeout=0.1)
            except Empty:
                continue
            except Exception:
                if self._stop_event.is_set():
                    break
                continue
            request_id = (
                str(message.get("request_id") or "")
                if isinstance(message, dict)
                else ""
            )
            action = (
                str(message.get("action") or "") if isinstance(message, dict) else ""
            )
            payload = (
                message.get("payload")
                if isinstance(message, dict)
                and isinstance(message.get("payload"), dict)
                else {}
            )
            if action in {"infer", "infer_batch", "deployment"} and self._executor is not None:
                self._executor.submit(
                    self._handle_and_respond,
                    request_id=request_id,
                    action=action,
                    payload=dict(payload),
                )
                continue
            self._handle_and_respond(
                request_id=request_id,
                action=action,
                payload=dict(payload),
            )
            if action == "shutdown":
                self._stop_event.set()

    def _handle_and_respond(
        self,
        *,
        request_id: str,
        action: str,
        payload: dict[str, object],
    ) -> None:
        """处理一条 gateway 请求并返回带 request_id 的响应。"""

        try:
            response_payload = self._handle(action=action, payload=payload)
            _safe_put(
                self.channel.response_queue,
                {"request_id": request_id, "ok": True, "payload": response_payload},
            )
        except Exception as exc:
            _safe_put(
                self.channel.response_queue,
                {"request_id": request_id, **_serialize_error(exc)},
            )

    def _handle(self, *, action: str, payload: dict[str, object]) -> dict[str, object]:
        """处理一条 gateway 事件。"""

        if action == "status":
            return {"state": "running"}
        if action == "shutdown":
            return {"state": "stopping"}
        if action == "deployment":
            if not self.deployment_project_id or payload.get("project_id") != self.deployment_project_id:
                raise InvalidRequestError("当前执行环境不允许控制部署")
            return self.gateway.deployment_action(**payload)
        if action == "infer":
            return _serialize_result(self.gateway.infer(_deserialize_request(payload)))
        if action == "infer_batch":
            return _serialize_batch_result(
                self.gateway.infer_batch(_deserialize_batch_request(payload))
            )
        raise InvalidRequestError(
            "PublishedInferenceGateway 收到未知事件", details={"action": action}
        )


def _validate_cold_image(request: PublishedInferenceRequest, deployment_service: object) -> None:
    """图片损坏时不改变部署期望状态。共享缓冲区不在控制面重复获取租约。"""
    from backend.service.application.models.inference.detection_inference_payloads import (
        _validate_image_bytes,
        require_image_file,
    )

    image = require_image_payload(request.image_payload)
    if image["transport_kind"] == IMAGE_TRANSPORT_STORAGE:
        require_image_file(deployment_service.dataset_storage, image["object_key"],
                           request.expected_project_id, decode=True)
    elif image["transport_kind"] == IMAGE_TRANSPORT_MEMORY:
        _validate_image_bytes(image_bytes=request.input_image_bytes, field_name="input_image_bytes",
                              image_payload=image)


def _build_prediction_request(
    *,
    task_type: str,
    request: PublishedInferenceRequest,
    normalized_image_payload: dict[str, object],
    deployment_service: object,
) -> (
    DetectionPredictionRequest
    | ClassificationPredictionRequest
    | SegmentationPredictionRequest
    | PosePredictionRequest
    | ObbPredictionRequest
):
    """把 PublishedInferenceRequest 转换为 task-native prediction request。"""

    validate_inference_parameters(task_type, request)
    transport_kind = str(normalized_image_payload.get("transport_kind") or "")
    if transport_kind == IMAGE_TRANSPORT_STORAGE:
        from backend.service.application.models.inference.detection_inference_payloads import (
            require_image_file,
        )

        require_image_file(deployment_service.dataset_storage, normalized_image_payload["object_key"],
                           request.expected_project_id)
    common_kwargs = _build_common_prediction_kwargs(
        request=request,
        normalized_image_payload=normalized_image_payload,
        transport_kind=transport_kind,
    )
    if task_type == DETECTION_TASK_TYPE:
        return DetectionPredictionRequest(
            **common_kwargs,
            score_threshold=_resolve_score_threshold(request.score_threshold),
        )
    if task_type == CLASSIFICATION_TASK_TYPE:
        return ClassificationPredictionRequest(
            **common_kwargs,
            top_k=_resolve_top_k(request.top_k),
        )
    if task_type == SEGMENTATION_TASK_TYPE:
        return SegmentationPredictionRequest(
            **common_kwargs,
            score_threshold=_resolve_score_threshold(request.score_threshold),
            mask_threshold=_resolve_mask_threshold(request.mask_threshold),
        )
    if task_type == POSE_TASK_TYPE:
        return PosePredictionRequest(
            **common_kwargs,
            score_threshold=_resolve_score_threshold(request.score_threshold),
            keypoint_confidence_threshold=_resolve_keypoint_confidence_threshold(
                request.keypoint_confidence_threshold
            ),
        )
    if task_type == OBB_TASK_TYPE:
        return ObbPredictionRequest(
            **common_kwargs,
            score_threshold=_resolve_score_threshold(request.score_threshold),
        )
    if task_type == ANOMALY_TASK_TYPE:
        # 异常检测推理严格只读模型版本或部署快照锁定的阈值，忽略 score_threshold
        margin = (
            float(request.gray_zone_margin)
            if isinstance(request.gray_zone_margin, int | float)
            and not isinstance(request.gray_zone_margin, bool)
            else 0.0
        )
        return AnomalyPredictionRequest(
            **common_kwargs,
            gray_zone_margin=max(0.0, margin),
        )
    raise InvalidRequestError(
        "PublishedInferenceGateway 当前不支持指定 task_type",
        details={"task_type": task_type, "supported": list(_SUPPORTED_TASK_TYPES)},
    )


def _build_common_prediction_kwargs(
    *,
    request: PublishedInferenceRequest,
    normalized_image_payload: dict[str, object],
    transport_kind: str,
) -> dict[str, object]:
    """构造 task-native prediction request 的公共输入字段。"""

    common_kwargs: dict[str, object] = {
        "save_result_image": request.save_result_image
        or request.return_preview_image_base64,
        "extra_options": dict(request.extra_options),
    }
    if transport_kind == IMAGE_TRANSPORT_MEMORY:
        if not request.input_image_bytes:
            raise InvalidRequestError(
                "memory image-ref 调用发布推理时缺少 input_image_bytes"
            )
        common_kwargs["input_image_bytes"] = request.input_image_bytes
        common_kwargs["input_image_payload"] = dict(normalized_image_payload)
        return common_kwargs
    if transport_kind == IMAGE_TRANSPORT_STORAGE:
        common_kwargs["input_uri"] = str(
            normalized_image_payload.get("object_key") or ""
        )
        return common_kwargs
    common_kwargs["input_image_payload"] = dict(normalized_image_payload)
    return common_kwargs


def _build_published_inference_result(
    *,
    task_type: str,
    deployment_instance_id: str,
    instance_id: str,
    execution_result: object,
) -> PublishedInferenceResult:
    """把 task-native execution result 转成 PublishedInferenceResult。"""

    common_kwargs = {
        "task_type": task_type,
        "deployment_instance_id": deployment_instance_id,
        "latency_ms": getattr(execution_result, "latency_ms", None),
        "image_width": int(getattr(execution_result, "image_width", 0) or 0),
        "image_height": int(getattr(execution_result, "image_height", 0) or 0),
        "metadata": {"instance_id": instance_id},
    }
    if task_type == DETECTION_TASK_TYPE:
        return PublishedInferenceResult(
            **common_kwargs,
            detections=tuple(
                serialize_detection(item)
                for item in getattr(execution_result, "detections", ())
            ),
            runtime_session_info=serialize_runtime_session_info(
                getattr(execution_result, "runtime_session_info")
            ),
        )
    if task_type == CLASSIFICATION_TASK_TYPE:
        top_category = getattr(execution_result, "top_category", None)
        return PublishedInferenceResult(
            **common_kwargs,
            categories=tuple(
                serialize_classification_category(item)
                for item in getattr(execution_result, "categories", ())
            ),
            top_category=(
                serialize_classification_category(top_category)
                if top_category is not None
                else None
            ),
            runtime_session_info=serialize_classification_runtime_session_info(
                getattr(execution_result, "runtime_session_info")
            ),
        )
    if task_type == SEGMENTATION_TASK_TYPE:
        return PublishedInferenceResult(
            **common_kwargs,
            instances=tuple(
                serialize_segmentation_instance(item)
                for item in getattr(execution_result, "instances", ())
            ),
            runtime_session_info=serialize_segmentation_runtime_session_info(
                getattr(execution_result, "runtime_session_info")
            ),
        )
    if task_type == POSE_TASK_TYPE:
        return PublishedInferenceResult(
            **common_kwargs,
            instances=tuple(
                serialize_pose_instance(item)
                for item in getattr(execution_result, "instances", ())
            ),
            runtime_session_info=serialize_pose_runtime_session_info(
                getattr(execution_result, "runtime_session_info")
            ),
        )
    if task_type == OBB_TASK_TYPE:
        return PublishedInferenceResult(
            **common_kwargs,
            instances=tuple(
                serialize_obb_instance(item)
                for item in getattr(execution_result, "instances", ())
            ),
            runtime_session_info=serialize_obb_runtime_session_info(
                getattr(execution_result, "runtime_session_info")
            ),
        )
    if task_type == ANOMALY_TASK_TYPE:
        session_info_obj = getattr(execution_result, "runtime_session_info", None)
        session_info_payload = (
            session_info_obj.to_payload()
            if hasattr(session_info_obj, "to_payload")
            else (dict(session_info_obj) if isinstance(session_info_obj, dict) else {})
        )
        preview_key = getattr(execution_result, "preview_object_key", None)
        preview_payload = (
            {"transport_kind": IMAGE_TRANSPORT_STORAGE, "object_key": str(preview_key)}
            if isinstance(preview_key, str) and preview_key.strip()
            else None
        )
        anomaly_payload: dict[str, object] = {
            **require_anomaly_decision(
                getattr(execution_result, "verdict", None),
                getattr(execution_result, "is_anomalous", None),
                getattr(execution_result, "anomaly_score", None),
                getattr(execution_result, "decision_threshold", None),
                getattr(execution_result, "pixel_threshold", None),
            ),
            "raw_score": float(getattr(execution_result, "raw_score", 0.0)),
            "gray_zone": bool(getattr(execution_result, "gray_zone", False)),
            "defect_regions": [
                dict(item)
                for item in getattr(execution_result, "defect_regions", ())
                if isinstance(item, dict)
            ],
            "heatmap_object_key": getattr(execution_result, "heatmap_object_key", None),
            "mask_object_key": getattr(execution_result, "mask_object_key", None),
            "preview_object_key": preview_key,
        }
        return PublishedInferenceResult(
            **common_kwargs,
            anomaly=anomaly_payload,
            preview_image_payload=preview_payload,
            runtime_session_info=session_info_payload,
        )
    raise InvalidRequestError(
        "PublishedInferenceGateway 当前不支持指定 task_type",
        details={"task_type": task_type, "supported": list(_SUPPORTED_TASK_TYPES)},
    )


def _normalize_task_type(task_type: object) -> str:
    """把 task_type 规范化为受支持值。"""

    if not isinstance(task_type, str) or not task_type.strip():
        raise InvalidRequestError("PublishedInferenceRequest 缺少 task_type")
    normalized_task_type = task_type.strip().lower()
    if normalized_task_type not in _SUPPORTED_TASK_TYPES:
        raise InvalidRequestError(
            "PublishedInferenceRequest 的 task_type 不受支持",
            details={"task_type": task_type, "supported": list(_SUPPORTED_TASK_TYPES)},
        )
    return normalized_task_type


def _resolve_score_threshold(value: object) -> float:
    """解析 score_threshold。"""

    if isinstance(value, bool):
        return _DEFAULT_SCORE_THRESHOLD
    if isinstance(value, int | float):
        return float(value)
    return _DEFAULT_SCORE_THRESHOLD


def _resolve_mask_threshold(value: object) -> float:
    """解析 mask_threshold。"""

    if isinstance(value, bool):
        return _DEFAULT_MASK_THRESHOLD
    if isinstance(value, int | float):
        return float(value)
    return _DEFAULT_MASK_THRESHOLD


def _resolve_top_k(value: object) -> int:
    """解析 top_k。"""

    if isinstance(value, bool) or not isinstance(value, int):
        return _DEFAULT_TOP_K
    return max(1, int(value))


def _resolve_keypoint_confidence_threshold(value: object) -> float:
    """解析 keypoint_confidence_threshold。"""

    if isinstance(value, bool):
        return _DEFAULT_KEYPOINT_CONFIDENCE_THRESHOLD
    if isinstance(value, int | float):
        return float(value)
    return _DEFAULT_KEYPOINT_CONFIDENCE_THRESHOLD


def request_fallback_id(process_config: object) -> str:
    """读取 process_config 的兜底标识。"""

    return str(getattr(process_config, "deployment_instance_id", ""))


def _is_process_stopped_error(exc: InvalidRequestError) -> bool:
    """判断推理失败是否由 deployment worker 在缓存期间退出导致。"""

    return str(exc) == "当前 deployment 进程尚未启动"


def _serialize_request(request: PublishedInferenceRequest) -> dict[str, object]:
    """把 PublishedInferenceRequest 转换为事件 payload。"""

    return asdict(request)


def _deserialize_request(payload: dict[str, object]) -> PublishedInferenceRequest:
    """从事件 payload 读取 PublishedInferenceRequest。"""

    task_type = payload.get("task_type")
    deployment_instance_id = payload.get("deployment_instance_id")
    image_payload = payload.get("image_payload")
    if not isinstance(task_type, str) or not task_type.strip():
        raise InvalidRequestError("PublishedInferenceRequest 缺少 task_type")
    if (
        not isinstance(deployment_instance_id, str)
        or not deployment_instance_id.strip()
    ):
        raise InvalidRequestError(
            "PublishedInferenceRequest 缺少 deployment_instance_id"
        )
    if not isinstance(image_payload, dict):
        raise InvalidRequestError("PublishedInferenceRequest 缺少 image_payload")
    input_image_bytes = payload.get("input_image_bytes")
    if input_image_bytes is not None and not isinstance(input_image_bytes, bytes):
        raise InvalidRequestError(
            "PublishedInferenceRequest input_image_bytes 必须是 bytes"
        )
    trace_id = payload.get("trace_id")
    return PublishedInferenceRequest(
        task_type=_normalize_task_type(task_type),
        deployment_instance_id=deployment_instance_id.strip(),
        expected_project_id=payload.get("expected_project_id"),
        image_payload=dict(image_payload),
        input_image_bytes=input_image_bytes,
        # 保留原始类型，避免将布尔阈值或小数 top_k 强制转换成合法参数。
        score_threshold=payload.get("score_threshold"),
        top_k=payload.get("top_k"),
        mask_threshold=payload.get("mask_threshold"),
        keypoint_confidence_threshold=payload.get("keypoint_confidence_threshold"),
        gray_zone_margin=payload.get("gray_zone_margin"),
        auto_start_process=bool(payload.get("auto_start_process") is True),
        runtime_mode=str(payload.get("runtime_mode") or "sync"),
        save_result_image=bool(payload.get("save_result_image") is True),
        return_preview_image_base64=bool(
            payload.get("return_preview_image_base64") is True
        ),
        extra_options=dict(
            payload.get("extra_options")
            if isinstance(payload.get("extra_options"), dict)
            else {}
        ),
        trace_id=trace_id.strip()
        if isinstance(trace_id, str) and trace_id.strip()
        else None,
        execution_scope_id=(
            str(payload["execution_scope_id"]).strip()
            if isinstance(payload.get("execution_scope_id"), str)
            and str(payload["execution_scope_id"]).strip()
            else None
        ),
    )


def _validate_batch_request(
    request: PublishedInferenceBatchRequest,
) -> tuple[PublishedInferenceRequest, ...]:
    """校验 Batch 数量以及所有 item 的部署和参数一致性。"""

    requests = tuple(request.requests)
    if not requests:
        raise InvalidRequestError("PublishedInferenceBatchRequest 至少需要 1 个请求")
    if len(requests) > MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS:
        raise InvalidRequestError(
            "PublishedInferenceBatchRequest 请求数量超过上限",
            details={
                "count": len(requests),
                "max_count": MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS,
            },
        )
    expected_signature = _build_batch_request_signature(requests[0])
    for item_index, item_request in enumerate(requests):
        if item_request.save_result_image or item_request.return_preview_image_base64:
            raise InvalidRequestError(
                "PublishedInferenceBatchRequest 当前不支持结果预览图",
                details={"item_index": item_index},
            )
        if _build_batch_request_signature(item_request) != expected_signature:
            raise InvalidRequestError(
                "PublishedInferenceBatchRequest 的部署和推理参数必须完全一致",
                details={"item_index": item_index},
            )
    return requests


def _build_batch_request_signature(
    request: PublishedInferenceRequest,
) -> tuple[object, ...]:
    """构造不包含图片输入的 Batch 公共参数签名。"""

    # 异常检测批处理每张图使用独立 artifact_object_prefix，不参与公共参数一致性比对。
    normalized_extra_options = {
        key: value
        for key, value in request.extra_options.items()
        if key != "artifact_object_prefix"
    }
    return (
        _normalize_task_type(request.task_type),
        request.deployment_instance_id.strip(),
        request.score_threshold,
        request.top_k,
        request.mask_threshold,
        request.keypoint_confidence_threshold,
        request.gray_zone_margin,
        request.auto_start_process,
        request.runtime_mode.strip().lower(),
        request.save_result_image,
        request.return_preview_image_base64,
        normalized_extra_options,
        request.trace_id,
        request.execution_scope_id,
        request.expected_project_id,
    )


def _serialize_batch_request(
    request: PublishedInferenceBatchRequest,
) -> dict[str, object]:
    """把 PublishedInferenceBatchRequest 转换为事件 payload。"""

    return {"requests": [_serialize_request(item) for item in request.requests]}


def _deserialize_batch_request(
    payload: dict[str, object],
) -> PublishedInferenceBatchRequest:
    """从事件 payload 读取 PublishedInferenceBatchRequest。"""

    raw_requests = payload.get("requests")
    if not isinstance(raw_requests, list):
        raise InvalidRequestError("PublishedInferenceBatchRequest 缺少 requests")
    requests: list[PublishedInferenceRequest] = []
    for item_index, raw_request in enumerate(raw_requests):
        if not isinstance(raw_request, dict):
            raise InvalidRequestError(
                "PublishedInferenceBatchRequest item 必须是 object",
                details={"item_index": item_index},
            )
        try:
            requests.append(_deserialize_request(raw_request))
        except ServiceError as error:
            error.details.setdefault("item_index", item_index)
            raise
    batch_request = PublishedInferenceBatchRequest(requests=tuple(requests))
    _validate_batch_request(batch_request)
    return batch_request


def _serialize_result(result: PublishedInferenceResult) -> dict[str, object]:
    """把 PublishedInferenceResult 转换为事件 payload。"""

    return asdict(result)


def _deserialize_result(payload: dict[str, object]) -> PublishedInferenceResult:
    """从事件 payload 读取 PublishedInferenceResult。"""

    top_category = payload.get("top_category")
    return PublishedInferenceResult(
        task_type=_normalize_task_type(payload.get("task_type")),
        deployment_instance_id=str(payload.get("deployment_instance_id") or ""),
        latency_ms=float(payload["latency_ms"])
        if payload.get("latency_ms") is not None
        else None,
        image_width=int(payload.get("image_width") or 0),
        image_height=int(payload.get("image_height") or 0),
        detections=tuple(
            dict(item)
            for item in payload.get("detections", ())
            if isinstance(item, dict)
        ),
        categories=tuple(
            dict(item)
            for item in payload.get("categories", ())
            if isinstance(item, dict)
        ),
        top_category=dict(top_category) if isinstance(top_category, dict) else None,
        instances=tuple(
            dict(item)
            for item in payload.get("instances", ())
            if isinstance(item, dict)
        ),
        anomaly=dict(payload["anomaly"])
        if isinstance(payload.get("anomaly"), dict)
        else None,
        preview_image_payload=dict(payload["preview_image_payload"])
        if isinstance(payload.get("preview_image_payload"), dict)
        else None,
        runtime_session_info=dict(
            payload.get("runtime_session_info")
            if isinstance(payload.get("runtime_session_info"), dict)
            else {}
        ),
        metadata=dict(
            payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        ),
    )


def _serialize_batch_result(
    result: PublishedInferenceBatchResult,
) -> dict[str, object]:
    """把 PublishedInferenceBatchResult 转换为事件 payload。"""

    return {
        "task_type": result.task_type,
        "deployment_instance_id": result.deployment_instance_id,
        "instance_id": result.instance_id,
        "batch_latency_ms": result.batch_latency_ms,
        "results": [_serialize_result(item) for item in result.results],
        "metadata": dict(result.metadata),
    }


def _deserialize_batch_result(
    payload: dict[str, object],
) -> PublishedInferenceBatchResult:
    """从事件 payload 读取 PublishedInferenceBatchResult。"""

    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise ServiceConfigurationError(
            "PublishedInferenceBatchResult 缺少 results"
        )
    results: list[PublishedInferenceResult] = []
    for item_index, item in enumerate(raw_results):
        if not isinstance(item, dict):
            raise ServiceConfigurationError(
                "PublishedInferenceBatchResult item 必须是 object",
                details={"item_index": item_index},
            )
        results.append(_deserialize_result(item))
    return PublishedInferenceBatchResult(
        task_type=_normalize_task_type(payload.get("task_type")),
        deployment_instance_id=str(payload.get("deployment_instance_id") or ""),
        instance_id=str(payload.get("instance_id") or ""),
        batch_latency_ms=float(payload.get("batch_latency_ms") or 0.0),
        results=tuple(results),
        metadata=dict(
            payload.get("metadata")
            if isinstance(payload.get("metadata"), dict)
            else {}
        ),
    )


def _merge_inference_result_timings(
    result: PublishedInferenceResult,
    timings: dict[str, object],
) -> PublishedInferenceResult:
    """把 gateway 阶段耗时合并到推理结果 metadata.timings。"""

    metadata = dict(result.metadata)
    existing_timings = metadata.get("timings")
    merged_timings = (
        dict(existing_timings) if isinstance(existing_timings, dict) else {}
    )
    for key, value in timings.items():
        if value is None:
            continue
        merged_timings[key] = value
    metadata["timings"] = merged_timings
    return replace(result, metadata=metadata)


def _elapsed_ms(started_at: float) -> float:
    """把 perf_counter 起点转换成毫秒耗时。"""

    return round((perf_counter() - started_at) * 1000.0, 3)


def _deserialize_control_response(
    response: object, *, action: str, request_id: str
) -> dict[str, object]:
    """把 gateway 事件响应转换为稳定 payload。"""

    if not isinstance(response, dict):
        raise ServiceConfigurationError(
            "PublishedInferenceGateway 返回了无效响应", details={"action": action}
        )
    if response.get("request_id") != request_id:
        raise ServiceConfigurationError(
            "PublishedInferenceGateway 返回了不匹配的事件响应",
            details={
                "action": action,
                "request_id": request_id,
                "response_request_id": response.get("request_id"),
            },
        )
    if response.get("ok") is True:
        payload = response.get("payload")
        return dict(payload) if isinstance(payload, dict) else {}
    error_payload = (
        response.get("error") if isinstance(response.get("error"), dict) else {}
    )
    error_code = str(error_payload.get("code") or "service_configuration_error")
    error_message = str(
        error_payload.get("message") or "PublishedInferenceGateway 请求失败"
    )
    error_details = (
        error_payload.get("details")
        if isinstance(error_payload.get("details"), dict)
        else {}
    )
    error_status_code = error_payload.get("status_code")
    if isinstance(error_status_code, bool) or not isinstance(error_status_code, int):
        error_status_code = 500
    raise ServiceError(
        error_message,
        code=error_code,
        status_code=error_status_code,
        details=error_details,
    )


def _serialize_error(error: Exception) -> dict[str, object]:
    """把异常转换为 gateway 事件响应。"""

    return {
        "ok": False,
        "error": {
            "code": getattr(error, "code", "service_configuration_error"),
            "message": getattr(error, "message", str(error) or type(error).__name__),
            "status_code": getattr(error, "status_code", 500),
            "details": getattr(error, "details", {"error_type": type(error).__name__}),
        },
    }


def _safe_put(queue: Any, message: dict[str, object]) -> None:
    """向 gateway 队列发送消息并忽略关闭期噪音。"""

    try:
        queue.put(message)
    except Exception:
        pass
