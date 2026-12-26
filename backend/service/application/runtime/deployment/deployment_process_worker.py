"""deployment 子进程执行入口。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import monotonic

from backend.service.application.runtime.support.onnx_session import configure_deployment_threads
from backend.bootstrap.core import report_startup_phase
from dataclasses import dataclass, field
from functools import partial
import multiprocessing
import logging
import os
import sys
from threading import Event, Lock, Thread
from typing import Any, Callable, Iterator

from backend.contracts.buffers import BufferLease, BufferRef, FrameRef
from backend.nodes.runtime_support import (
    IMAGE_TRANSPORT_BUFFER,
    IMAGE_TRANSPORT_FRAME,
    IMAGE_TRANSPORT_MEMORY,
    require_image_payload,
)
from backend.runtime.processes import configure_managed_child_signals
from backend.service.application.errors import (
    DeploymentInferenceBusyError,
    InvalidRequestError,
    ServiceError,
    ServiceConfigurationError,
)
from backend.service.application.local_buffers import (
    DirectMmapLocalBufferReader,
    DirectMmapLocalBufferWriter,
    LocalBufferBrokerClient,
    LocalBufferBrokerEventChannel,
)
from backend.service.application.runtime.deployment.deployment_process_settings import (
    DeploymentProcessSupervisorConfig,
)
from backend.service.application.runtime.deployment.deployment_runtime_pool import (
    DeploymentRuntimePool,
    DeploymentRuntimePoolConfig,
    MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS,
)
from backend.service.application.runtime.deployment.inference_threads import InferenceThreads
from backend.service.application.runtime.support.safe_counter import (
    SafeCounterState,
    increment_safe_counter,
    snapshot_safe_counter,
)
from backend.service.application.runtime.tasks.task_prediction_runtime import (
    PredictionRequest,
    build_dummy_prediction_request,
    build_prediction_request_from_payload,
    detect_prediction_preview_media_type,
    replace_prediction_request_inputs,
    serialize_prediction_execution_result,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)


@dataclass(frozen=True)
class _DeploymentWarmupBehavior:
    """描述 deployment 子进程内实际生效的 warmup 与 keep-warm 行为。

    字段：
    - warmup_dummy_inference_count：显式 warmup 时追加执行的 dummy infer 次数。
    - warmup_dummy_image_size：dummy infer 使用的最小图片尺寸。
    - keep_warm_enabled：是否启用 keep-warm 后台线程。
    - keep_warm_interval_seconds：keep-warm 连续 dummy infer 的最小间隔秒数。
    - keep_warm_yield_timeout_seconds：控制面和真实请求等待 keep-warm 当前一轮让出的最长秒数。
    """

    warmup_dummy_inference_count: int
    warmup_dummy_image_size: tuple[int, int]
    keep_warm_enabled: bool
    keep_warm_interval_seconds: float
    keep_warm_yield_timeout_seconds: float


@dataclass
class _KeepWarmState:
    """描述 keep-warm 后台线程的运行状态。

    字段：
    - dummy_request：keep-warm 复用的最小推理请求。
    - stop_event：通知后台线程退出的事件。
    - pause_event：存在真实请求或控制面操作时阻止新一轮 keep-warm 启动。
    - idle_event：当前是否没有 keep-warm dummy infer 正在执行。
    - activated_event：只有在完成一次真实 warmup 或真实推理后才允许 keep-warm 开始循环。
    - real_request_count：当前正在执行的真实推理请求数量。
    - control_pause_count：当前持有的控制面暂停次数。
    - success_counter：keep-warm 成功完成的 dummy infer 安全计数器。
    - error_counter：keep-warm 执行失败次数安全计数器。
    - last_error：最近一次 keep-warm 失败错误。
    - thread：后台线程句柄。
    - lock：并发更新内部计数的互斥锁。
    """

    dummy_request: PredictionRequest
    stop_event: Event = field(default_factory=Event)
    pause_event: Event = field(default_factory=Event)
    idle_event: Event = field(default_factory=Event)
    activated_event: Event = field(default_factory=Event)
    real_request_count: int = 0
    control_pause_count: int = 0
    success_counter: SafeCounterState = field(default_factory=SafeCounterState)
    error_counter: SafeCounterState = field(default_factory=SafeCounterState)
    last_error: str | None = None
    thread: Thread | None = None
    lock: Lock = field(default_factory=Lock, repr=False)

    def __post_init__(self) -> None:
        """初始化 keep-warm 状态默认值。"""

        self.idle_event.set()


@dataclass
class _LocalBufferBrokerRuntimeHealth:
    """描述 deployment worker 内 LocalBufferBroker 调用健康状态。

    字段：
    - connected：当前 worker 是否持有 broker client。
    - channel_id：当前 broker client channel id。
    - buffer_input_count：通过 BufferRef 读取输入的次数。
    - frame_input_count：通过 FrameRef 读取输入的次数。
    - error_count：读取 broker 输入失败次数。
    - last_error：最近一次 broker 输入错误。
    - lock：并发更新计数的互斥锁。
    """

    connected: bool
    channel_id: str | None
    buffer_input_count: int = 0
    frame_input_count: int = 0
    error_count: int = 0
    last_error: str | None = None
    lock: Lock = field(default_factory=Lock, repr=False)


_LocalBufferReader = (
    LocalBufferBrokerClient | DirectMmapLocalBufferReader
)
_LocalBufferWriter = (
    LocalBufferBrokerClient | DirectMmapLocalBufferWriter
)

_PARENT_PROCESS_POLL_SECONDS = 0.5


def run_deployment_process_worker(
    *,
    config: Any,
    dataset_storage_root_dir: str,
    request_queue: Any,
    response_queue: Any,
    operator_thread_count: int,
    supervisor_settings: dict[str, object] | None = None,
    local_buffer_broker_event_channel: LocalBufferBrokerEventChannel | None = None,
    local_buffer_direct_reader_settings: dict[str, object] | None = None,
) -> None:
    """运行单个 deployment 的子进程工作循环。

    参数：
    - config：当前 deployment 进程绑定的稳定配置。
    - dataset_storage_root_dir：本地文件存储根目录。
    - request_queue：父进程发送控制命令与推理请求的队列。
    - response_queue：子进程回传控制结果与推理结果的队列。
    - operator_thread_count：子进程内部推理库允许使用的算子线程数。
    - supervisor_settings：deployment supervisor 默认行为配置。
    - local_buffer_broker_event_channel：可选的 LocalBufferBroker 事件通道。
    - local_buffer_direct_reader_settings：跨独立 daemon 时使用的只读 mmap 配置。
    """

    configure_managed_child_signals()
    parent_watchdog_stop_event = Event()
    parent_watchdog_thread = Thread(
        target=_run_deployment_parent_watchdog,
        kwargs={
            "parent_process": multiprocessing.parent_process(),
            "stop_event": parent_watchdog_stop_event,
        },
        name=f"deployment-parent-watchdog-{os.getpid()}",
        daemon=True,
    )
    parent_watchdog_thread.start()
    response_queue.put({"bootstrap_phase": "operator-threads"})
    threads_started = monotonic()
    _configure_process_threads(
        operator_thread_count,
        runtime_backend=config.runtime_target.runtime_backend,
        model_type=config.runtime_target.model_type,
    )
    report_startup_phase(f"deployment.{os.getpid()}.operator-threads", threads_started)
    response_queue.put({"bootstrap_phase": "runtime-init"})
    local_buffer_reader = _build_local_buffer_reader(
        local_buffer_broker_event_channel,
        direct_reader_settings=local_buffer_direct_reader_settings,
    )
    local_buffer_writer = _build_local_buffer_writer(
        local_buffer_reader,
        direct_writer_settings=local_buffer_direct_reader_settings,
    )
    local_buffer_health = _build_local_buffer_health(local_buffer_reader)
    dataset_storage = LocalDatasetStorage(
        DatasetStorageSettings(root_dir=dataset_storage_root_dir)
    )
    # 仅子进程使用本机编译缓存，不能写入模型目录或跨机器打包。
    os.environ.setdefault(
        "AMVISION_OPENVINO_CACHE_DIR",
        str(Path(dataset_storage_root_dir).resolve().parent / "cache" / "openvino"),
    )
    runtime_pool = DeploymentRuntimePool(dataset_storage=dataset_storage)
    effective_runtime_configuration = (
        config.effective_runtime_configuration or config.runtime_configuration
    )
    runtime_pool_config = DeploymentRuntimePoolConfig(
        deployment_instance_id=config.deployment_instance_id,
        runtime_target=config.runtime_target,
        runtime_configuration=effective_runtime_configuration,
        requested_runtime_configuration=config.runtime_configuration,
    )
    runtime_pool.ensure_deployment(runtime_pool_config)
    inference_threads = InferenceThreads(
        count=max(1, config.instance_count), name=f"deployment-infer-{config.deployment_instance_id}"
    )
    behavior = _resolve_warmup_behavior(
        config=config, supervisor_settings=supervisor_settings
    )
    task_type = config.runtime_target.task_type
    dummy_request: PredictionRequest | None = None
    if behavior.warmup_dummy_inference_count > 0 or behavior.keep_warm_enabled:
        dummy_request = _build_dummy_inference_request(
            task_type,
            behavior.warmup_dummy_image_size,
        )
    keep_warm_state: _KeepWarmState | None = None
    if behavior.keep_warm_enabled and dummy_request is not None:
        keep_warm_state = _start_keep_warm_thread(
            runtime_pool=runtime_pool,
            runtime_pool_config=runtime_pool_config,
            dummy_request=dummy_request,
            behavior=behavior,
        )

    response_queue.put({"bootstrap_phase": "accepting-commands"})
    while True:
        message = request_queue.get()
        if not isinstance(message, dict):
            continue
        request_id = str(message.get("request_id") or "")
        action = str(message.get("action") or "")
        payload = (
            message.get("payload") if isinstance(message.get("payload"), dict) else {}
        )

        if action == "shutdown":
            _stop_keep_warm_thread(
                keep_warm_state=keep_warm_state,
                timeout_seconds=behavior.keep_warm_yield_timeout_seconds,
            )
            if not inference_threads.close(timeout=behavior.keep_warm_yield_timeout_seconds):
                _put_error_response(
                    response_queue=response_queue, request_id=request_id,
                    error=ServiceConfigurationError("deployment 在途推理尚未退出，不能释放模型和 mmap"),
                )
                continue
            parent_watchdog_stop_event.set()
            parent_watchdog_thread.join(timeout=1.0)
            runtime_pool.close_deployment(config.deployment_instance_id)
            if local_buffer_reader is not None:
                local_buffer_reader.close()
            if (
                local_buffer_writer is not None
                and local_buffer_writer is not local_buffer_reader
            ):
                local_buffer_writer.close()
            _put_ok_response(
                response_queue=response_queue,
                request_id=request_id,
                payload={"state": "stopped", "process_id": os.getpid()},
            )
            return

        if action == "start":
            _put_ok_response(
                response_queue=response_queue,
                request_id=request_id,
                payload=_serialize_health_with_keep_warm(
                    health=runtime_pool.get_health(runtime_pool_config),
                    behavior=behavior,
                    keep_warm_state=keep_warm_state,
                    local_buffer_reader=local_buffer_reader,
                    local_buffer_health=local_buffer_health,
                ),
            )
            continue

        if action == "warmup":
            try:
                try:
                    response_queue.put({"request_id": request_id, "progress": "keep-warm-pause"})
                    _acquire_keep_warm_control_pause(
                        keep_warm_state=keep_warm_state,
                        deployment_instance_id=config.deployment_instance_id,
                        action=action,
                        timeout_seconds=behavior.keep_warm_yield_timeout_seconds,
                    )
                    response_queue.put({"request_id": request_id, "progress": "model-load"})
                    load_started = monotonic()
                    runtime_pool.warmup_deployment(runtime_pool_config)
                    report_startup_phase(f"deployment.{os.getpid()}.model-load", load_started)
                    if dummy_request is not None and behavior.warmup_dummy_inference_count:
                        warmup_started = monotonic()
                        _run_dummy_warmup_passes(
                            runtime_pool=runtime_pool,
                            runtime_pool_config=runtime_pool_config,
                            dummy_request=dummy_request,
                            count=behavior.warmup_dummy_inference_count,
                            on_pass=lambda index: response_queue.put({
                                "request_id": request_id,
                                "progress": f"dummy-inference {index}/{behavior.warmup_dummy_inference_count}",
                            }),
                        )
                        report_startup_phase(f"deployment.{os.getpid()}.warmup", warmup_started)
                    response_queue.put({"request_id": request_id, "progress": "health"})
                    _activate_keep_warm(keep_warm_state)
                finally:
                    _release_keep_warm_control_pause(keep_warm_state)
                _put_ok_response(
                    response_queue=response_queue,
                    request_id=request_id,
                    payload=_serialize_health_with_keep_warm(
                        health=runtime_pool.get_health(runtime_pool_config),
                        behavior=behavior,
                        keep_warm_state=keep_warm_state,
                        local_buffer_reader=local_buffer_reader,
                        local_buffer_health=local_buffer_health,
                    ),
                )
            except Exception as error:
                _put_error_response(
                    response_queue=response_queue, request_id=request_id, error=error
                )
            continue

        if action == "health":
            try:
                _put_ok_response(
                    response_queue=response_queue,
                    request_id=request_id,
                    payload=_serialize_health_with_keep_warm(
                        health=runtime_pool.get_health(runtime_pool_config),
                        behavior=behavior,
                        keep_warm_state=keep_warm_state,
                        local_buffer_reader=local_buffer_reader,
                        local_buffer_health=local_buffer_health,
                    ),
                )
            except Exception as error:
                _put_error_response(
                    response_queue=response_queue, request_id=request_id, error=error
                )
            continue

        if action == "reset":
            try:
                try:
                    _acquire_keep_warm_control_pause(
                        keep_warm_state=keep_warm_state,
                        deployment_instance_id=config.deployment_instance_id,
                        action=action,
                        timeout_seconds=behavior.keep_warm_yield_timeout_seconds,
                    )
                    _deactivate_keep_warm(keep_warm_state)
                    health = runtime_pool.reset_deployment(runtime_pool_config)
                finally:
                    _release_keep_warm_control_pause(keep_warm_state)
                _put_ok_response(
                    response_queue=response_queue,
                    request_id=request_id,
                    payload=_serialize_health_with_keep_warm(
                        health=health,
                        behavior=behavior,
                        keep_warm_state=keep_warm_state,
                        local_buffer_reader=local_buffer_reader,
                        local_buffer_health=local_buffer_health,
                    ),
                )
            except Exception as error:
                _put_error_response(
                    response_queue=response_queue, request_id=request_id, error=error
                )
            continue

        if action in {"infer", "infer_batch"}:
            if keep_warm_state is not None:
                _begin_real_inference(keep_warm_state)
                yielded = keep_warm_state.idle_event.wait(
                    timeout=max(0.05, behavior.keep_warm_yield_timeout_seconds)
                )
                if not yielded:
                    _finish_real_inference(keep_warm_state)
                    _put_error_response(
                        response_queue=response_queue,
                        request_id=request_id,
                        error=DeploymentInferenceBusyError(
                            "当前 deployment keep-warm 尚未让出推理实例",
                            details={
                                "deployment_instance_id": config.deployment_instance_id,
                                "action": action,
                            },
                        ),
                    )
                    continue
            accepted = inference_threads.try_submit(partial(
                _run_inference_batch_request if action == "infer_batch" else _run_inference_request,
                response_queue=response_queue,
                request_id=request_id,
                runtime_pool=runtime_pool,
                runtime_pool_config=runtime_pool_config,
                payload=payload,
                local_buffer_reader=local_buffer_reader,
                local_buffer_writer=local_buffer_writer,
                local_buffer_health=local_buffer_health,
                dataset_storage=dataset_storage,
                keep_warm_state=keep_warm_state,
            ))
            if not accepted:
                if keep_warm_state is not None:
                    _finish_real_inference(keep_warm_state)
                _put_error_response(
                    response_queue=response_queue,
                    request_id=request_id,
                    error=DeploymentInferenceBusyError(
                        "当前 deployment 推理实例已满载",
                        details={
                            "deployment_instance_id": config.deployment_instance_id,
                            "instance_count": config.instance_count,
                        },
                    ),
                )
                continue
            continue

        _put_error_response(
            response_queue=response_queue,
            request_id=request_id,
            error=InvalidRequestError(
                "deployment 子进程收到未知命令",
                details={"action": action},
            ),
        )


def _run_inference_request(
    *,
    response_queue: Any,
    request_id: str,
    runtime_pool: DeploymentRuntimePool,
    runtime_pool_config: DeploymentRuntimePoolConfig,
    payload: dict[str, object],
    local_buffer_reader: _LocalBufferReader | None,
    local_buffer_writer: _LocalBufferWriter | None,
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
    dataset_storage: LocalDatasetStorage,
    keep_warm_state: _KeepWarmState | None,
) -> None:
    """在常驻推理槽线程中执行一次 deployment 推理请求。"""

    try:
        with _build_prediction_request(
            payload=payload,
            local_buffer_reader=local_buffer_reader,
            local_buffer_health=local_buffer_health,
        ) as prediction_request:
            execution = runtime_pool.run_inference(
                config=runtime_pool_config,
                request=prediction_request,
            )
        task_type = runtime_pool_config.runtime_target.task_type
        preview_image_bytes = execution.execution_result.preview_image_bytes
        preview_image_transfer: dict[str, object] | None = None
        if preview_image_bytes is not None:
            lease_payload = payload.get("preview_output_lease")
            object_key = payload.get("preview_output_object_key")
            if isinstance(lease_payload, dict) and isinstance(object_key, str):
                raise ServiceConfigurationError(
                    "结果图片不能同时写入 LocalBuffer 和 ObjectStore"
                )
            media_type = detect_prediction_preview_media_type(preview_image_bytes)
            if isinstance(object_key, str) and object_key.strip():
                normalized_object_key = object_key.strip()
                dataset_storage.write_bytes(
                    normalized_object_key,
                    preview_image_bytes,
                )
                preview_image_transfer = {
                    "object_key": normalized_object_key,
                    "size": len(preview_image_bytes),
                    "media_type": media_type,
                }
            else:
                if not isinstance(lease_payload, dict):
                    raise ServiceConfigurationError(
                        "结果图片请求缺少预分配 LocalBuffer lease 或 ObjectStore key"
                    )
                if local_buffer_writer is None:
                    raise ServiceConfigurationError(
                        "deployment worker 缺少 LocalBuffer 结果写入能力"
                    )
                lease = BufferLease.model_validate(lease_payload)
                local_buffer_writer.write_lease_bytes(
                    lease=lease,
                    content=preview_image_bytes,
                )
                preview_image_transfer = {
                    "size": len(preview_image_bytes),
                    "media_type": media_type,
                }
        _put_ok_response(
            response_queue=response_queue,
            request_id=request_id,
            payload={
                "instance_id": execution.instance_id,
                "execution_result": serialize_prediction_execution_result(
                    task_type=task_type,
                    execution_result=execution.execution_result,
                ),
                "preview_image_transfer": preview_image_transfer,
            },
        )
    except Exception as error:
        _put_error_response(
            response_queue=response_queue, request_id=request_id, error=error
        )
    finally:
        _finish_real_inference(keep_warm_state)


def _run_inference_batch_request(
    *,
    response_queue: Any,
    request_id: str,
    runtime_pool: DeploymentRuntimePool,
    runtime_pool_config: DeploymentRuntimePoolConfig,
    payload: dict[str, object],
    local_buffer_reader: _LocalBufferReader | None,
    local_buffer_writer: _LocalBufferWriter | None,
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
    dataset_storage: LocalDatasetStorage,
    keep_warm_state: _KeepWarmState | None,
) -> None:
    """在一个 worker 线程和一个实例槽位中执行完整有序批次。"""

    del local_buffer_writer, dataset_storage
    try:
        with _build_prediction_requests(
            payload=payload,
            local_buffer_reader=local_buffer_reader,
            local_buffer_health=local_buffer_health,
        ) as prediction_requests:
            execution = runtime_pool.run_inference_batch(
                config=runtime_pool_config,
                requests=prediction_requests,
            )
        task_type = runtime_pool_config.runtime_target.task_type
        _put_ok_response(
            response_queue=response_queue,
            request_id=request_id,
            payload={
                "instance_id": execution.instance_id,
                "execution_results": [
                    serialize_prediction_execution_result(
                        task_type=task_type,
                        execution_result=execution_result,
                    )
                    for execution_result in execution.execution_results
                ],
            },
        )
    except Exception as error:
        _put_error_response(
            response_queue=response_queue,
            request_id=request_id,
            error=error,
        )
    finally:
        _finish_real_inference(keep_warm_state)


@contextmanager
def _build_prediction_requests(
    *,
    payload: dict[str, object],
    local_buffer_reader: _LocalBufferReader | None,
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
) -> Iterator[tuple[PredictionRequest, ...]]:
    """解析批量请求并在整个批次期间保持所有 mmap reader guard。"""

    task_type = _require_payload_str(payload, "task_type")
    raw_requests = payload.get("prediction_requests")
    if not isinstance(raw_requests, list) or not raw_requests:
        raise InvalidRequestError("批量推理至少需要 1 个 prediction_request")
    if len(raw_requests) > MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS:
        raise InvalidRequestError(
            "批量推理请求数量超过上限",
            details={
                "count": len(raw_requests),
                "max_count": MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS,
            },
        )

    with ExitStack() as stack:
        prediction_requests: list[PredictionRequest] = []
        for item_index, raw_request in enumerate(raw_requests):
            if not isinstance(raw_request, dict):
                raise InvalidRequestError(
                    "批量推理 prediction_request 必须是 object",
                    details={"item_index": item_index},
                )
            try:
                prediction_requests.append(
                    stack.enter_context(
                        _build_prediction_request(
                            payload={
                                "task_type": task_type,
                                "prediction_request": raw_request,
                            },
                            local_buffer_reader=local_buffer_reader,
                            local_buffer_health=local_buffer_health,
                        )
                    )
                )
            except ServiceError as error:
                error.details.setdefault("item_index", item_index)
                raise
        yield tuple(prediction_requests)


@contextmanager
def _build_prediction_request(
    *,
    payload: dict[str, object],
    local_buffer_reader: _LocalBufferReader | None,
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
) -> Iterator[PredictionRequest]:
    """把 deployment worker 控制 payload 转换为预测请求。"""

    task_type = _require_payload_str(payload, "task_type")
    prediction_request = build_prediction_request_from_payload(
        task_type=task_type,
        payload=_read_payload_dict(payload, "prediction_request"),
    )
    image_payload = getattr(prediction_request, "input_image_payload", None)
    if not isinstance(image_payload, dict) or not image_payload:
        yield prediction_request
        return
    normalized_payload = require_image_payload(image_payload)
    transport_kind = str(normalized_payload.get("transport_kind") or "")
    if transport_kind not in {IMAGE_TRANSPORT_BUFFER, IMAGE_TRANSPORT_FRAME}:
        if transport_kind == IMAGE_TRANSPORT_MEMORY:
            raise InvalidRequestError(
                "deployment worker 不支持 execution memory image-ref"
            )
        raise InvalidRequestError(
            "deployment worker 收到不支持的 image-ref transport_kind"
        )
    if local_buffer_reader is None:
        raise ServiceConfigurationError("deployment worker 缺少 LocalBufferBroker reader")
    ref = (
        BufferRef.model_validate(normalized_payload.get("buffer_ref"))
        if transport_kind == IMAGE_TRANSPORT_BUFFER
        else FrameRef.model_validate(normalized_payload.get("frame_ref"))
    )
    acquire = (
        local_buffer_reader.acquire_buffer_ref_view
        if transport_kind == IMAGE_TRANSPORT_BUFFER
        else local_buffer_reader.acquire_frame_ref_view
    )
    reader_guard = acquire(ref)
    try:
        content = reader_guard.__enter__()
    except Exception as exc:
        _record_local_buffer_error(local_buffer_health, exc)
        raise
    _record_local_buffer_input(
        local_buffer_health,
        transport_kind=transport_kind,
    )
    try:
        yield replace_prediction_request_inputs(
            request=prediction_request,
            input_uri=None,
            input_image_bytes=content,
            input_image_payload=normalized_payload,
        )
    except BaseException as exc:
        try:
            suppressed = reader_guard.__exit__(type(exc), exc, exc.__traceback__)
        except Exception as exit_error:
            _record_local_buffer_error(local_buffer_health, exit_error)
            raise
        if not suppressed:
            raise
    else:
        try:
            reader_guard.__exit__(None, None, None)
        except Exception as exc:
            _record_local_buffer_error(local_buffer_health, exc)
            raise


def _resolve_input_image_payload(
    *,
    image_payload: dict[str, object],
    local_buffer_reader: _LocalBufferReader | None,
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
) -> tuple[
    str | None,
    bytes | bytearray | memoryview | None,
    dict[str, object] | None,
]:
    """把 image-ref payload 解析为 deployment runtime pool 可读的输入。"""

    normalized_payload = require_image_payload(image_payload)
    transport_kind = str(normalized_payload.get("transport_kind") or "")
    if transport_kind == IMAGE_TRANSPORT_BUFFER:
        if local_buffer_reader is None:
            raise ServiceConfigurationError(
                "deployment worker 缺少 LocalBufferBroker reader"
            )
        buffer_ref = BufferRef.model_validate(normalized_payload.get("buffer_ref"))
        try:
            content = local_buffer_reader.read_buffer_ref(buffer_ref)
            _record_local_buffer_input(
                local_buffer_health, transport_kind=IMAGE_TRANSPORT_BUFFER
            )
            return None, content, normalized_payload
        except Exception as exc:
            _record_local_buffer_error(local_buffer_health, exc)
            raise
    if transport_kind == IMAGE_TRANSPORT_FRAME:
        if local_buffer_reader is None:
            raise ServiceConfigurationError(
                "deployment worker 缺少 LocalBufferBroker reader"
            )
        frame_ref = FrameRef.model_validate(normalized_payload.get("frame_ref"))
        try:
            content = local_buffer_reader.read_frame_ref(frame_ref)
            _record_local_buffer_input(
                local_buffer_health, transport_kind=IMAGE_TRANSPORT_FRAME
            )
            return None, content, normalized_payload
        except Exception as exc:
            _record_local_buffer_error(local_buffer_health, exc)
            raise
    if transport_kind == IMAGE_TRANSPORT_MEMORY:
        raise InvalidRequestError("deployment worker 不支持 execution memory image-ref")
    raise InvalidRequestError("deployment worker 收到不支持的 image-ref transport_kind")


def _build_local_buffer_reader(
    channel: LocalBufferBrokerEventChannel | None,
    *,
    direct_reader_settings: dict[str, object] | None = None,
) -> _LocalBufferReader | None:
    """创建唯一主 LocalBuffer 的 Broker client 或 direct mmap reader。"""

    if channel is not None and direct_reader_settings is not None:
        raise ServiceConfigurationError(
            "deployment worker 不能同时装配 Broker client 和 direct mmap reader"
        )
    if channel is not None:
        return LocalBufferBrokerClient(channel)
    if direct_reader_settings is not None:
        return DirectMmapLocalBufferReader(direct_reader_settings)
    return None


def _build_local_buffer_writer(
    local_buffer_reader: _LocalBufferReader | None,
    *,
    direct_writer_settings: dict[str, object] | None = None,
) -> _LocalBufferWriter | None:
    """复用 reader 对应的 LocalBuffer 写入能力。"""

    if isinstance(local_buffer_reader, LocalBufferBrokerClient):
        return local_buffer_reader
    if direct_writer_settings is not None:
        return DirectMmapLocalBufferWriter(
            direct_writer_settings,
            shared_access=(
                local_buffer_reader.shared_access
                if isinstance(local_buffer_reader, DirectMmapLocalBufferReader)
                else None
            ),
        )
    return None


def _build_local_buffer_health(
    local_buffer_reader: _LocalBufferReader | None,
) -> _LocalBufferBrokerRuntimeHealth:
    """构造 deployment worker 内 broker 健康计数容器。"""

    if local_buffer_reader is None:
        return _LocalBufferBrokerRuntimeHealth(connected=False, channel_id=None)
    channel = getattr(local_buffer_reader, "channel", None)
    return _LocalBufferBrokerRuntimeHealth(
        connected=True,
        channel_id=str(getattr(channel, "channel_id", "direct-readonly-mmap")),
    )


def _record_local_buffer_input(
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
    *,
    transport_kind: str,
) -> None:
    """记录一次 broker 输入读取成功。"""

    with local_buffer_health.lock:
        if transport_kind == IMAGE_TRANSPORT_BUFFER:
            local_buffer_health.buffer_input_count += 1
        elif transport_kind == IMAGE_TRANSPORT_FRAME:
            local_buffer_health.frame_input_count += 1
        local_buffer_health.last_error = None


def _record_local_buffer_error(
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
    error: Exception,
) -> None:
    """记录一次 broker 输入读取失败。"""

    with local_buffer_health.lock:
        local_buffer_health.error_count += 1
        local_buffer_health.last_error = getattr(
            error, "message", str(error) or type(error).__name__
        )


def _resolve_warmup_behavior(
    *,
    config: Any,
    supervisor_settings: dict[str, object] | None,
) -> _DeploymentWarmupBehavior:
    """合并 supervisor 默认值与 deployment 覆盖配置。

    参数：
    - config：当前 deployment 的稳定配置对象。
    - supervisor_settings：deployment supervisor 默认行为配置。

    返回：
    - 当前子进程实际生效的 warmup 与 keep-warm 配置。
    """

    settings = DeploymentProcessSupervisorConfig.model_validate(
        supervisor_settings or {}
    )
    lifecycle = config.runtime_configuration.lifecycle
    warmup_dummy_inference_count = settings.warmup_dummy_inference_count
    warmup_dummy_image_size = settings.warmup_dummy_image_size
    keep_warm_enabled = settings.keep_warm_enabled
    keep_warm_interval_seconds = settings.keep_warm_interval_seconds
    if lifecycle.warmup_dummy_inference_count is not None:
        warmup_dummy_inference_count = int(lifecycle.warmup_dummy_inference_count)
    if warmup_dummy_inference_count is None:
        # 预热时业务入口关闭，实例池按顺序轮转。CPU 每个会话都做一次完整推理。
        # 未确定设备或使用加速器时保留原预热次数，避免影响首次业务调用。
        cpu = config.runtime_target.device_name.strip().lower() == "cpu"
        warmup_dummy_inference_count = config.instance_count if cpu else 6
    if lifecycle.warmup_dummy_image_size is not None:
        warmup_dummy_image_size = tuple(lifecycle.warmup_dummy_image_size)
    if lifecycle.keep_warm_enabled is not None:
        keep_warm_enabled = bool(lifecycle.keep_warm_enabled)
    if lifecycle.keep_warm_interval_seconds is not None:
        keep_warm_interval_seconds = float(lifecycle.keep_warm_interval_seconds)
    return _DeploymentWarmupBehavior(
        warmup_dummy_inference_count=max(0, int(warmup_dummy_inference_count)),
        warmup_dummy_image_size=(
            max(1, int(warmup_dummy_image_size[0])),
            max(1, int(warmup_dummy_image_size[1])),
        ),
        keep_warm_enabled=bool(keep_warm_enabled),
        keep_warm_interval_seconds=max(0.01, float(keep_warm_interval_seconds)),
        keep_warm_yield_timeout_seconds=max(
            0.05, float(settings.keep_warm_yield_timeout_seconds)
        ),
    )


def _build_dummy_inference_request(
    task_type: str,
    image_size: tuple[int, int],
) -> PredictionRequest:
    """构造一条最小图片的 dummy infer 请求。

    参数：
    - image_size：dummy 图片的 width、height。

    返回：
    - 供 warmup 和 keep-warm 复用的最小推理请求。
    """

    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    width = max(1, int(image_size[0]))
    height = max(1, int(image_size[1]))
    image = np.zeros((height, width, 3), dtype=np.uint8)
    encoded_ok, encoded = cv2.imencode(".jpg", image)
    if not encoded_ok:
        raise ServiceConfigurationError(
            "生成 deployment dummy warmup 图片失败",
            details={"image_size": [width, height]},
        )
    return build_dummy_prediction_request(
        task_type=task_type,
        input_image_bytes=encoded.tobytes(),
    )


def _run_dummy_warmup_passes(
    *,
    runtime_pool: DeploymentRuntimePool,
    runtime_pool_config: DeploymentRuntimePoolConfig,
    dummy_request: PredictionRequest,
    count: int,
    on_pass: Callable[[int], None] | None = None,
) -> None:
    """按指定次数执行真实 dummy infer warmup。

    参数：
    - runtime_pool：当前 deployment 使用的 runtime pool。
    - runtime_pool_config：当前 deployment 的 runtime pool 配置。
    - dummy_request：复用的最小推理请求。
    - count：需要执行的 dummy infer 次数。
    - on_pass：传递当前轮次，供监督器超时定位，不延长等待时间。
    """

    started = monotonic()
    for index in range(max(0, int(count))):
        if on_pass is not None:
            on_pass(index + 1)
        runtime_pool.run_inference(config=runtime_pool_config, request=dummy_request)
        if index == 0:
            report_startup_phase(f"deployment.{os.getpid()}.first-dummy-inference", started)


def _start_keep_warm_thread(
    *,
    runtime_pool: DeploymentRuntimePool,
    runtime_pool_config: DeploymentRuntimePoolConfig,
    dummy_request: PredictionRequest,
    behavior: _DeploymentWarmupBehavior,
) -> _KeepWarmState:
    """启动 deployment keep-warm 后台线程。

    参数：
    - runtime_pool：当前 deployment 使用的 runtime pool。
    - runtime_pool_config：当前 deployment 的 runtime pool 配置。
    - dummy_request：keep-warm 复用的最小推理请求。
    - behavior：当前子进程实际生效的 warmup 与 keep-warm 配置。

    返回：
    - 新建的 keep-warm 运行状态对象。
    """

    keep_warm_state = _KeepWarmState(dummy_request=dummy_request)
    keep_warm_state.thread = Thread(
        target=_run_keep_warm_loop,
        kwargs={
            "runtime_pool": runtime_pool,
            "runtime_pool_config": runtime_pool_config,
            "keep_warm_state": keep_warm_state,
            "behavior": behavior,
        },
        daemon=True,
        name=f"deployment-keep-warm-{runtime_pool_config.deployment_instance_id}",
    )
    keep_warm_state.thread.start()
    return keep_warm_state


def _run_keep_warm_loop(
    *,
    runtime_pool: DeploymentRuntimePool,
    runtime_pool_config: DeploymentRuntimePoolConfig,
    keep_warm_state: _KeepWarmState,
    behavior: _DeploymentWarmupBehavior,
) -> None:
    """持续执行 best-effort dummy infer 以降低 GPU 频率回落抖动。

    参数：
    - runtime_pool：当前 deployment 使用的 runtime pool。
    - runtime_pool_config：当前 deployment 的 runtime pool 配置。
    - keep_warm_state：keep-warm 后台线程运行状态。
    - behavior：当前子进程实际生效的 warmup 与 keep-warm 配置。
    """

    while not keep_warm_state.stop_event.wait(behavior.keep_warm_interval_seconds):
        with keep_warm_state.lock:
            if (
                not keep_warm_state.activated_event.is_set()
                or keep_warm_state.pause_event.is_set()
            ):
                continue
            # 在同一把锁内声明本轮已经开始。真实请求随后设置 pause 时会看到
            # idle=false，并只等待这一个已经提交、无法抢占的设备调用结束。
            keep_warm_state.idle_event.clear()
        try:
            runtime_pool.run_inference(
                config=runtime_pool_config,
                request=keep_warm_state.dummy_request,
            )
            with keep_warm_state.lock:
                increment_safe_counter(keep_warm_state.success_counter)
                keep_warm_state.last_error = None
        except Exception as error:
            with keep_warm_state.lock:
                increment_safe_counter(keep_warm_state.error_counter)
                keep_warm_state.last_error = str(error)
            continue
        finally:
            keep_warm_state.idle_event.set()


def _snapshot_keep_warm_state(
    *,
    behavior: _DeploymentWarmupBehavior,
    keep_warm_state: _KeepWarmState | None,
) -> dict[str, object]:
    """生成当前 keep-warm 状态快照。"""

    if keep_warm_state is None:
        return {
            "enabled": False,
            "activated": False,
            "paused": False,
            "idle": True,
            "interval_seconds": behavior.keep_warm_interval_seconds,
            "yield_timeout_seconds": behavior.keep_warm_yield_timeout_seconds,
            "success_count": 0,
            "success_count_rollover_count": 0,
            "error_count": 0,
            "error_count_rollover_count": 0,
            "last_error": None,
        }
    with keep_warm_state.lock:
        success_counter_snapshot = snapshot_safe_counter(
            keep_warm_state.success_counter
        )
        error_counter_snapshot = snapshot_safe_counter(keep_warm_state.error_counter)
        return {
            "enabled": behavior.keep_warm_enabled,
            "activated": keep_warm_state.activated_event.is_set(),
            "paused": keep_warm_state.pause_event.is_set(),
            "idle": keep_warm_state.idle_event.is_set(),
            "interval_seconds": behavior.keep_warm_interval_seconds,
            "yield_timeout_seconds": behavior.keep_warm_yield_timeout_seconds,
            "success_count": success_counter_snapshot["value"],
            "success_count_rollover_count": success_counter_snapshot["rollover_count"],
            "error_count": error_counter_snapshot["value"],
            "error_count_rollover_count": error_counter_snapshot["rollover_count"],
            "last_error": keep_warm_state.last_error,
        }


def _stop_keep_warm_thread(
    *,
    keep_warm_state: _KeepWarmState | None,
    timeout_seconds: float,
) -> None:
    """停止 keep-warm 后台线程。

    参数：
    - keep_warm_state：keep-warm 后台线程运行状态。
    - timeout_seconds：等待后台线程让出的最长秒数。
    """

    if keep_warm_state is None:
        return
    keep_warm_state.stop_event.set()
    with keep_warm_state.lock:
        _refresh_keep_warm_pause_event(keep_warm_state)
    keep_warm_state.idle_event.wait(timeout=max(0.05, timeout_seconds))
    if keep_warm_state.thread is not None:
        keep_warm_state.thread.join(timeout=max(0.05, timeout_seconds))


def _acquire_keep_warm_control_pause(
    *,
    keep_warm_state: _KeepWarmState | None,
    deployment_instance_id: str,
    action: str,
    timeout_seconds: float,
) -> None:
    """在控制面动作执行前暂停 keep-warm 并等待当前一轮退出。

    参数：
    - keep_warm_state：keep-warm 后台线程运行状态。
    - deployment_instance_id：当前 deployment id。
    - action：当前控制面动作名。
    - timeout_seconds：等待 keep-warm 当前一轮让出的最长秒数。
    """

    if keep_warm_state is None:
        return
    with keep_warm_state.lock:
        keep_warm_state.control_pause_count += 1
        _refresh_keep_warm_pause_event(keep_warm_state)
    if not keep_warm_state.idle_event.wait(timeout=max(0.05, timeout_seconds)):
        raise InvalidRequestError(
            "当前 deployment keep-warm 尚未让出推理实例，请稍后重试",
            details={
                "deployment_instance_id": deployment_instance_id,
                "action": action,
            },
        )


def _release_keep_warm_control_pause(keep_warm_state: _KeepWarmState | None) -> None:
    """在控制面动作结束后释放 keep-warm 暂停标记。

    参数：
    - keep_warm_state：keep-warm 后台线程运行状态。
    """

    if keep_warm_state is None:
        return
    with keep_warm_state.lock:
        keep_warm_state.control_pause_count = max(
            0, keep_warm_state.control_pause_count - 1
        )
        _refresh_keep_warm_pause_event(keep_warm_state)


def _begin_real_inference(keep_warm_state: _KeepWarmState | None) -> None:
    """在真实推理开始前暂停 keep-warm。

    参数：
    - keep_warm_state：keep-warm 后台线程运行状态。
    """

    if keep_warm_state is None:
        return
    with keep_warm_state.lock:
        keep_warm_state.real_request_count += 1
        _refresh_keep_warm_pause_event(keep_warm_state)


def _finish_real_inference(
    keep_warm_state: _KeepWarmState | None,
) -> None:
    """在真实推理结束后恢复 keep-warm 的可运行状态。

    参数：
    - keep_warm_state：keep-warm 后台线程运行状态。

    真实推理不会隐式开启设备保活；只有显式 warmup 动作可以激活 keep-warm。
    """

    if keep_warm_state is None:
        return
    with keep_warm_state.lock:
        keep_warm_state.real_request_count = max(
            0, keep_warm_state.real_request_count - 1
        )
        _refresh_keep_warm_pause_event(keep_warm_state)


def _activate_keep_warm(keep_warm_state: _KeepWarmState | None) -> None:
    """激活后续 keep-warm 循环。

    参数：
    - keep_warm_state：keep-warm 后台线程运行状态。
    """

    if keep_warm_state is None:
        return
    keep_warm_state.activated_event.set()


def _deactivate_keep_warm(keep_warm_state: _KeepWarmState | None) -> None:
    """停用 keep-warm 后续循环，直到下一次显式 warmup 完成。

    参数：
    - keep_warm_state：keep-warm 后台线程运行状态。
    """

    if keep_warm_state is None:
        return
    keep_warm_state.activated_event.clear()


def _refresh_keep_warm_pause_event(keep_warm_state: _KeepWarmState) -> None:
    """根据当前状态刷新 keep-warm 暂停事件。"""

    if (
        keep_warm_state.stop_event.is_set()
        or keep_warm_state.real_request_count > 0
        or keep_warm_state.control_pause_count > 0
    ):
        keep_warm_state.pause_event.set()
        return
    keep_warm_state.pause_event.clear()


def _serialize_health(health: object) -> dict[str, object]:
    """把 runtime health 转换为跨进程字典。"""

    return {
        "instance_count": int(getattr(health, "instance_count")),
        "healthy_instance_count": int(getattr(health, "healthy_instance_count")),
        "warmed_instance_count": int(getattr(health, "warmed_instance_count")),
        "pinned_output_total_bytes": int(
            getattr(health, "pinned_output_total_bytes", 0)
        ),
        "requested_runtime_configuration": dict(
            getattr(health, "requested_runtime_configuration", {})
        ),
        "effective_runtime_configuration": dict(
            getattr(health, "effective_runtime_configuration", {})
        ),
        "configuration_warnings": list(getattr(health, "configuration_warnings", ())),
        "instances": [
            {
                "instance_id": item.instance_id,
                "healthy": item.healthy,
                "warmed": item.warmed,
                "busy": item.busy,
                "inference_count": item.inference_count,
                "inference_count_rollover_count": (
                    item.inference_count_rollover_count
                ),
                "error_count": item.error_count,
                "error_count_rollover_count": item.error_count_rollover_count,
                "last_error": item.last_error,
            }
            for item in getattr(health, "instances")
        ],
        "process_id": os.getpid(),
    }


def _serialize_health_with_keep_warm(
    *,
    health: object,
    behavior: _DeploymentWarmupBehavior,
    keep_warm_state: _KeepWarmState | None,
    local_buffer_reader: _LocalBufferReader | None,
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
) -> dict[str, object]:
    """把 runtime health 与 keep-warm 状态一起转换为跨进程字典。"""

    payload = _serialize_health(health)
    payload["keep_warm"] = _snapshot_keep_warm_state(
        behavior=behavior,
        keep_warm_state=keep_warm_state,
    )
    payload["local_buffer_broker"] = _snapshot_local_buffer_health(
        local_buffer_reader=local_buffer_reader,
        local_buffer_health=local_buffer_health,
    )
    return payload


def _snapshot_local_buffer_health(
    *,
    local_buffer_reader: _LocalBufferReader | None,
    local_buffer_health: _LocalBufferBrokerRuntimeHealth,
) -> dict[str, object]:
    """生成 deployment worker 的 broker health 快照。"""

    client_summary = (
        local_buffer_reader.get_health_summary()
        if local_buffer_reader is not None
        else {"connected": False, "channel_id": None, "recent_error": None}
    )
    with local_buffer_health.lock:
        return {
            **client_summary,
            "connected": local_buffer_health.connected,
            "channel_id": local_buffer_health.channel_id,
            "buffer_input_count": local_buffer_health.buffer_input_count,
            "frame_input_count": local_buffer_health.frame_input_count,
            "error_count": max(
                local_buffer_health.error_count,
                int(client_summary.get("error_count") or 0),
            ),
            "recent_error": local_buffer_health.last_error
            or client_summary.get("recent_error"),
        }


def _run_deployment_parent_watchdog(
    *,
    parent_process: Any,
    stop_event: Event,
    force_exit: Callable[[int], object] = os._exit,
    poll_seconds: float = _PARENT_PROCESS_POLL_SECONDS,
) -> None:
    """父 inference daemon 消失时立即结束 deployment 子进程。

    deployment worker 的请求循环会阻塞在 multiprocessing Queue 上。Windows 不会在
    父进程被强制结束后自动回收这些子进程，因此必须独立监视父进程；父进程失联后
    已不存在可接收推理回执的调用方，直接结束当前进程可释放模型、mmap guard 与运行时。
    """

    if parent_process is None:
        return
    while not stop_event.wait(max(0.001, poll_seconds)):
        if parent_process.is_alive():
            continue
        force_exit(0)
        return


def _configure_process_threads(
    operator_thread_count: int,
    *,
    runtime_backend: str | None = None,
    model_type: str | None = None,
) -> None:
    """设置算子线程上限；仅已确认的原生 YOLO 运行时跳过未加载的 torch。

    runtime_backend 和 model_type 来自已解析的运行时目标；缺省或未知目标
    保留原行为。RF-DETR 的导出模型仍使用 torch 后处理，不能按 backend
    单独判断。已加载的 torch 也继续设置线程上限。
    """

    thread_count = max(1, int(operator_thread_count))
    configure_deployment_threads(thread_count)
    os.environ["OMP_NUM_THREADS"] = str(thread_count)
    os.environ["MKL_NUM_THREADS"] = str(thread_count)
    os.environ["OPENBLAS_NUM_THREADS"] = str(thread_count)
    os.environ["NUMEXPR_NUM_THREADS"] = str(thread_count)
    try:
        import cv2  # noqa: PLC0415

        cv2.setNumThreads(thread_count)
    except Exception:
        pass
    if (
        runtime_backend in {"onnxruntime", "openvino", "tensorrt"}
        and model_type in {"yolox", "yolov8", "yolo11", "yolo26"}
        and "torch" not in sys.modules
    ):
        return
    try:
        import torch  # noqa: PLC0415

        torch.set_num_threads(thread_count)
        if hasattr(torch, "set_num_interop_threads"):
            torch.set_num_interop_threads(thread_count)
    except Exception:
        pass


def _put_ok_response(
    *, response_queue: Any, request_id: str, payload: dict[str, object]
) -> None:
    """写入成功响应。"""

    response_queue.put({"request_id": request_id, "ok": True, "payload": payload})


def _put_error_response(
    *, response_queue: Any, request_id: str, error: Exception
) -> None:
    """写入失败响应。"""

    if isinstance(error, ServiceError):
        response_queue.put(
            {
                "request_id": request_id,
                "ok": False,
                "error": {
                    "code": error.code,
                    "message": error.message,
                    "status_code": error.status_code,
                    "details": dict(error.details),
                },
            }
        )
        return
    # 未预期异常可能没有文本（如 AssertionError）；在进程日志保留原始堆栈，
    # IPC 仍只返回稳定错误码与异常类型，避免把内部路径放入公开响应。
    logging.getLogger(__name__).error(
        "deployment 请求 %s 执行失败", request_id,
        exc_info=(type(error), error, error.__traceback__),
    )
    response_queue.put(
        {
            "request_id": request_id,
            "ok": False,
            "error": {
                "code": ServiceConfigurationError().code,
                "message": str(error) or error.__class__.__name__,
                "status_code": ServiceConfigurationError().status_code,
                "details": {"error_type": error.__class__.__name__},
            },
        }
    )


def _require_payload_str(payload: dict[str, object], key: str) -> str:
    """从跨进程请求负载中读取必填字符串。"""

    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise InvalidRequestError(
        "deployment 推理请求缺少必要字符串字段", details={"field": key}
    )


def _read_payload_optional_str(payload: dict[str, object], key: str) -> str | None:
    """从跨进程请求负载中读取可选字符串字段。"""

    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _read_payload_optional_bytes(payload: dict[str, object], key: str) -> bytes | None:
    """从跨进程请求负载中读取可选二进制字段。"""

    value = payload.get(key)
    if isinstance(value, bytes) and value:
        return value
    return None


def _require_payload_float(payload: dict[str, object], key: str) -> float:
    """从跨进程请求负载中读取必填浮点数。"""

    value = payload.get(key)
    if isinstance(value, int | float):
        return float(value)
    raise InvalidRequestError(
        "deployment 推理请求缺少必要数值字段", details={"field": key}
    )


def _read_payload_dict(payload: dict[str, object], key: str) -> dict[str, object]:
    """从跨进程请求负载中读取可选对象字段。"""

    value = payload.get(key)
    if isinstance(value, dict):
        return {str(item_key): item_value for item_key, item_value in value.items()}
    return {}
