"""deployment 进程监督器。"""

from __future__ import annotations

from backend.service.application.runtime.image_media_type import guess_image_media_type
from backend.bootstrap.core import report_startup_phase

from backend.runtime.processes.managed_spawn import managed_spawn_context
import logging
import weakref
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty
from threading import Event, Lock, Thread, current_thread
from time import monotonic
from typing import Any, Callable
from uuid import uuid4

from backend.contracts.buffers import BufferLease, BufferRef
from backend.nodes.runtime_support import (
    IMAGE_TRANSPORT_BUFFER,
    IMAGE_TRANSPORT_FRAME,
    IMAGE_TRANSPORT_LOCAL_PATH,
    IMAGE_TRANSPORT_STORAGE,
    require_image_payload,
)
from backend.service.application.events import InMemoryServiceEventBus
from backend.service.application.errors import (
    InvalidRequestError,
    OperationTimeoutError,
    ServiceConfigurationError,
    ServiceError,
)
from backend.service.application.local_buffers import (
    LocalBufferBrokerClient,
    LocalBufferBrokerEventChannel,
)
from backend.service.application.local_buffers.broker_settings import (
    resolve_preview_reservation_length,
)
from backend.service.application.project_summary import (
    PROJECT_SUMMARY_TOPIC_DEPLOYMENTS,
    publish_project_summary_event,
    should_publish_project_summary_for_deployment_event,
)
# 保留既有导入路径及旧版 pickle 的模块属性。
from backend.service.application.runtime.deployment.deployment_process_config import (
    DeploymentProcessConfig,
)
from backend.service.application.runtime.deployment.deployment_process_settings import (
    DeploymentProcessSupervisorConfig,
)
from backend.service.application.runtime.deployment.cpu_device_resource_manager import (
    CpuDeviceResourceManager,
    get_global_cpu_device_resource_manager,
)
from backend.service.application.runtime.deployment.deployment_events import (
    DeploymentProcessEvent,
    append_deployment_process_event,
    build_deployment_process_service_event,
    read_deployment_process_events,
)
from backend.service.application.runtime.support.safe_counter import (
    SafeCounterState,
    increment_safe_counter,
    normalize_safe_counter_value,
)
from backend.service.application.runtime.deployment.deployment_process_worker import (
    run_deployment_process_worker,
)
from backend.service.application.runtime.deployment.deployment_runtime_pool import (
    MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS,
)
from backend.service.application.runtime.deployment.runtime_capabilities import (
    read_cpu_hardware_summary,
)
from backend.service.application.runtime.device_capabilities import (
    validate_runtime_target_available,
)
from backend.service.application.runtime.device_leases import (
    DeviceLease,
    DeviceLeaseMode,
    DeviceLeaseProvider,
    DeviceLeaseUnavailableError,
)
from backend.service.application.runtime.tasks.task_prediction_runtime import (
    PredictionExecutionResult,
    PredictionRequest,
    deserialize_prediction_execution_result,
    replace_prediction_request_inputs,
    serialize_prediction_request,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetSnapshot,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentRuntimeConfiguration,
    OpenVinoCpuRuntimeOptions,
    serialize_deployment_runtime_configuration,
)


@dataclass(frozen=True)
class DeploymentProcessStatus:
    """描述 deployment 进程的当前监督状态。

    字段：
    - deployment_instance_id：DeploymentInstance id。
    - runtime_mode：当前进程所属通道；sync 或 async。
    - instance_count：实例数量。
    - desired_state：监督器期望状态；running 或 stopped。
    - process_state：当前进程状态；starting、running、stopped 或 crashed。
    - process_id：当前子进程 pid。
    - auto_restart：是否启用崩溃自动拉起。
    - restart_count：已发生的自动拉起次数。
    - restart_count_rollover_count：restart_count 已发生的 rollover 次数。
    - last_exit_code：最近一次退出码。
    - last_error：最近一次监督错误。
    """

    deployment_instance_id: str
    runtime_mode: str
    instance_count: int
    desired_state: str
    process_state: str
    process_id: int | None
    auto_restart: bool
    restart_count: int
    restart_count_rollover_count: int = 0
    last_exit_code: int | None = None
    last_error: str | None = None


@dataclass(frozen=True)
class DeploymentProcessInstanceHealth:
    """描述 deployment 子进程内单个推理实例的健康状态。"""

    instance_id: str
    healthy: bool
    warmed: bool
    busy: bool
    inference_count: int = 0
    inference_count_rollover_count: int = 0
    error_count: int = 0
    error_count_rollover_count: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class DeploymentProcessKeepWarmStatus:
    """描述 deployment 子进程内 keep-warm 的当前状态。

    字段：
    - enabled：当前 deployment 是否启用了 keep-warm。
    - activated：keep-warm 是否已经被显式 warmup 激活。
    - paused：当前是否因为控制面动作或真实请求而暂停。
    - idle：当前是否没有 keep-warm dummy infer 正在执行。
    - interval_seconds：keep-warm 连续 dummy infer 的最小间隔秒数。
    - yield_timeout_seconds：真实请求等待 keep-warm 让出的最长秒数。
    - success_count：keep-warm 成功完成的 dummy infer 次数。
    - success_count_rollover_count：success_count 已发生的 rollover 次数。
    - error_count：keep-warm 执行失败次数。
    - error_count_rollover_count：error_count 已发生的 rollover 次数。
    - last_error：最近一次 keep-warm 失败错误。
    """

    enabled: bool
    activated: bool
    paused: bool
    idle: bool
    interval_seconds: float
    yield_timeout_seconds: float
    success_count: int = 0
    success_count_rollover_count: int = 0
    error_count: int = 0
    error_count_rollover_count: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class DeploymentProcessHealth:
    """描述 deployment 进程与实例池的详细健康视图。

    字段：
    - deployment_instance_id：DeploymentInstance id。
    - runtime_mode：当前进程所属通道；sync 或 async。
    - instance_count：实例数量。
    - desired_state：监督器期望状态。
    - process_state：当前进程状态。
    - process_id：当前子进程 pid。
    - auto_restart：是否启用崩溃自动拉起。
    - restart_count：已发生的自动拉起次数。
    - restart_count_rollover_count：restart_count 已发生的 rollover 次数。
    - last_exit_code：最近一次退出码。
    - last_error：最近一次监督错误。
    - healthy_instance_count：健康实例数量。
    - warmed_instance_count：已预热实例数量。
    - pinned_output_total_bytes：当前所有已加载 session 的 pinned output host buffer 总字节数。
    - instances：实例级健康状态列表。
    - keep_warm：当前 keep-warm 运行状态。
    - local_buffer_broker：deployment worker 内 LocalBufferBroker 接入与输入计数摘要。
    """

    deployment_instance_id: str
    runtime_mode: str
    instance_count: int
    desired_state: str
    process_state: str
    process_id: int | None
    auto_restart: bool
    restart_count: int
    restart_count_rollover_count: int = 0
    last_exit_code: int | None = None
    last_error: str | None = None
    healthy_instance_count: int = 0
    warmed_instance_count: int = 0
    pinned_output_total_bytes: int = 0
    instances: tuple[DeploymentProcessInstanceHealth, ...] = ()
    keep_warm: DeploymentProcessKeepWarmStatus | None = None
    local_buffer_broker: dict[str, object] = field(default_factory=dict)
    requested_runtime_configuration: dict[str, object] = field(default_factory=dict)
    effective_runtime_configuration: dict[str, object] = field(default_factory=dict)
    configuration_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeploymentProcessExecution:
    """描述一次通过 deployment 子进程执行的推理结果。"""

    deployment_instance_id: str
    instance_id: str
    execution_result: PredictionExecutionResult
    preview_image_transfer: dict[str, object] | None = None


@dataclass(frozen=True)
class DeploymentProcessBatchExecution:
    """描述一次通过 deployment 子进程完成的有序批量推理结果。"""

    deployment_instance_id: str
    instance_id: str
    execution_results: tuple[PredictionExecutionResult, ...]


@dataclass
class _PendingResponse:
    """描述一次正在等待中的跨进程响应。"""

    event: Event = field(default_factory=Event)
    response: dict[str, object] | None = None
    error_message: str | None = None
    phase: str = "awaiting-worker"
    phase_started: float | None = None


@dataclass
class _DeploymentProcessState:
    """描述单个 deployment 在父进程中的监督状态。"""

    config: DeploymentProcessConfig
    effective_runtime_configuration: DeploymentRuntimeConfiguration | None = None
    desired_running: bool = False
    accepting_inference: bool = False
    warmed_instance_count: int = 0
    process: Any | None = None
    request_queue: Any | None = None
    response_queue: Any | None = None
    local_buffer_broker_event_channel: LocalBufferBrokerEventChannel | None = None
    response_thread: Thread | None = None
    response_stop_event: Event = field(default_factory=Event, repr=False)
    pending_responses: dict[str, _PendingResponse] = field(default_factory=dict)
    restart_counter: SafeCounterState = field(default_factory=SafeCounterState)
    last_exit_code: int | None = None
    last_error: str | None = None
    started_at_monotonic: float | None = None
    bootstrap_phase: str = "spawn-and-import"
    lock: Lock = field(default_factory=Lock, repr=False)
    lifecycle_lock: Lock = field(default_factory=Lock, repr=False)
    device_lease: DeviceLease | None = field(default=None, repr=False)
    next_restart_at_monotonic: float = 0.0
    consecutive_restart_failure_count: int = 0


class _DeploymentProcessFleetLimiter:
    """统计当前 backend-service 进程内所有 supervisor 的运行中 deployment 子进程。"""

    def __init__(self) -> None:
        """初始化进程级 deployment 子进程上限计数器。"""

        self._lock = Lock()
        self._starting: set[int] = set()
        self._supervisors: weakref.WeakSet[DeploymentProcessSupervisor] = (
            weakref.WeakSet()
        )

    def register(self, supervisor: DeploymentProcessSupervisor) -> None:
        """登记一个 deployment supervisor 到进程级计数范围。"""

        with self._lock:
            self._supervisors.add(supervisor)

    def start_with_capacity(
        self,
        *,
        state: _DeploymentProcessState,
        max_running_process_count: int,
        starter: Callable[[], None],
    ) -> None:
        """在进程级上限允许时执行实际子进程启动。

        参数：
        - state：即将启动的 deployment 状态。
        - max_running_process_count：允许同时运行的独立子进程上限。
        - starter：真实启动函数；调用方必须已经持有 state.lock。
        """

        # 同一部署由调用方的 state.lock 串行化。全局锁只分配名额，
        # 不能跨 Windows spawn 导入、启动门握手和进程归属登记持有。
        process = state.process
        if process is not None and process.is_alive():
            starter()
            return
        with self._lock:
            running_count = len(self._starting) + self._count_running_processes_locked(excluded_state=state)
            if running_count >= max_running_process_count:
                message = (
                    "当前 backend-service 已启动 "
                    f"{running_count} 个 deployment 子进程，达到配置上限 "
                    f"deployment_process_supervisor.max_running_process_count={max_running_process_count}；"
                    "请停止不需要的 deployment 后再启动新的部署实例，或按设备能力调整配置。"
                )
                state.last_error = message
                raise InvalidRequestError(
                    message,
                    details={
                        "running_process_count": running_count,
                        "max_running_process_count": max_running_process_count,
                        "deployment_instance_id": state.config.deployment_instance_id,
                    },
                )
            self._starting.add(id(state))
        try:
            starter()
        finally:
            with self._lock:
                self._starting.discard(id(state))

    def _count_running_processes_locked(
        self,
        *,
        excluded_state: _DeploymentProcessState | None = None,
    ) -> int:
        """统计所有已登记 supervisor 中仍存活的 deployment 子进程数量。"""

        running_count = 0
        for supervisor in tuple(self._supervisors):
            for state in tuple(supervisor._deployments.values()):
                if state is excluded_state or id(state) in self._starting:
                    continue
                process = state.process
                if process is not None and process.is_alive():
                    running_count += 1
        return running_count


_DEPLOYMENT_PROCESS_FLEET_LIMITER = _DeploymentProcessFleetLimiter()


class DeploymentProcessSupervisor:
    """按 deployment 管理独立子进程，并负责崩溃自动拉起。"""

    def __init__(
        self,
        *,
        dataset_storage_root_dir: str,
        runtime_mode: str,
        settings: DeploymentProcessSupervisorConfig,
        service_event_bus: InMemoryServiceEventBus | None = None,
        session_factory: SessionFactory | None = None,
        dataset_storage: LocalDatasetStorage | None = None,
        local_buffer_broker_event_channel: LocalBufferBrokerEventChannel | None = None,
        local_buffer_broker_event_channel_provider: Callable[
            [], LocalBufferBrokerEventChannel | None
        ]
        | None = None,
        local_buffer_direct_reader_settings: dict[str, object] | None = None,
        local_buffer_io: object | None = None,
        cpu_device_resource_manager: CpuDeviceResourceManager | None = None,
        device_lease_provider: DeviceLeaseProvider | None = None,
        worker_target: Callable[..., None] = run_deployment_process_worker,
    ) -> None:
        """初始化 deployment 进程监督器。

        参数：
        - dataset_storage_root_dir：本地文件存储根目录。
        - runtime_mode：监督器所属通道；sync 或 async。
        - settings：监督器运行配置。
        - service_event_bus：统一服务内事件总线；为空时只保留本地回放文件。
        - session_factory：可选数据库会话工厂；提供后可发布项目级聚合事件。
        - dataset_storage：可选本地文件存储；提供后可发布项目级聚合事件。
        - local_buffer_broker_event_channel：固定的 broker 事件通道。
        - local_buffer_broker_event_channel_provider：启动子进程时读取 broker 事件通道的函数。
        - local_buffer_direct_reader_settings：独立 daemon worker 的只读 mmap 配置。
        - local_buffer_io：embedded owner 用于暂存输入和提交结果图的 broker 边界。
        - cpu_device_resource_manager：全部 supervisor 共享的 CPU 有效配置记录器。
        - worker_target：子进程入口函数；测试时可替换为 fake worker。
        """

        self.dataset_storage_root_dir = dataset_storage_root_dir
        self.runtime_mode = runtime_mode
        self.settings = settings
        self.service_event_bus = service_event_bus
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.local_buffer_broker_event_channel = local_buffer_broker_event_channel
        self.local_buffer_broker_event_channel_provider = (
            local_buffer_broker_event_channel_provider
        )
        self.local_buffer_direct_reader_settings = (
            dict(local_buffer_direct_reader_settings)
            if local_buffer_direct_reader_settings is not None
            else None
        )
        self.local_buffer_io = local_buffer_io
        self.worker_target = worker_target
        self.cpu_device_resource_manager = (
            cpu_device_resource_manager or get_global_cpu_device_resource_manager()
        )
        self.device_lease_provider = device_lease_provider or (
            DeviceLeaseProvider.from_config(settings.device_leases)
        )
        self._resource_owner_id = uuid4().hex
        self._context = managed_spawn_context()
        self._deployments: dict[str, _DeploymentProcessState] = {}
        self._lock = Lock()
        self._monitor_stop_event = Event()
        self._monitor_thread: Thread | None = None
        self._lifecycle_lock = Lock()
        self._stop_pending = False
        _DEPLOYMENT_PROCESS_FLEET_LIMITER.register(self)

    @property
    def is_running(self) -> bool:
        """返回监督线程是否已经启动。"""

        return self._monitor_thread is not None and self._monitor_thread.is_alive()

    def start(self) -> None:
        """启动监督线程。"""

        with self._lifecycle_lock:
            if self._stop_pending:
                raise InvalidRequestError("deployment supervisor 停止尚未确认，禁止恢复")
            if self.is_running:
                return
            self._monitor_stop_event.clear()
            self._monitor_thread = Thread(
                target=self._run_monitor_loop,
                name=f"deployment-process-supervisor-{self.runtime_mode}",
                daemon=True,
            )
            try:
                self._monitor_thread.start()
            except BaseException:
                self._monitor_thread = None
                self._monitor_stop_event.set()
                self._stop_pending = True
                raise

    def stop(self) -> None:
        """停止监督线程并关闭全部 deployment 子进程。"""

        with self._lifecycle_lock:
            self._stop_pending = True
            self._monitor_stop_event.set()
            monitor_thread = self._monitor_thread
            if monitor_thread is not None:
                if monitor_thread is current_thread():
                    raise OperationTimeoutError("deployment 监控线程不能确认自身退出")
                monitor_thread.join(
                    timeout=max(0.1, self.settings.shutdown_timeout_seconds)
                )
                if monitor_thread.is_alive():
                    raise OperationTimeoutError("deployment 监控尚未退出，保留进程及设备资源")
                self._monitor_thread = None
            with self._lock:
                states = tuple(self._deployments.values())
            for state in states:
                with state.lock:
                    state.desired_running = False
                    self._stop_process_locked(state)
                    self._release_device_lease_locked(state)
            self.cpu_device_resource_manager.release_owner(self._resource_owner_id)
            self._stop_pending = False

    def ensure_deployment(
        self, config: DeploymentProcessConfig
    ) -> DeploymentProcessStatus:
        """登记 deployment 配置但不主动启动子进程。"""

        state = self._ensure_state(config)
        return self._build_status(state)

    def start_deployment(
        self, config: DeploymentProcessConfig
    ) -> DeploymentProcessStatus:
        """启动并预热全部实例；只有完成后才允许接收推理。"""

        state = self._ensure_state(config)
        with state.lock:
            previous_status = self._build_status_from_locked_state(state)
            self._start_process_with_capacity_locked(state)
            state.desired_running = True
            started = state.process
        try:
            self._warm_process_until_ready(state=state, expected=started, force=False)
        except ServiceError as error:
            current_status = self._mark_start_failed(state, error.message, started)
            if current_status is None:
                raise
            self._record_deployment_status_event(
                current_status,
                event_type="deployment.start.failed",
                message="deployment 启动或预热失败",
                payload={
                    "error_code": error.code,
                    "error_message": error.message,
                    "error_details": dict(error.details),
                },
            )
            raise
        except Exception as error:
            error_message = f"deployment 启动或预热失败: {error}"
            current_status = self._mark_start_failed(state, error_message, started)
            if current_status is None:
                raise
            self._record_deployment_status_event(
                current_status,
                event_type="deployment.start.failed",
                message="deployment 启动或预热失败",
                payload={
                    "error_code": "deployment_start_failed",
                    "error_message": error_message,
                },
            )
            raise ServiceConfigurationError(
                error_message,
                details={
                    "deployment_instance_id": state.config.deployment_instance_id,
                    "runtime_mode": self.runtime_mode,
                },
            ) from error
        current_status = self._build_status(state)
        if self._status_changed(previous_status, current_status):
            self._record_deployment_status_event(
                current_status,
                event_type="deployment.started",
                message="deployment 全部实例已启动并预热",
            )
        return current_status

    def _warm_process_until_ready(
        self,
        *,
        state: _DeploymentProcessState,
        force: bool,
        expected: Any,
    ) -> dict[str, object] | None:
        """串行预热全部实例，并原子开放父进程推理入口。"""

        with state.lifecycle_lock:
            with state.lock:
                self._require_warming_process(state, expected)
                if (
                    not force
                    and state.accepting_inference
                    and state.warmed_instance_count >= state.config.instance_count
                ):
                    return None
                # 控制命令进入 worker 前先关闭父进程推理入口，避免请求在
                # worker 的 warmup 后面排队等待。
                state.accepting_inference = False
            payload = self._send_request(
                state=state,
                action="warmup",
                expected=expected,
                timeout_seconds=self.settings.startup_timeout_seconds,
            )
            healthy_count = _read_response_optional_int(
                payload, "healthy_instance_count"
            ) or 0
            warmed_count = _read_response_optional_int(
                payload, "warmed_instance_count"
            ) or 0
            if (
                healthy_count != state.config.instance_count
                or warmed_count != state.config.instance_count
            ):
                raise ServiceConfigurationError(
                    "deployment 预热后实例未全部就绪",
                    details={
                        "deployment_instance_id": state.config.deployment_instance_id,
                        "runtime_mode": self.runtime_mode,
                        "instance_count": state.config.instance_count,
                        "healthy_instance_count": healthy_count,
                        "warmed_instance_count": warmed_count,
                    },
                )
            with state.lock:
                self._require_warming_process(state, expected)
                state.warmed_instance_count = warmed_count
                state.accepting_inference = True
                state.last_error = None
                state.consecutive_restart_failure_count = 0
                state.next_restart_at_monotonic = 0.0
            return payload

    @staticmethod
    def _require_warming_process(state: _DeploymentProcessState, expected: Any) -> None:
        """持锁核对本次预热的进程对象，停机或换代后拒收旧回执。"""
        if (expected is None or state.process is not expected
                or not state.desired_running or not expected.is_alive()):
            raise InvalidRequestError(
                "部署预热期间进程已停止或更换",
                details={"deployment_instance_id": state.config.deployment_instance_id},
            )

    def _mark_start_failed(
        self,
        state: _DeploymentProcessState,
        error_message: str,
        expected: Any,
    ) -> DeploymentProcessStatus | None:
        """把一次启动确认失败收束为 stopped 状态，并关闭刚拉起的子进程。

        start API 的语义是确认 runtime 已经可用后才返回成功。子进程在超时后继续加载会造成
        调用方看到失败、页面随后又显示 running 的不一致状态，因此失败时必须取消期望运行状态。
        """

        with state.lock:
            if state.process is not expected:
                return None
            state.desired_running = False
            state.last_error = error_message
            self._stop_process_locked(state)
            self._release_device_lease_locked(state)
            self.cpu_device_resource_manager.release(
                owner_id=self._resource_owner_id,
                deployment_instance_id=state.config.deployment_instance_id,
            )
            return self._build_status_from_locked_state(state)

    def stop_deployment(
        self, config: DeploymentProcessConfig
    ) -> DeploymentProcessStatus:
        """显式停止指定 deployment 的子进程。"""

        state = self._ensure_state(config)
        with state.lock:
            previous_status = self._build_status_from_locked_state(state)
            state.desired_running = False
            self._stop_process_locked(state)
            self._release_device_lease_locked(state)
            current_status = self._build_status_from_locked_state(state)
        self.cpu_device_resource_manager.release(
            owner_id=self._resource_owner_id,
            deployment_instance_id=state.config.deployment_instance_id,
        )
        if self._status_changed(previous_status, current_status):
            self._record_deployment_status_event(
                current_status,
                event_type="deployment.stopped",
                message="deployment 进程已停止",
            )
        return current_status

    def prune_deleted_deployments(self, existing_ids: set[str]) -> int:
        """释放已删除且已停止的实例缓存；活跃进程不会因数据库缺行被强删。"""
        removed = 0
        with self._lock:
            for deployment_id, state in tuple(self._deployments.items()):
                if deployment_id in existing_ids:
                    continue
                with state.lock:
                    if state.desired_running or (state.process is not None and state.process.is_alive()):
                        continue
                    self._stop_process_locked(state)
                    self._release_device_lease_locked(state)
                    self.cpu_device_resource_manager.release(owner_id=self._resource_owner_id, deployment_instance_id=deployment_id)
                    self._deployments.pop(deployment_id, None)
                    removed += 1
        return removed

    def warmup_deployment(
        self, config: DeploymentProcessConfig
    ) -> DeploymentProcessHealth:
        """显式确认并重新预热指定 deployment 的全部实例。"""

        state = self._ensure_state(config)
        with state.lock:
            started = state.process
            was_running = started is not None and started.is_alive()
        if not was_running:
            self.start_deployment(config)
            payload = self._send_request(state=state, action="health")
            health = self._build_health(state, payload)
            self._record_deployment_health_event(
                health,
                event_type="deployment.warmup.completed",
                message="deployment 预热已完成",
            )
            return health
        try:
            payload = self._warm_process_until_ready(state=state, expected=started, force=True) or {}
        except ServiceError as error:
            status = self._mark_start_failed(state, error.message, started)
            if status is None:
                raise
            self._record_deployment_status_event(
                status,
                event_type="deployment.warmup.failed",
                message="deployment 预热失败",
                payload={
                    "error_code": error.code,
                    "error_message": error.message,
                    "error_details": dict(error.details),
                },
            )
            raise
        except Exception as error:
            error_message = f"deployment 预热失败: {error}"
            status = self._mark_start_failed(state, error_message, started)
            if status is None:
                raise
            self._record_deployment_status_event(
                status,
                event_type="deployment.warmup.failed",
                message="deployment 预热失败",
                payload={
                    "error_code": "deployment_warmup_failed",
                    "error_message": error_message,
                },
            )
            raise ServiceConfigurationError(
                error_message,
                details={
                    "deployment_instance_id": state.config.deployment_instance_id,
                    "runtime_mode": self.runtime_mode,
                },
            ) from error
        health = self._build_health(state, payload)
        self._record_deployment_health_event(
            health,
            event_type="deployment.warmup.completed",
            message="deployment 预热已完成",
        )
        return health

    def service_status_snapshot(self) -> list[dict[str, object]]:
        """读取已初始化进程状态；不向模型发请求，不检查空闲容量。"""
        with self._lock:
            states = tuple(self._deployments.values())
        result = []
        # Windows 创建进程和停止进程时可能长时间持有单个通道锁。所有通道共用
        # 一小段取锁预算，不能让一个通道拖过整份快照的有效期。
        deadline = monotonic() + 0.05
        for state in states:
            ready = False
            if state.lock.acquire(timeout=max(0.0, deadline - monotonic())):
                try:
                    status = self._build_status_from_locked_state(state)
                    ready = (
                        status.process_state == "running"
                        and state.warmed_instance_count >= state.config.instance_count
                        and state.response_thread is not None
                        and state.response_thread.is_alive()
                        and not state.response_stop_event.is_set()
                    )
                finally:
                    state.lock.release()
            # 配置变更时会替换整个 state。未能取锁的通道仅报告配置和未就绪。
            result.append({
                "id": state.config.deployment_instance_id,
                "mode": self.runtime_mode,
                "ready": ready,
                "instance_count": state.config.instance_count,
            })
        return result

    def registered_status(self, deployment_instance_id: str) -> DeploymentProcessStatus | None:
        """只读当前进程，不为周期性心跳重建配置或创建状态。"""
        with self._lock:
            state = self._deployments.get(deployment_instance_id)
        if state is None:
            return None
        with state.lock:
            if (
                not state.desired_running
                or not state.accepting_inference
                or state.response_thread is None
                or not state.response_thread.is_alive()
                or state.response_stop_event.is_set()
            ):
                return None
            return self._build_status_from_locked_state(state)

    def get_status(self, config: DeploymentProcessConfig) -> DeploymentProcessStatus:
        """返回指定 deployment 当前监督状态。"""

        state = self._ensure_state(config)
        return self._build_status(state)

    def get_health(self, config: DeploymentProcessConfig) -> DeploymentProcessHealth:
        """返回指定 deployment 当前进程与实例健康视图。"""

        state = self._ensure_state(config)
        if not self._is_process_running(state):
            return self._build_health(state, None)
        payload = self._send_request(state=state, action="health")
        return self._build_health(state, payload)

    def reset_deployment(
        self, config: DeploymentProcessConfig
    ) -> DeploymentProcessHealth:
        """重置指定 deployment 子进程内的实例池。"""

        state = self._ensure_state(config)
        self._require_running_process(state)
        payload = self._send_request(state=state, action="reset")
        with state.lock:
            state.warmed_instance_count = 0
        health = self._build_health(state, payload)
        self._record_deployment_health_event(
            health,
            event_type="deployment.reset.completed",
            message="deployment 实例池已重置",
        )
        return health

    def list_events(
        self,
        deployment_instance_id: str,
        *,
        after_sequence: int | None = None,
        runtime_mode: str | None = None,
    ) -> tuple[DeploymentProcessEvent, ...]:
        """读取一个 deployment 的事件列表。"""

        return read_deployment_process_events(
            dataset_storage_root_dir=self.dataset_storage_root_dir,
            deployment_instance_id=deployment_instance_id,
            after_sequence=after_sequence,
            runtime_mode=runtime_mode,
        )

    def run_inference(
        self,
        *,
        config: DeploymentProcessConfig,
        request: PredictionRequest,
        preview_output_lease: BufferLease | None = None,
        preview_output_object_key: str | None = None,
    ) -> DeploymentProcessExecution:
        """通过 deployment 子进程执行推理。

        同步链路使用主 LocalBuffer；持久异步链路传递 ObjectStore key，结果图
        由 worker 直接写入请求专属位置。两种输出承载不能同时出现。
        """

        if preview_output_lease is not None and preview_output_object_key is not None:
            raise InvalidRequestError(
                "结果图片不能同时使用 LocalBuffer lease 和 ObjectStore key"
            )

        state = self._ensure_state(config)
        self._require_running_process(state)
        request_id = uuid4().hex
        prepared_request, owned_input = self._stage_prediction_input(
            request=request,
            owner_id=f"deployment-request-{request_id}",
        )
        managed_preview_lease = (
            preview_output_lease is None and preview_output_object_key is None
        )
        try:
            if preview_output_lease is None and preview_output_object_key is None:
                preview_output_lease = self._allocate_preview_output(
                    request=request,
                    owner_id=f"deployment-preview-{request_id}",
                )
        except Exception:
            self._release_local_buffer(owned_input)
            raise
        request_started = False
        request_completed = False
        try:
            request_payload: dict[str, object] = {
                "task_type": config.runtime_target.task_type,
                "prediction_request": serialize_prediction_request(
                    task_type=config.runtime_target.task_type,
                    request=prepared_request,
                ),
            }
            if preview_output_lease is not None:
                request_payload["preview_output_lease"] = (
                    preview_output_lease.model_dump(mode="json")
                )
            if preview_output_object_key is not None:
                request_payload["preview_output_object_key"] = (
                    preview_output_object_key
                )
            request_started = True
            payload = self._send_request(
                state=state,
                action="infer",
                payload=request_payload,
            )
            request_completed = True
            preview_transfer = _read_optional_payload_dict(
                payload,
                "preview_image_transfer",
            )
            execution_result = deserialize_prediction_execution_result(
                task_type=config.runtime_target.task_type,
                payload=payload.get("execution_result"),
            )
            if managed_preview_lease:
                execution_result = self._materialize_preview_output(
                    execution_result=execution_result,
                    preview_output_lease=preview_output_lease,
                    preview_transfer=preview_transfer,
                )
                preview_output_lease = None
            elif preview_output_object_key is not None:
                self._validate_object_store_preview_output(
                    expected_object_key=preview_output_object_key,
                    preview_transfer=preview_transfer,
                )
            instance_id = _require_response_str(payload, "instance_id")
        finally:
            if not request_started or request_completed:
                self._release_local_buffer(owned_input)
                if managed_preview_lease:
                    self._release_local_buffer_lease(preview_output_lease)
        return DeploymentProcessExecution(
            deployment_instance_id=config.deployment_instance_id,
            instance_id=instance_id,
            execution_result=execution_result,
            preview_image_transfer=preview_transfer,
        )

    def run_inference_batch(
        self,
        *,
        config: DeploymentProcessConfig,
        requests: tuple[PredictionRequest, ...],
    ) -> DeploymentProcessBatchExecution:
        """把有序请求批次一次性交给 deployment worker。

        Batch 第一版不生成预览图。所有输入先转换为 LocalBuffer/ObjectStore
        引用，再通过一条 ``infer_batch`` 控制消息提交，避免每张图片重复跨进程
        往返。
        """

        if not requests:
            raise InvalidRequestError("批量推理至少需要 1 个请求")
        if len(requests) > MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS:
            raise InvalidRequestError(
                "批量推理请求数量超过上限",
                details={
                    "count": len(requests),
                    "max_count": MAX_DEPLOYMENT_RUNTIME_BATCH_ITEMS,
                },
            )
        if any(bool(getattr(request, "save_result_image", False)) for request in requests):
            raise InvalidRequestError("批量推理当前不支持结果预览图")

        state = self._ensure_state(config)
        self._require_running_process(state)
        request_id = uuid4().hex
        prepared_requests: list[PredictionRequest] = []
        owned_inputs: list[str] = []
        try:
            for item_index, request in enumerate(requests):
                try:
                    prepared_request, owned_input = self._stage_prediction_input(
                        request=request,
                        owner_id=f"deployment-batch-{request_id}-{item_index}",
                    )
                except ServiceError as error:
                    error.details.setdefault("item_index", item_index)
                    raise
                prepared_requests.append(prepared_request)
                if owned_input is not None:
                    owned_inputs.append(owned_input)
        except Exception:
            for owned_input in owned_inputs:
                self._release_local_buffer(owned_input)
            raise

        request_started = False
        request_completed = False
        try:
            request_started = True
            payload = self._send_request(
                state=state,
                action="infer_batch",
                payload={
                    "task_type": config.runtime_target.task_type,
                    "prediction_requests": [
                        serialize_prediction_request(
                            task_type=config.runtime_target.task_type,
                            request=request,
                        )
                        for request in prepared_requests
                    ],
                },
            )
            request_completed = True
            raw_results = payload.get("execution_results")
            if not isinstance(raw_results, list):
                raise ServiceConfigurationError(
                    "deployment 批量推理响应缺少 execution_results"
                )
            if len(raw_results) != len(requests):
                raise ServiceConfigurationError(
                    "deployment 批量推理响应数量不一致",
                    details={
                        "request_count": len(requests),
                        "result_count": len(raw_results),
                    },
                )
            execution_results = tuple(
                deserialize_prediction_execution_result(
                    task_type=config.runtime_target.task_type,
                    payload=result_payload,
                )
                for result_payload in raw_results
            )
            instance_id = _require_response_str(payload, "instance_id")
        finally:
            if not request_started or request_completed:
                for owned_input in owned_inputs:
                    self._release_local_buffer(owned_input)

        return DeploymentProcessBatchExecution(
            deployment_instance_id=config.deployment_instance_id,
            instance_id=instance_id,
            execution_results=execution_results,
        )

    def _stage_prediction_input(
        self,
        *,
        request: PredictionRequest,
        owner_id: str,
    ) -> tuple[PredictionRequest, str | None]:
        """按同步或异步边界准备 deployment worker 输入。"""

        image_payload = getattr(request, "input_image_payload", None)
        if isinstance(image_payload, dict):
            normalized_payload = require_image_payload(image_payload)
        else:
            normalized_payload = {}
        if self.runtime_mode == "async":
            return self._prepare_async_object_store_input(
                request=request,
                normalized_payload=normalized_payload,
            )
        if normalized_payload.get("transport_kind") in {
            IMAGE_TRANSPORT_BUFFER,
            IMAGE_TRANSPORT_FRAME,
        }:
            return request, None
        local_buffer_io = self.local_buffer_io
        if local_buffer_io is None:
            raise ServiceConfigurationError(
                "deployment 推理图片必须使用 LocalBuffer 引用"
            )
        image_bytes = getattr(request, "input_image_bytes", None)
        source_name = getattr(request, "input_uri", None)
        source_is_local_path = False
        if image_bytes is None and normalized_payload:
            transport_kind = normalized_payload.get("transport_kind")
            if transport_kind == IMAGE_TRANSPORT_STORAGE:
                source_name = str(normalized_payload.get("object_key") or "")
            elif transport_kind == IMAGE_TRANSPORT_LOCAL_PATH:
                source_name = str(normalized_payload.get("local_path") or "")
                source_is_local_path = True
        if image_bytes is None:
            if not isinstance(source_name, str) or not source_name.strip():
                raise InvalidRequestError("deployment 推理缺少图片输入")
            source_path = (
                Path(source_name)
                if source_is_local_path
                else (
                    self.dataset_storage.resolve(source_name)
                    if self.dataset_storage is not None
                    else None
                )
            )
            if source_path is None or not source_path.is_file():
                raise InvalidRequestError(
                    "deployment 推理图片不存在",
                    details={"source": source_name},
                )
            image_bytes = source_path.read_bytes()
        writer = getattr(local_buffer_io, "write_bytes", None)
        if not callable(writer):
            raise ServiceConfigurationError("deployment 缺少 LocalBuffer 写入能力")
        media_type = str(
            normalized_payload.get("media_type")
            or guess_image_media_type(str(source_name or ""))
        )
        shape_value = normalized_payload.get("shape")
        shape = (
            tuple(int(item) for item in shape_value)
            if isinstance(shape_value, list | tuple)
            else ()
        )
        write_result = writer(
            content=bytes(image_bytes),
            owner_kind="deployment-request",
            owner_id=owner_id,
            media_type=media_type,
            shape=shape,
            dtype=_optional_text(normalized_payload.get("dtype")),
            layout=_optional_text(normalized_payload.get("layout")),
            pixel_format=_optional_text(normalized_payload.get("pixel_format")),
            ttl_seconds=self.settings.request_timeout_seconds + 60.0,
        )
        buffer_ref = write_result.buffer_ref
        return (
            replace_prediction_request_inputs(
                request=request,
                input_uri=None,
                input_image_bytes=None,
                input_image_payload={
                    "transport_kind": IMAGE_TRANSPORT_BUFFER,
                    "media_type": buffer_ref.media_type,
                    "buffer_ref": buffer_ref.model_dump(mode="json"),
                },
            ),
            write_result.lease.lease_id,
        )

    def _prepare_async_object_store_input(
        self,
        *,
        request: PredictionRequest,
        normalized_payload: dict[str, object],
    ) -> tuple[PredictionRequest, None]:
        """冻结异步输入为 ObjectStore key，不在父进程复制图片。"""

        if getattr(request, "input_image_bytes", None) is not None:
            raise InvalidRequestError(
                "持久异步 deployment 输入必须先保存为 ObjectStore key"
            )
        object_key: str | None = None
        if normalized_payload:
            if normalized_payload.get("transport_kind") != IMAGE_TRANSPORT_STORAGE:
                raise InvalidRequestError(
                    "持久异步 deployment 不接受短期 LocalBuffer 或本机路径引用"
                )
            candidate = normalized_payload.get("object_key")
            object_key = candidate.strip() if isinstance(candidate, str) else None
        if object_key is None:
            candidate = getattr(request, "input_uri", None)
            object_key = candidate.strip() if isinstance(candidate, str) else None
        if not object_key:
            raise InvalidRequestError("持久异步 deployment 缺少 ObjectStore key")
        if self.dataset_storage is None:
            raise ServiceConfigurationError("deployment 缺少 ObjectStore 读取能力")
        if not self.dataset_storage.resolve(object_key).is_file():
            raise InvalidRequestError(
                "deployment 推理图片不存在",
                details={"object_key": object_key},
            )
        return (
            replace_prediction_request_inputs(
                request=request,
                input_uri=object_key,
                input_image_bytes=None,
                input_image_payload=None,
            ),
            None,
        )

    def _allocate_preview_output(
        self,
        *,
        request: PredictionRequest,
        owner_id: str,
    ) -> BufferLease | None:
        """为 embedded 结果图片预分配 LocalBuffer 槽位。"""

        if not bool(getattr(request, "save_result_image", False)):
            return None
        local_buffer_io = self.local_buffer_io
        if local_buffer_io is None:
            raise ServiceConfigurationError(
                "结果图片请求必须提供预分配 LocalBuffer lease"
            )
        settings = getattr(local_buffer_io, "settings", None)
        allocate = getattr(local_buffer_io, "allocate_buffer", None)
        if settings is None or not callable(allocate):
            raise ServiceConfigurationError("deployment 缺少 LocalBuffer 预分配能力")
        return allocate(
            content_length=resolve_preview_reservation_length(request, settings),
            owner_kind="deployment-preview",
            owner_id=owner_id,
            ttl_seconds=self.settings.request_timeout_seconds + 60.0,
        )

    def _materialize_preview_output(
        self,
        *,
        execution_result: PredictionExecutionResult,
        preview_output_lease: BufferLease | None,
        preview_transfer: dict[str, object] | None,
    ) -> PredictionExecutionResult:
        """提交 worker 写完的结果图，并只在业务进程公开边界读取 bytes。"""

        if preview_transfer is None:
            self._release_local_buffer_lease(preview_output_lease)
            return execution_result
        if preview_output_lease is None:
            raise ServiceConfigurationError("结果图片 LocalBuffer 传输状态不一致")
        size = preview_transfer.get("size")
        media_type = preview_transfer.get("media_type")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ServiceConfigurationError("结果图片 LocalBuffer 长度不合法")
        if size > preview_output_lease.allocation_capacity_bytes:
            raise ServiceConfigurationError("结果图片超出 LocalBuffer 预留 extent")
        if not isinstance(media_type, str) or not media_type.strip():
            raise ServiceConfigurationError("结果图片 LocalBuffer 媒体类型缺失")
        local_buffer_io = self.local_buffer_io
        commit = getattr(local_buffer_io, "commit_buffer", None)
        read = getattr(local_buffer_io, "read_buffer_ref", None)
        if not callable(commit) or not callable(read):
            raise ServiceConfigurationError("deployment 缺少 LocalBuffer 提交能力")
        committed = commit(
            lease=preview_output_lease,
            media_type=media_type.strip(),
            content_length=size,
        )
        try:
            preview_image_bytes = bytes(
                read(BufferRef.model_validate(committed.buffer_ref))
            )
        finally:
            self._release_local_buffer_lease(committed.lease)
        return replace(
            execution_result,
            preview_image_bytes=preview_image_bytes,
        )

    def _validate_object_store_preview_output(
        self,
        *,
        expected_object_key: str,
        preview_transfer: dict[str, object] | None,
    ) -> None:
        """校验 worker 已原子发布请求专属的异步结果图片。"""

        if preview_transfer is None:
            raise ServiceConfigurationError("异步结果图片缺少 ObjectStore 传输状态")
        object_key = preview_transfer.get("object_key")
        size = preview_transfer.get("size")
        media_type = preview_transfer.get("media_type")
        if object_key != expected_object_key:
            raise ServiceConfigurationError("异步结果图片 ObjectStore key 不一致")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ServiceConfigurationError("异步结果图片长度不合法")
        if not isinstance(media_type, str) or not media_type.strip():
            raise ServiceConfigurationError("异步结果图片媒体类型缺失")
        if self.dataset_storage is None:
            raise ServiceConfigurationError("deployment 缺少 ObjectStore 读取能力")
        output_path = self.dataset_storage.resolve(expected_object_key)
        if not output_path.is_file() or output_path.stat().st_size != size:
            raise ServiceConfigurationError("异步结果图片没有完整写入 ObjectStore")

    def _release_local_buffer(
        self,
        owned_input: str | None,
    ) -> None:
        """释放当前请求创建的图片输入 lease。"""

        if owned_input is None:
            return
        release = getattr(self.local_buffer_io, "release", None)
        if callable(release):
            release(owned_input)

    def _release_local_buffer_lease(self, lease: BufferLease | None) -> None:
        """释放当前请求创建的结果图片 lease。"""

        if lease is None:
            return
        release = getattr(self.local_buffer_io, "release", None)
        if callable(release):
            release(lease.lease_id)

    def _ensure_state(self, config: DeploymentProcessConfig) -> _DeploymentProcessState:
        """读取或初始化指定 deployment 的监督状态。"""

        self._validate_config(config)
        with self._lock:
            state = self._deployments.get(config.deployment_instance_id)
            if state is not None and _build_config_signature(
                state.config
            ) != _build_config_signature(config):
                # 同一 deployment id 切换 runtime 配置前必须先完整关闭旧进程。
                # 否则旧 state 会从字典中消失，其进程、CPU reservation 和 GPU lease
                # 都无法再被 supervisor 回收。
                with state.lock:
                    state.desired_running = False
                    self._stop_process_locked(state)
                    self._release_device_lease_locked(state)
                self.cpu_device_resource_manager.release(
                    owner_id=self._resource_owner_id,
                    deployment_instance_id=config.deployment_instance_id,
                )
                state = None
            if state is None:
                state = _DeploymentProcessState(config=config)
                self._deployments[config.deployment_instance_id] = state
            return state

    def _require_running_process(self, state: _DeploymentProcessState) -> None:
        """校验 deployment 已完成预热；未就绪时立即拒绝。"""

        with state.lock:
            process = state.process
            process_running = process is not None and process.is_alive()
            accepting_inference = state.accepting_inference
        if not process_running:
            raise InvalidRequestError(
                "当前 deployment 进程尚未启动",
                details={
                    "deployment_instance_id": state.config.deployment_instance_id,
                    "runtime_mode": self.runtime_mode,
                },
            )
        if not accepting_inference:
            raise InvalidRequestError(
                "当前 deployment 正在加载或预热，尚未就绪",
                details={
                    "deployment_instance_id": state.config.deployment_instance_id,
                    "runtime_mode": self.runtime_mode,
                    "process_state": "starting",
                    "retryable": True,
                },
            )

    def _send_request(
        self,
        *,
        state: _DeploymentProcessState,
        action: str,
        payload: dict[str, object] | None = None,
        timeout_seconds: float | None = None,
        expected: Any = None,
    ) -> dict[str, object]:
        """向指定 deployment 子进程发送一条命令并等待响应。"""

        request_id = uuid4().hex
        pending = _PendingResponse()
        with state.lock:
            if expected is not None:
                self._require_warming_process(state, expected)
            process = state.process
            request_queue = state.request_queue
            if process is None or request_queue is None or not process.is_alive():
                raise InvalidRequestError(
                    "当前 deployment 进程尚未启动",
                    details={
                        "deployment_instance_id": state.config.deployment_instance_id,
                        "runtime_mode": self.runtime_mode,
                    },
                )
            state.pending_responses[request_id] = pending
            request_queue.put(
                {
                    "request_id": request_id,
                    "action": action,
                    "payload": dict(payload or {}),
                }
            )
        effective_timeout_seconds = (
            self.settings.request_timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )
        wait_started_at = monotonic()
        budget = max(0.1, effective_timeout_seconds)
        if action == "warmup":
            # 自动拉起时调用者就是监控线程。不能依赖它下一轮扫描来报告子进程死亡。
            deadline = wait_started_at + budget
            while True:
                remaining = deadline - monotonic()
                completed = pending.event.wait(timeout=max(0.0, min(0.2, remaining)))
                if completed or remaining <= 0:
                    break
                with state.lock:
                    if pending.event.is_set():
                        completed = True
                        break
                    if state.process is not process or not process.is_alive():
                        state.pending_responses.pop(request_id, None)
                        raise ServiceConfigurationError(
                            "部署子进程在预热回执前退出或更换",
                            details={
                                "deployment_instance_id": state.config.deployment_instance_id,
                                "runtime_mode": self.runtime_mode, "request_id": request_id,
                                "process_id": process.pid, "exit_code": process.exitcode,
                                "last_phase": pending.phase,
                                "worker_phase": state.bootstrap_phase,
                            },
                        )
        else:
            completed = pending.event.wait(timeout=budget)
        if not completed:
            with state.lock:
                state.pending_responses.pop(request_id, None)
                process_id = process.pid
                process_alive = state.process is process and process.is_alive()
                worker_phase = state.bootstrap_phase if state.process is process else "replaced"
            now = monotonic()
            elapsed_ms = round((now - wait_started_at) * 1000.0, 3)
            raise OperationTimeoutError(
                "等待 deployment 子进程响应超时",
                details={
                    "deployment_instance_id": state.config.deployment_instance_id,
                    "runtime_mode": self.runtime_mode,
                    "action": action,
                    "request_id": request_id,
                    "timeout_seconds": effective_timeout_seconds,
                    "elapsed_ms": elapsed_ms,
                    "process_id": process_id,
                    "process_alive": process_alive,
                    "last_phase": pending.phase,
                    "worker_phase": worker_phase,
                    "phase_elapsed_ms": round((now - (pending.phase_started or wait_started_at)) * 1000, 3),
                },
            )
        if pending.error_message is not None:
            raise ServiceConfigurationError(
                pending.error_message,
                details={
                    "deployment_instance_id": state.config.deployment_instance_id,
                    "runtime_mode": self.runtime_mode,
                    "action": action,
                    "request_id": request_id,
                },
            )
        response = pending.response or {}
        if response.get("ok") is True:
            payload_value = response.get("payload")
            if isinstance(payload_value, dict):
                return payload_value
            return {}
        error_payload = (
            response.get("error") if isinstance(response.get("error"), dict) else {}
        )
        error_code = str(error_payload.get("code") or "service_configuration_error")
        error_message = str(error_payload.get("message") or "deployment 子进程执行失败")
        error_details = (
            error_payload.get("details")
            if isinstance(error_payload.get("details"), dict)
            else {}
        )
        error_status_code = error_payload.get("status_code")
        if isinstance(error_status_code, bool) or not isinstance(
            error_status_code, int
        ):
            error_status_code = 500
        raise ServiceError(
            error_message,
            code=error_code,
            status_code=error_status_code,
            details=error_details,
        )

    def _start_process_locked(self, state: _DeploymentProcessState) -> None:
        """在持有状态锁时启动 deployment 子进程。"""

        if state.process is not None and state.process.is_alive():
            return
        self._acquire_device_lease_locked(state)
        try:
            effective_runtime_configuration = self.cpu_device_resource_manager.reserve(
                owner_id=self._resource_owner_id,
                deployment_instance_id=state.config.deployment_instance_id,
                runtime_mode=self.runtime_mode,
                runtime_configuration=state.config.runtime_configuration,
            )
        except BaseException:
            self._release_device_lease_locked(state)
            raise
        state.effective_runtime_configuration = effective_runtime_configuration
        worker_config = replace(
            state.config,
            effective_runtime_configuration=effective_runtime_configuration,
        )
        request_queue = None
        response_queue = None
        local_buffer_broker_event_channel = None
        try:
            request_queue = self._context.Queue()
            response_queue = self._context.Queue()
            state.response_stop_event = Event()
            worker_kwargs: dict[str, object] = {
                "config": worker_config,
                "dataset_storage_root_dir": self.dataset_storage_root_dir,
                "request_queue": request_queue,
                "response_queue": response_queue,
                "operator_thread_count": _resolve_worker_operator_thread_count(
                    effective_runtime_configuration,
                    runtime_target=worker_config.runtime_target,
                    configured_thread_count=self.settings.operator_thread_count,
                ),
                "supervisor_settings": self.settings.model_dump(mode="python"),
            }
            local_buffer_broker_event_channel = (
                self._resolve_local_buffer_broker_event_channel()
            )
            if local_buffer_broker_event_channel is not None:
                worker_kwargs["local_buffer_broker_event_channel"] = (
                    local_buffer_broker_event_channel
                )
            if self.local_buffer_direct_reader_settings is not None:
                worker_kwargs["local_buffer_direct_reader_settings"] = dict(
                    self.local_buffer_direct_reader_settings
                )
            process = self._context.Process(
                target=self.worker_target,
                kwargs=worker_kwargs,
                name=f"{self.runtime_mode}-{state.config.deployment_instance_id}",
                daemon=True,
            )
            process.start()
        except BaseException:
            self.cpu_device_resource_manager.release(
                owner_id=self._resource_owner_id,
                deployment_instance_id=state.config.deployment_instance_id,
            )
            state.effective_runtime_configuration = None
            self._release_device_lease_locked(state)
            if request_queue is not None:
                request_queue.close()
            if response_queue is not None:
                response_queue.close()
            _close_local_buffer_broker_event_channel(
                local_buffer_broker_event_channel
            )
            raise
        state.process = process
        state.request_queue = request_queue
        state.response_queue = response_queue
        state.local_buffer_broker_event_channel = local_buffer_broker_event_channel
        state.started_at_monotonic = monotonic()
        state.bootstrap_phase = "spawn-and-import"
        state.last_exit_code = None
        state.last_error = None
        state.accepting_inference = False
        state.warmed_instance_count = 0
        state.response_thread = Thread(
            target=self._run_response_loop,
            args=(state, response_queue, state.response_stop_event),
            daemon=True,
            name=f"deployment-response-{self.runtime_mode}-{state.config.deployment_instance_id}",
        )
        state.response_thread.start()

    def _start_process_with_capacity_locked(
        self, state: _DeploymentProcessState
    ) -> None:
        """在进程级运行数量上限内启动 deployment 子进程。"""

        if self._monitor_stop_event.is_set():
            raise InvalidRequestError("deployment supervisor 已停止接入，禁止启动模型进程")
        self._validate_process_start_supported_locked(state)
        try:
            _DEPLOYMENT_PROCESS_FLEET_LIMITER.start_with_capacity(
                state=state,
                max_running_process_count=self.settings.max_running_process_count,
                starter=lambda: self._start_process_locked(state),
            )
        except (InvalidRequestError, DeviceLeaseUnavailableError) as error:
            state.last_error = error.message
            self.cpu_device_resource_manager.release(
                owner_id=self._resource_owner_id,
                deployment_instance_id=state.config.deployment_instance_id,
            )
            raise

    def _validate_process_start_supported_locked(
        self, state: _DeploymentProcessState
    ) -> None:
        """在持有状态锁时校验当前 deployment 是否允许启动。"""

        try:
            validate_runtime_target_available(state.config.runtime_target)
        except InvalidRequestError as error:
            state.last_error = error.message
            raise

    def _stop_process_locked(self, state: _DeploymentProcessState) -> None:
        """在持有状态锁时停止 deployment 子进程。"""

        process = state.process
        request_queue = state.request_queue
        if process is None:
            self._cleanup_process_locked(state)
            return
        if process.is_alive() and request_queue is not None:
            try:
                request_queue.put(
                    {
                        "request_id": uuid4().hex,
                        "action": "shutdown",
                        "payload": {},
                    }
                )
                process.join(timeout=max(0.1, self.settings.shutdown_timeout_seconds))
            except Exception:
                pass
        process.stop_group(timeout=max(0.1, self.settings.shutdown_timeout_seconds))
        self._cleanup_process_locked(state)

    def _cleanup_process_locked(self, state: _DeploymentProcessState) -> None:
        """在持有状态锁时清理已退出 deployment 子进程资源。"""

        process = state.process
        if process is not None:
            process.stop_group(timeout=max(0.1, self.settings.shutdown_timeout_seconds))
        if process is not None and process.exitcode is not None:
            state.last_exit_code = process.exitcode
        state.response_stop_event.set()
        for queue in (state.request_queue, state.response_queue):
            if queue is not None:
                queue.cancel_join_thread()
                queue.close()
        state.process = None
        state.request_queue = None
        state.response_queue = None
        _close_local_buffer_broker_event_channel(
            state.local_buffer_broker_event_channel
        )
        state.local_buffer_broker_event_channel = None
        state.response_thread = None
        state.started_at_monotonic = None
        state.accepting_inference = False
        state.warmed_instance_count = 0
        for pending in state.pending_responses.values():
            pending.error_message = "deployment 子进程已经退出"
            pending.event.set()
        state.pending_responses.clear()
        if process is not None:
            process.close()

    def _acquire_device_lease_locked(self, state: _DeploymentProcessState) -> None:
        """在 deployment 启动边界登记常驻 shared GPU reservation。"""

        if state.device_lease is not None:
            return
        target = state.config.runtime_target
        if not _runtime_target_uses_cuda(target):
            return
        state.device_lease = self.device_lease_provider.acquire_cuda(
            target.device_name,
            mode=DeviceLeaseMode.SHARED,
            purpose="deployment",
            owner_id=(
                f"{self._resource_owner_id}:{self.runtime_mode}:"
                f"{state.config.deployment_instance_id}"
            ),
            timeout_seconds=(
                self.settings.device_leases.shared_acquire_timeout_seconds
            ),
        )

    @staticmethod
    def _release_device_lease_locked(state: _DeploymentProcessState) -> None:
        """在 deployment 停止或放弃自动恢复时释放常驻 reservation。"""

        lease = state.device_lease
        state.device_lease = None
        if lease is not None:
            lease.release()

    def _run_response_loop(
        self, state: _DeploymentProcessState, response_queue: Any, stop_event: Event
    ) -> None:
        """每代线程只读自己的队列和停止信号，旧线程不能接管新进程的响应。"""

        while not stop_event.is_set():
            try:
                message = response_queue.get(timeout=0.2)
            except Empty:
                continue
            except (ValueError, OSError, EOFError):
                return
            if not isinstance(message, dict):
                continue
            request_id = str(message.get("request_id") or "")
            if not request_id and message.get("bootstrap_phase"):
                with state.lock:
                    if state.response_stop_event is not stop_event or stop_event.is_set():
                        return
                    phase = state.bootstrap_phase = str(message["bootstrap_phase"])
                    started = state.started_at_monotonic
                    pid = state.process.pid if state.process is not None else None
                # 日志输出不能持有生命周期操作和请求超时处理所需的锁。
                if phase == "operator-threads" and started is not None and pid is not None:
                    report_startup_phase(f"deployment.{pid}.spawn-import", started)
                continue
            with state.lock:
                if state.response_stop_event is not stop_event or stop_event.is_set():
                    return
                pending = state.pending_responses.get(request_id)
                if pending is None:
                    continue
                if message.get("progress"):
                    pending.phase = str(message["progress"])
                    pending.phase_started = monotonic()
                    continue
                state.pending_responses.pop(request_id)
                pending.response = message
                pending.event.set()

    def _run_monitor_loop(self) -> None:
        """逐个巡检，单个通道创建进程或记录事件失败不得终止整个监督线程。"""
        while not self._monitor_stop_event.is_set():
            with self._lock:
                states = tuple(self._deployments.values())
            for state in states:
                if self._monitor_stop_event.is_set():
                    return
                try:
                    self._monitor_deployment(state)
                except Exception:  # 隔离单个通道的清理和事件存储故障
                    logging.getLogger(__name__).exception(
                        "部署巡检失败 id=%s mode=%s", state.config.deployment_instance_id, self.runtime_mode
                    )
            self._monitor_stop_event.wait(max(0.1, self.settings.monitor_interval_seconds))

    def _monitor_deployment(self, state: _DeploymentProcessState) -> None:
        """先记录退出的进程，再按当前意图决定是否重新启动和预热。"""
        crashed = None
        with state.lock:
            process = state.process
            if process is not None:
                if process.is_alive():
                    return
                exit_pid = process.pid
                exit_time = _now_isoformat()
                state.last_exit_code = process.exitcode
                crashed = self._build_status_from_locked_state(state)
                logging.getLogger(__name__).warning(
                    "部署子进程退出 id=%s mode=%s pid=%s exit_code=%s",
                    state.config.deployment_instance_id, self.runtime_mode, exit_pid,
                    f"0x{process.exitcode & 0xFFFFFFFF:08X}" if process.exitcode is not None else None,
                )
                try:
                    self._cleanup_process_locked(state)
                except Exception as error:  # noqa: BLE001 - 未确认旧进程退出时必须停止恢复
                    state.accepting_inference = False
                    state.desired_running = False
                    state.last_error = f"旧进程组未回收，禁止恢复：{error}"
                else:
                    if state.desired_running and self.settings.auto_restart:
                        increment_safe_counter(state.restart_counter)
                    else:
                        self.cpu_device_resource_manager.release(
                            owner_id=self._resource_owner_id,
                            deployment_instance_id=state.config.deployment_instance_id,
                        )
                        self._release_device_lease_locked(state)
            elif not state.desired_running or not self.settings.auto_restart:
                return
        if crashed is not None:
            self._record_deployment_status_event(
                crashed,
                event_type="deployment.crashed",
                message="deployment 进程异常退出",
                payload={"exited_process_id": exit_pid, "exit_observed_at": exit_time},
            )
        with state.lock:
            # 事件写入期间通道可能已被手动停止、替换或重新启动。
            if (state.process is not None or not state.desired_running or not self.settings.auto_restart
                    or self._monitor_stop_event.is_set() or monotonic() < state.next_restart_at_monotonic):
                return
            try:
                self._start_process_with_capacity_locked(state)
            except (ServiceError, DeviceLeaseUnavailableError, OSError, RuntimeError) as error:
                deferred = self._defer_restart_locked(state, error)
            else:
                deferred = None
                started = state.process
        if deferred is None:
            try:
                self._warm_process_until_ready(state=state, expected=started, force=False)
            except Exception as error:  # noqa: BLE001 - 只对本次重启的进程执行退避
                with state.lock:
                    if state.process is not started:
                        return
                    deferred = self._defer_restart_locked(state, error)
        if deferred is not None:
            self._record_deployment_status_event(
                deferred,
                event_type="deployment.restart.deferred",
                message="deployment 进程自动拉起已延后",
                payload={"restart_trigger": "process_exit"},
            )
            return
        with state.lock:
            if state.process is not started or not state.accepting_inference:
                return
            restarted = self._build_status_from_locked_state(state)
        self._record_deployment_status_event(
            restarted,
            event_type="deployment.restarted",
            message="deployment 进程已自动拉起",
            payload={"restart_trigger": "process_exit"},
        )

    def _defer_restart_locked(
        self, state: _DeploymentProcessState, error: Exception
    ) -> DeploymentProcessStatus:
        """创建或预热失败时对单个通道退避，调用端持有状态锁。"""
        state.accepting_inference = False
        state.last_error = str(error) or type(error).__name__
        state.consecutive_restart_failure_count += 1
        delay = min(30.0, 2.0 ** min(state.consecutive_restart_failure_count - 1, 5))
        state.next_restart_at_monotonic = monotonic() + delay
        if state.process is not None:
            self._stop_process_locked(state)
        return self._build_status_from_locked_state(state)

    def _is_process_running(self, state: _DeploymentProcessState) -> bool:
        """返回指定 deployment 子进程当前是否存活。"""

        with state.lock:
            process = state.process
            return process is not None and process.is_alive()

    def _resolve_local_buffer_broker_event_channel(
        self,
    ) -> LocalBufferBrokerEventChannel | None:
        """返回当前应传给 deployment worker 的 broker 事件通道。"""

        if self.local_buffer_broker_event_channel_provider is not None:
            return self.local_buffer_broker_event_channel_provider()
        return self.local_buffer_broker_event_channel

    def _build_status(self, state: _DeploymentProcessState) -> DeploymentProcessStatus:
        """根据内部监督状态构建公开 status 响应。"""

        with state.lock:
            return self._build_status_from_locked_state(state)

    def _build_status_from_locked_state(
        self,
        state: _DeploymentProcessState,
    ) -> DeploymentProcessStatus:
        """在持有状态锁时构建公开 status 响应。"""

        process = state.process
        process_id = process.pid if process is not None and process.is_alive() else None
        desired_state = "running" if state.desired_running else "stopped"
        if process is not None and process.is_alive():
            process_state = "running" if state.accepting_inference else "starting"
        elif state.desired_running and state.last_exit_code is not None:
            process_state = "crashed"
        else:
            process_state = "stopped"
        return DeploymentProcessStatus(
            deployment_instance_id=state.config.deployment_instance_id,
            runtime_mode=self.runtime_mode,
            instance_count=state.config.instance_count,
            desired_state=desired_state,
            process_state=process_state,
            process_id=process_id,
            auto_restart=self.settings.auto_restart,
            restart_count=normalize_safe_counter_value(state.restart_counter.value),
            restart_count_rollover_count=normalize_safe_counter_value(
                state.restart_counter.rollover_count
            ),
            last_exit_code=state.last_exit_code,
            last_error=state.last_error,
        )

    def _build_health(
        self,
        state: _DeploymentProcessState,
        payload: dict[str, object] | None,
    ) -> DeploymentProcessHealth:
        """根据监督状态和子进程返回构建健康视图。"""

        status = self._build_status(state)
        allocated_configuration = (
            state.effective_runtime_configuration or state.config.runtime_configuration
        )
        allocated_configuration_payload = serialize_deployment_runtime_configuration(
            allocated_configuration
        )
        cpu_resource_snapshot = self.cpu_device_resource_manager.snapshot()
        cpu_resource_warnings = self.cpu_device_resource_manager.warnings(
            owner_id=self._resource_owner_id,
            deployment_instance_id=state.config.deployment_instance_id,
        )
        device_lease_payload = (
            state.device_lease.info.to_dict()
            if state.device_lease is not None
            else None
        )
        device_lease_provider_snapshot = self.device_lease_provider.snapshot()
        if payload is None:
            return DeploymentProcessHealth(
                deployment_instance_id=status.deployment_instance_id,
                runtime_mode=status.runtime_mode,
                instance_count=status.instance_count,
                desired_state=status.desired_state,
                process_state=status.process_state,
                process_id=status.process_id,
                auto_restart=status.auto_restart,
                restart_count=status.restart_count,
                restart_count_rollover_count=status.restart_count_rollover_count,
                last_exit_code=status.last_exit_code,
                last_error=status.last_error,
                requested_runtime_configuration=(
                    serialize_deployment_runtime_configuration(
                        state.config.runtime_configuration
                    )
                ),
                effective_runtime_configuration={
                    "allocated_runtime_configuration": (
                        allocated_configuration_payload
                    ),
                    "cpu_device_resource_manager": cpu_resource_snapshot,
                    "device_lease": device_lease_payload,
                    "device_lease_provider": device_lease_provider_snapshot,
                },
                configuration_warnings=cpu_resource_warnings,
            )
        keep_warm_payload = (
            payload.get("keep_warm")
            if isinstance(payload.get("keep_warm"), dict)
            else None
        )
        local_buffer_broker_payload = (
            payload.get("local_buffer_broker")
            if isinstance(payload.get("local_buffer_broker"), dict)
            else {}
        )
        instances_payload = (
            payload.get("instances")
            if isinstance(payload.get("instances"), list)
            else []
        )
        instances = tuple(
            DeploymentProcessInstanceHealth(
                instance_id=str(item.get("instance_id") or ""),
                healthy=bool(item.get("healthy") is True),
                warmed=bool(item.get("warmed") is True),
                busy=bool(item.get("busy") is True),
                inference_count=normalize_safe_counter_value(
                    _read_response_optional_int(item, "inference_count")
                ),
                inference_count_rollover_count=normalize_safe_counter_value(
                    _read_response_optional_int(
                        item, "inference_count_rollover_count"
                    )
                ),
                error_count=normalize_safe_counter_value(
                    _read_response_optional_int(item, "error_count")
                ),
                error_count_rollover_count=normalize_safe_counter_value(
                    _read_response_optional_int(item, "error_count_rollover_count")
                ),
                last_error=str(item.get("last_error"))
                if item.get("last_error") is not None
                else None,
            )
            for item in instances_payload
            if isinstance(item, dict)
        )
        process_id = (
            _read_response_optional_int(payload, "process_id") or status.process_id
        )
        effective_runtime_configuration = _read_response_dict(
            payload, "effective_runtime_configuration"
        )
        effective_runtime_configuration["allocated_runtime_configuration"] = (
            allocated_configuration_payload
        )
        effective_runtime_configuration["cpu_device_resource_manager"] = (
            cpu_resource_snapshot
        )
        effective_runtime_configuration["device_lease"] = device_lease_payload
        effective_runtime_configuration["device_lease_provider"] = (
            device_lease_provider_snapshot
        )
        configuration_warnings = tuple(
            dict.fromkeys(
                (
                    *_read_response_string_tuple(payload, "configuration_warnings"),
                    *cpu_resource_warnings,
                )
            )
        )
        return DeploymentProcessHealth(
            deployment_instance_id=status.deployment_instance_id,
            runtime_mode=status.runtime_mode,
            instance_count=status.instance_count,
            desired_state=status.desired_state,
            process_state=status.process_state,
            process_id=process_id,
            auto_restart=status.auto_restart,
            restart_count=status.restart_count,
            restart_count_rollover_count=status.restart_count_rollover_count,
            last_exit_code=status.last_exit_code,
            last_error=status.last_error,
            healthy_instance_count=_read_response_optional_int(
                payload, "healthy_instance_count"
            )
            or 0,
            warmed_instance_count=_read_response_optional_int(
                payload, "warmed_instance_count"
            )
            or 0,
            pinned_output_total_bytes=_read_response_optional_int(
                payload, "pinned_output_total_bytes"
            )
            or 0,
            instances=instances,
            keep_warm=_deserialize_keep_warm_status(keep_warm_payload),
            local_buffer_broker=dict(local_buffer_broker_payload),
            requested_runtime_configuration=(
                _read_response_dict(payload, "requested_runtime_configuration")
                or serialize_deployment_runtime_configuration(
                    state.config.runtime_configuration
                )
            ),
            effective_runtime_configuration=effective_runtime_configuration,
            configuration_warnings=configuration_warnings,
        )

    @staticmethod
    def _validate_config(config: DeploymentProcessConfig) -> None:
        """校验 deployment 进程配置。"""

        if not config.deployment_instance_id.strip():
            raise InvalidRequestError("deployment_instance_id 不能为空")
        if config.instance_count <= 0:
            raise InvalidRequestError(
                "instance_count 必须大于 0",
                details={"instance_count": config.instance_count},
            )

    @staticmethod
    def _status_changed(
        previous_status: DeploymentProcessStatus,
        current_status: DeploymentProcessStatus,
    ) -> bool:
        """判断 deployment 状态是否发生了需要记录的变化。"""

        return (
            previous_status.desired_state != current_status.desired_state
            or previous_status.process_state != current_status.process_state
            or previous_status.process_id != current_status.process_id
            or previous_status.restart_count != current_status.restart_count
            or previous_status.last_exit_code != current_status.last_exit_code
            or previous_status.last_error != current_status.last_error
        )

    def _record_deployment_status_event(
        self,
        status: DeploymentProcessStatus,
        *,
        event_type: str,
        message: str,
        payload: dict[str, object] | None = None,
    ) -> DeploymentProcessEvent:
        """把 deployment status 变化写入事件回放并同步发布。"""

        return self._append_deployment_event(
            deployment_instance_id=status.deployment_instance_id,
            event_type=event_type,
            message=message,
            payload={
                **_build_status_event_payload(status),
                **dict(payload or {}),
            },
        )

    def _record_deployment_health_event(
        self,
        health: DeploymentProcessHealth,
        *,
        event_type: str,
        message: str,
        payload: dict[str, object] | None = None,
    ) -> DeploymentProcessEvent:
        """把 deployment health 快照写入事件回放并同步发布。"""

        return self._append_deployment_event(
            deployment_instance_id=health.deployment_instance_id,
            event_type=event_type,
            message=message,
            payload={
                **_build_health_event_payload(health),
                **dict(payload or {}),
            },
        )

    def _append_deployment_event(
        self,
        *,
        deployment_instance_id: str,
        event_type: str,
        message: str,
        payload: dict[str, object] | None = None,
    ) -> DeploymentProcessEvent:
        """向 deployment 事件文件追加一条事件并发布到事件总线。"""

        event = append_deployment_process_event(
            dataset_storage_root_dir=self.dataset_storage_root_dir,
            deployment_instance_id=deployment_instance_id,
            runtime_mode=self.runtime_mode,
            event_type=event_type.strip() or "deployment.updated",
            created_at=_now_isoformat(),
            message=message.strip() or "deployment 事件",
            payload=dict(payload or {}),
        )
        if self.service_event_bus is not None:
            self.service_event_bus.publish(
                build_deployment_process_service_event(event)
            )
        self._publish_project_summary_event(event)
        return event

    def _publish_project_summary_event(self, event: DeploymentProcessEvent) -> None:
        """按需为 deployment 生命周期事件发布项目级聚合更新。"""

        if not should_publish_project_summary_for_deployment_event(event.event_type):
            return
        session_factory = getattr(self, "session_factory", None)
        dataset_storage = getattr(self, "dataset_storage", None)
        if session_factory is None or dataset_storage is None:
            return
        state = self._resolve_project_summary_state(event.deployment_instance_id)
        if state is None:
            return
        project_id = state.config.project_id.strip()
        if not project_id:
            return
        publish_project_summary_event(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            service_event_bus=self.service_event_bus,
            project_id=project_id,
            topic=PROJECT_SUMMARY_TOPIC_DEPLOYMENTS,
            source_stream="deployments.events",
            source_resource_kind="deployment_instance",
            source_resource_id=event.deployment_instance_id,
        )

    def _resolve_project_summary_state(
        self, deployment_instance_id: str
    ) -> object | None:
        """按 deployment id 读取当前监督器内部的状态对象。"""

        deployments = getattr(self, "_deployments", None)
        if isinstance(deployments, dict):
            state = deployments.get(deployment_instance_id)
            if state is not None:
                return state
        states = getattr(self, "_states", None)
        if isinstance(states, dict):
            return states.get(deployment_instance_id)
        return None


def _close_local_buffer_broker_event_channel(
    channel: LocalBufferBrokerEventChannel | None,
) -> None:
    """关闭 deployment worker 对应的 broker client channel。"""

    if channel is None:
        return
    LocalBufferBrokerClient(channel).close()


def _build_config_signature(config: DeploymentProcessConfig) -> tuple[object, ...]:
    """把 deployment 进程配置转换为稳定比较签名。"""

    runtime_target = config.runtime_target
    return (
        config.deployment_instance_id,
        config.instance_count,
        runtime_target.runtime_backend,
        runtime_target.runtime_artifact_storage_uri,
        runtime_target.runtime_artifact_file_type,
        runtime_target.model_version_id,
        runtime_target.model_build_id,
        runtime_target.device_name,
        runtime_target.input_size,
        runtime_target.labels,
        repr(config.runtime_configuration),
    )


def _runtime_target_uses_cuda(runtime_target: RuntimeTargetSnapshot) -> bool:
    """只识别 NVIDIA CUDA runtime；OpenVINO GPU 可能是 Intel GPU，不在此协调。"""

    device_name = runtime_target.device_name.strip().lower()
    return (
        runtime_target.runtime_backend in {"pytorch", "tensorrt"}
        and (device_name == "cuda" or device_name.startswith("cuda:"))
    )


def _resolve_worker_operator_thread_count(
    runtime_configuration: DeploymentRuntimeConfiguration,
    *,
    runtime_target: RuntimeTargetSnapshot,
    configured_thread_count: int | str,
) -> int:
    """自动模式只为 CPU 上计算密集的 PatchCore ONNX 会话分配有限并行度。"""

    if configured_thread_count == "auto":
        if (
            runtime_target.runtime_backend == "onnxruntime"
            and runtime_target.device_name.strip().lower() == "cpu"
            and runtime_target.model_type == "patchcore"
        ):
            # 实例各有独立线程池，限制总并行度，避免默认占满整机。
            cores = int(read_cpu_hardware_summary()["cpu_physical_core_count"])
            return max(1, min(4, cores) // runtime_configuration.instance_count)
        return 1
    configured_thread_count = int(configured_thread_count)
    options = runtime_configuration.backend_options
    if not isinstance(options, OpenVinoCpuRuntimeOptions):
        return max(1, configured_thread_count)
    threads_per_instance = options.inference_num_threads
    if not isinstance(threads_per_instance, int):  # pragma: no cover
        return max(1, configured_thread_count)
    effective_thread_count = runtime_configuration.instance_count * threads_per_instance
    return max(1, min(configured_thread_count, effective_thread_count))


def _now_isoformat() -> str:
    """返回当前 UTC 时间的 ISO8601 字符串。"""

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _build_status_event_payload(status: DeploymentProcessStatus) -> dict[str, object]:
    """构造 deployment status 事件的标准 payload。"""

    payload: dict[str, object] = {
        "runtime_mode": status.runtime_mode,
        "desired_state": status.desired_state,
        "process_state": status.process_state,
        "instance_count": status.instance_count,
        "auto_restart": status.auto_restart,
        "restart_count": status.restart_count,
        "restart_count_rollover_count": status.restart_count_rollover_count,
    }
    if status.process_id is not None:
        payload["process_id"] = status.process_id
    if status.last_exit_code is not None:
        payload["last_exit_code"] = status.last_exit_code
    if status.last_error is not None:
        payload["last_error"] = status.last_error
    return payload


def _build_health_event_payload(health: DeploymentProcessHealth) -> dict[str, object]:
    """构造 deployment health 事件的标准 payload。"""

    payload = {
        **_build_status_event_payload(
            DeploymentProcessStatus(
                deployment_instance_id=health.deployment_instance_id,
                runtime_mode=health.runtime_mode,
                instance_count=health.instance_count,
                desired_state=health.desired_state,
                process_state=health.process_state,
                process_id=health.process_id,
                auto_restart=health.auto_restart,
                restart_count=health.restart_count,
                restart_count_rollover_count=health.restart_count_rollover_count,
                last_exit_code=health.last_exit_code,
                last_error=health.last_error,
            )
        ),
        "healthy_instance_count": health.healthy_instance_count,
        "warmed_instance_count": health.warmed_instance_count,
        "pinned_output_total_bytes": health.pinned_output_total_bytes,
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
            for item in health.instances
        ],
        "local_buffer_broker": dict(health.local_buffer_broker),
    }
    if health.keep_warm is not None:
        payload["keep_warm"] = {
            "enabled": health.keep_warm.enabled,
            "activated": health.keep_warm.activated,
            "paused": health.keep_warm.paused,
            "idle": health.keep_warm.idle,
            "interval_seconds": health.keep_warm.interval_seconds,
            "yield_timeout_seconds": health.keep_warm.yield_timeout_seconds,
            "success_count": health.keep_warm.success_count,
            "success_count_rollover_count": health.keep_warm.success_count_rollover_count,
            "error_count": health.keep_warm.error_count,
            "error_count_rollover_count": health.keep_warm.error_count_rollover_count,
            "last_error": health.keep_warm.last_error,
        }
    return payload


def _deserialize_keep_warm_status(
    payload: dict[str, object] | None,
) -> DeploymentProcessKeepWarmStatus | None:
    """从子进程返回中反序列化 keep-warm 状态。"""

    if payload is None:
        return None
    return DeploymentProcessKeepWarmStatus(
        enabled=bool(payload.get("enabled") is True),
        activated=bool(payload.get("activated") is True),
        paused=bool(payload.get("paused") is True),
        idle=bool(payload.get("idle") is True),
        interval_seconds=float(payload.get("interval_seconds") or 0.0),
        yield_timeout_seconds=float(payload.get("yield_timeout_seconds") or 0.0),
        success_count=int(payload.get("success_count") or 0),
        success_count_rollover_count=int(
            payload.get("success_count_rollover_count") or 0
        ),
        error_count=int(payload.get("error_count") or 0),
        error_count_rollover_count=int(payload.get("error_count_rollover_count") or 0),
        last_error=str(payload.get("last_error"))
        if payload.get("last_error") is not None
        else None,
    )


def _require_response_str(payload: dict[str, object], key: str) -> str:
    """从子进程响应中读取必填字符串字段。"""

    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ServiceConfigurationError(
        "deployment 子进程返回缺少必要字符串字段", details={"field": key}
    )


def _read_optional_payload_dict(
    payload: dict[str, object],
    key: str,
) -> dict[str, object] | None:
    """读取可选对象字段；存在但类型错误时拒绝静默降级。"""

    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ServiceConfigurationError(
            "deployment 子进程返回对象字段格式无效",
            details={"field": key},
        )
    return {str(item_key): item_value for item_key, item_value in value.items()}


def _optional_text(value: object) -> str | None:
    """把可选元数据规整为非空字符串。"""

    return value.strip() if isinstance(value, str) and value.strip() else None


def _require_response_int(payload: dict[str, object], key: str) -> int:
    """从子进程响应中读取必填整数。"""

    value = payload.get(key)
    if isinstance(value, int):
        return value
    raise ServiceConfigurationError(
        "deployment 子进程返回缺少必要整数字段", details={"field": key}
    )


def _read_response_optional_int(payload: dict[str, object], key: str) -> int | None:
    """从子进程响应中读取可选整数。"""

    value = payload.get(key)
    if isinstance(value, int):
        return value
    return None


def _read_response_optional_float(payload: dict[str, object], key: str) -> float | None:
    """从子进程响应中读取可选浮点数。"""

    value = payload.get(key)
    if isinstance(value, int | float):
        return float(value)
    return None


def _read_response_optional_bytes(payload: dict[str, object], key: str) -> bytes | None:
    """从子进程响应中读取可选字节串。"""

    value = payload.get(key)
    if isinstance(value, bytes):
        return value
    return None


def _read_response_dict(payload: dict[str, object], key: str) -> dict[str, object]:
    """读取响应中的对象字段。"""

    value = payload.get(key)
    if not isinstance(value, dict):
        return {}
    return {str(item_key): item_value for item_key, item_value in value.items()}


def _read_response_string_tuple(
    payload: dict[str, object],
    key: str,
) -> tuple[str, ...]:
    """读取响应中的字符串数组。"""

    value = payload.get(key)
    if not isinstance(value, list | tuple):
        return ()
    return tuple(str(item) for item in value if isinstance(item, str))
