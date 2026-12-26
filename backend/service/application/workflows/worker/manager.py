"""workflow runtime worker 管理器。"""

from __future__ import annotations

import logging
import math
import socket
from collections.abc import Callable, Iterable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from queue import Empty, SimpleQueue
from threading import BoundedSemaphore, Event, Lock, RLock, Thread, current_thread
from time import monotonic, perf_counter
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4
from weakref import WeakValueDictionary

from backend.contracts.buffers.lease_ownership import LeaseOwnershipReceipt
from backend.contracts.workflows.entries import ROUTE_KEY
from ..project_runtime.variables import bindings as project_bindings
from .variables import InstanceVariables
from .groups import RuntimeGroups
from .group_management import ExecutionGroups
from backend.contracts.workflows.device_status import (
    RuntimeDeviceAction,
    RuntimeDeviceStatus,
)
from backend.runtime.processes.managed_spawn import managed_spawn_context
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    OperationTimeoutError,
    ResourceConflictError,
    ServiceConfigurationError,
    ServiceError,
    WorkflowRuntimeBusyError,
)
from backend.service.application.local_buffers import (
    LocalBufferBrokerClient,
    LocalBufferBrokerEventChannel,
)
from backend.service.application.workflows.execution_cleanup import (
    WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_OBJECT,
    WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
    WORKFLOW_EXECUTION_CLEANUP_KIND_LOCAL_BUFFER_LEASE,
    WORKFLOW_EXECUTION_TIMEOUT_SECONDS_KEY,
    build_process_safe_execution_metadata,
    list_registered_execution_cleanups,
)
from backend.service.application.workflows.runtime.policies import (
    should_return_workflow_timing_metadata,
)
from backend.service.application.workflows.runtime_app_events import (
    append_workflow_app_runtime_event,
)
from backend.service.application.workflows.runtime_preview import RuntimePreviewChannel
from backend.service.application.workflows.trigger_sources.output_delivery import (
    WORKFLOW_OUTPUT_DELIVERY_PLAN_METADATA_KEY,
    WorkflowOutputDeliveryPlan,
)
from backend.service.application.workflows.worker import process as worker_process
from backend.service.application.workflows.worker.device_actions import (
    DEVICE_ACTION_TIMEOUT_SECONDS,
    require_advertised_action,
)
from backend.service.application.workflows.worker.health import (
    WorkflowRuntimeWorkerInstance,
    WorkflowRuntimeWorkerState,
    build_parent_broker_channel_summary,
    build_synthetic_runtime_state,
    deserialize_runtime_state,
    now_isoformat,
    try_deserialize_runtime_state_message,
)
from backend.service.application.workflows.worker.messages import (
    WorkflowRuntimeAsyncRunCallbacks,
    WorkflowRuntimeWorkerRunResult,
    deserialize_run_result,
    resolve_backend_service_settings,
    try_deserialize_run_result_worker_state,
)
from backend.service.application.workflows.worker.messages import (
    WorkflowRuntimePendingResponse as _WorkflowRuntimePendingResponse,
)
from backend.service.application.workflows.worker.startup import (
    build_recovery_failure,
    missing_cuda_for_snapshot,
    read_startup_failure,
    recovery_blocked,
)
from backend.service.domain.workflows.workflow_runtime_records import WorkflowAppRuntime
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)
from backend.service.settings import BackendServiceSettings

if TYPE_CHECKING:
    from backend.service.application.deployments import (
        PublishedInferenceGateway,
        PublishedInferenceGatewayDispatcher,
        PublishedInferenceGatewayEventChannel,
    )


LOGGER = logging.getLogger(__name__)
# 从开始巡检到下一轮的最长计划间隔，节点唤醒判定与等待上限共用。
_MONITOR_INTERVAL_SECONDS = 0.5


@dataclass
class _WorkflowRuntimeProcessHandle:
    """描述父进程中维护的单个 runtime worker 句柄。"""

    workflow_runtime_id: str
    process: Any
    request_queue: Any
    response_queue: Any
    run_cancellation_event: Any = None
    group_id: str = "default"
    logical_instance_id: str | None = None
    routes: dict | None = field(default=None, repr=False)
    dependencies: dict = field(default_factory=dict, repr=False)
    variables: InstanceVariables = field(default_factory=InstanceVariables, repr=False)
    project_bindings: dict = field(default_factory=dict, repr=False)
    project_id: str = ""
    state_routes: dict = field(default_factory=dict, repr=False)
    task_submitters: frozenset = field(default_factory=frozenset, repr=False)
    task_routes: dict = field(default_factory=dict, repr=False)
    # 内部事件沿用实例创建人，外部调用者不能用同名字符串替代。
    runtime_owner: str | None = None
    interval_stats: dict = field(default_factory=dict, repr=False)
    startup_timings_ms: dict[str, object] | None = field(default=None, repr=False)
    startup_changes: dict[str, object] = field(default_factory=dict, repr=False)
    workflow_runtime_revision_id: str | None = None
    runtime_generation: int = 0
    expected_snapshot_fingerprint: str | None = None
    worker_instance_id: str | None = None
    local_buffer_broker_event_channel: LocalBufferBrokerEventChannel | None = None
    published_inference_gateway_channel: (
        PublishedInferenceGatewayEventChannel | None
    ) = None
    published_inference_gateway_dispatcher: (
        PublishedInferenceGatewayDispatcher | None
    ) = None
    heartbeat_interval_seconds: int = 5
    heartbeat_timeout_seconds: int = 15
    response_thread: Thread | None = None
    response_stop_event: Event = field(default_factory=Event, repr=False)
    pending_responses: dict[str, _WorkflowRuntimePendingResponse] = field(
        default_factory=dict, repr=False
    )
    active_callers: dict[str, tuple] = field(default_factory=dict, repr=False)
    active_run_request_ids: dict[str, str] = field(default_factory=dict, repr=False)
    active_node_invocations: dict[str, "_NodePackInvocation"] = field(
        default_factory=dict, repr=False
    )
    node_timeout_states: dict[str, "_NodePackRunTimeout"] = field(
        default_factory=dict, repr=False
    )
    started_event: Event = field(default_factory=Event, repr=False)
    startup_error: ServiceError | None = None
    request_lock: Lock = field(default_factory=Lock, repr=False)
    device_action_active: bool = False
    active_execution_token_id: str | None = None
    active_execution_run_id: str | None = None
    state_lock: Lock = field(default_factory=Lock, repr=False)
    cleanup_lock: Lock = field(default_factory=Lock, repr=False)
    latest_runtime_state: WorkflowRuntimeWorkerState | None = None
    latest_runtime_state_monotonic: float | None = None
    expected_shutdown: bool = False
    cleanup_completed: bool = False
    # 启动中的进程也属于使用者，整组回收完成才能释放安装库引用。
    package_scope: ExitStack | None = field(default=None, repr=False)
    preview_channel: RuntimePreviewChannel | None = None
    heartbeat_timeout_reported: bool = False
    background_failure_reported: bool = False
    pending_resource_cleanups: dict[str, dict[str, object]] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class WorkflowRuntimeExecutionToken:
    """固定一次真实 Runtime 执行权及其 worker identity。"""

    token_id: str
    workflow_runtime_id: str
    workflow_run_id: str
    workflow_runtime_revision_id: str
    runtime_generation: int
    snapshot_fingerprint: str
    worker_instance_id: str
    acquisition_mode: str
    acquired_at_monotonic: float
    wait_ms: float
    _handle: _WorkflowRuntimeProcessHandle = field(repr=False, compare=False)


@dataclass(frozen=True)
class _NodePackInvocation:
    """父进程正在监督的一次 Node Pack handler 调用。"""

    workflow_run_id: str
    node_invocation_id: str
    node_id: str
    node_pack_id: str
    deadline_monotonic: float
    kill_grace_seconds: float
    runtime_generation: int


@dataclass(frozen=True)
class _NodePackRunTimeout:
    """一次 Run 已固化且不可撤销的首个 Node Pack timeout。"""

    workflow_run_id: str
    request_id: str
    node_invocation_id: str
    node_id: str
    node_pack_id: str
    deadline_monotonic: float
    observed_monotonic: float
    force_kill_deadline_monotonic: float
    runtime_generation: int


@dataclass
class _WorkflowRuntimeAsyncRunHandle:
    """描述父进程中维护的一条异步 WorkflowRun 句柄。"""

    workflow_app_runtime: WorkflowAppRuntime
    workflow_run_id: str
    input_bindings: dict[str, object]
    execution_metadata: dict[str, object]
    timeout_seconds: int
    expected_revision_id: str | None
    expected_generation: int | None
    expected_snapshot_fingerprint: str | None
    callbacks: WorkflowRuntimeAsyncRunCallbacks = field(repr=False)
    cancel_event: Event = field(default_factory=Event, repr=False)
    completion_event: Event = field(default_factory=Event, repr=False)
    dispatched_event: Event = field(default_factory=Event, repr=False)
    thread: Thread | None = field(default=None, repr=False)


class WorkflowRuntimeWorkerManager(ExecutionGroups):
    """管理 workflow runtime 的单实例 worker 进程。"""

    def __init__(
        self,
        *,
        settings: BackendServiceSettings,
        session_factory: SessionFactory,
        dataset_storage: LocalDatasetStorage,
        local_buffer_broker_event_channel_provider: Callable[
            [], LocalBufferBrokerEventChannel | None
        ]
        | None = None,
        cleanup_client_provider: Callable[[], LocalBufferBrokerClient | None] | None = None,
        published_inference_gateway: PublishedInferenceGateway | None = None,
    ) -> None:
        """初始化 workflow runtime worker 管理器。

        参数：
        - settings：backend-service 当前使用的统一配置。
        - session_factory：数据库会话工厂；用于后台 heartbeat 状态回写。
        - dataset_storage：本地文件存储；用于后台事件写入。
        - local_buffer_broker_event_channel_provider：启动 worker 子进程时读取 broker 事件通道的函数。
        - cleanup_client_provider：为父进程创建独占响应路由的本地 Broker 清理客户端。
        - published_inference_gateway：父进程持有的已发布推理 gateway。
        """

        self.settings = resolve_backend_service_settings(settings)
        from backend.service.settings import startup_parallelism_limit
        self._spawn_limit = startup_parallelism_limit(self.settings.workflow_runtime.runtime_startup_parallelism)
        self._group_spawn_limit = startup_parallelism_limit(self.settings.workflow_runtime.group_startup_parallelism)
        self._worker_spawn_limit = startup_parallelism_limit(self.settings.workflow_runtime.worker_spawn_parallelism)
        self._spawn_slots = BoundedSemaphore(self._worker_spawn_limit)
        self.session_factory = session_factory
        self.dataset_storage = dataset_storage
        self.service_event_bus = session_factory.service_event_bus
        self.local_buffer_broker_event_channel_provider = (
            local_buffer_broker_event_channel_provider
        )
        self._cleanup_client_provider = cleanup_client_provider
        self.published_inference_gateway = published_inference_gateway
        self._context = managed_spawn_context()
        from ..project_runtime.runtime import ProjectRuntime

        self.project_runtime = ProjectRuntime(self)
        from ..readiness import WorkflowReadiness
        self.readiness = WorkflowReadiness(self)
        self.model_modes = {}
        self.listener_identity = None
        from .state_events import StateEvents
        self.state_events = StateEvents()
        self.graph_runtime = None
        self.graph_invoke = None
        from ..continuations import Continuations
        self.continuations = Continuations(self)
        self._groups: dict[str, RuntimeGroups] = {}
        self._handles: dict[str, _WorkflowRuntimeProcessHandle] = {}
        self._retained_resource_handles: dict[str, _WorkflowRuntimeProcessHandle] = {}
        self._async_runs: dict[str, _WorkflowRuntimeAsyncRunHandle] = {}
        self._execution_tokens: dict[str, WorkflowRuntimeExecutionToken] = {}
        self._execution_token_ids_by_runtime: dict[str, set[str]] = {}
        self._lock = Lock()
        self._stopping = Event()
        self._manager_lifecycle_lock = Lock()
        self._stop_pending = False
        self._monitor_stop_event = Event()
        self._monitor_wake_event = Event()
        self._recovery_scan_requested = Event()
        self._monitor_thread: Thread | None = None
        self._recovery_threads: dict[str | tuple[str, str], Thread] = {}
        self._recovery_failures: dict[str, int] = {}
        self._recovery_next_attempt_at: dict[str, float] = {}
        # 调用者持有锁的强引用；没有使用者后自动释放历史 Runtime 的锁，且不跨 ID 碰撞。
        self._runtime_lifecycle_locks: WeakValueDictionary[str, RLock] = WeakValueDictionary()
        self._runtime_lifecycle_registry_lock = Lock()
        self._cleanup_client_lock = Lock()
        # 同时仅有一次 Run 清理借用常驻通道，其他调用可立即取得独立直达路由。
        self._owner_cleanup_lock = Lock()
        self._cleanup_local_buffer_client: LocalBufferBrokerClient | None = None
        # 运行实例后台恢复或状态事件落库后的局部状态刷新回调，由应用装配层注入。
        self.on_runtime_status_changed: Callable[[str], None] | None = None

    def _notify_runtime_status_changed(self, workflow_runtime_id: str) -> None:
        """通知状态监控器局部刷新指定运行实例；异常不中断后台恢复线程。"""
        callback = self.on_runtime_status_changed
        if callback is None:
            return
        try:
            callback(workflow_runtime_id)
        except Exception:  # noqa: BLE001 - 状态刷新异常不得破坏后台恢复与监督主路径
            LOGGER.exception(
                "运行实例 %s 状态变更后触发局部刷新失败",
                workflow_runtime_id,
            )

    def get_preview_channel(
        self, workflow_runtime_id: str, *, revision_id: str, generation: int,
        worker_instance_id: str,
    ) -> RuntimePreviewChannel:
        """只返回匹配实际 worker 身份的显示通道，不触发任何生命周期操作。"""
        with self._lock:
            groups = self._groups.get(workflow_runtime_id)
            if groups:
                handle = next((h for h in groups.members.values() if h.worker_instance_id == worker_instance_id), None)
            else:
                handle = self._handles.get(workflow_runtime_id)
            if (
                handle is None or handle.preview_channel is None or (groups and groups.closing)
                or handle.workflow_runtime_revision_id != revision_id
                or handle.runtime_generation != generation
                or handle.worker_instance_id != worker_instance_id
                or handle.cleanup_completed or handle.expected_shutdown
            ):
                raise ResourceConflictError("Runtime 已停止或版本身份已变化")
            return handle.preview_channel

    def start(self, *, priority_ids=(), progress=None) -> None:
        """启动管理器本身。

        启动返回前先恢复持久化为 desired=running 的 Runtime，确保随后启动的
        TriggerSource 不会在 worker 尚未就绪时接收首批外部请求。
        """

        if not self._manager_lifecycle_lock.acquire(blocking=False):
            raise InvalidRequestError("Workflow manager 启停尚未完成，禁止重复启动")
        try:
            with self._lock:
                if self._stop_pending:
                    raise InvalidRequestError("Workflow manager 停止尚未确认，禁止恢复")
                if self._monitor_thread is not None and self._monitor_thread.is_alive():
                    return
                self._stopping.clear()
            try:
                from ..runtime.shutdown_recovery import reconcile_stops

                reconcile_stops(self)
                if progress is None:
                    self._recover_desired_runtimes_before_monitor()
                else:
                    self._recover_desired_runtimes_before_monitor(priority_ids=priority_ids, progress=progress)
                with self._lock:
                    if self._stopping.is_set():
                        raise OperationCancelledError("Workflow manager 启动期间收到停止请求")
                    if progress is not None and progress.stopping.is_set():
                        # 热重载期间首轮恢复会跳过剩余实例。不能再让监控线程补启动它们。
                        self._stopping.set()
                        self._stop_pending = True
                        return
                    self._monitor_stop_event.clear()
                    self._monitor_wake_event.clear()
                    thread = Thread(
                        target=self._run_monitor_loop,
                        name="workflow-runtime-worker-monitor",
                        daemon=True,
                    )
                    thread.start()
                    self._monitor_thread = thread
            except BaseException:
                with self._lock:
                    self._stop_pending = True
                    self._stopping.set()
                raise
        finally:
            self._manager_lifecycle_lock.release()

    def _recover_desired_runtimes_before_monitor(self, *, priority_ids=(), progress=None) -> None:
        """按配置并行度完成一次有界启动恢复，并等待每个恢复任务结束。"""

        targets = self._load_recoverable_desired_runtimes()
        if progress is not None:
            progress.workflow_total = len(targets)
        pending = iter(item for item in targets if progress is None or item.workflow_runtime_id in priority_ids)
        deferred = [item for item in targets if progress is not None and item.workflow_runtime_id not in priority_ids]
        max_parallel = self._spawn_limit
        completed: SimpleQueue[str] = SimpleQueue()
        running: dict[str, Thread] = {}

        def recover(target: WorkflowAppRuntime) -> None:
            """一个 Runtime 恢复结束后释放并发配额。"""

            try:
                self._recover_desired_runtime(target)
            finally:
                completed.put(target.workflow_runtime_id)

        def start_next() -> None:
            """按待恢复顺序填补空位，略过已可用的 Runtime。"""

            for workflow_app_runtime in pending:
                if self._stopping.is_set() or (progress is not None and progress.stopping.is_set()):
                    break
                runtime_id = workflow_app_runtime.workflow_runtime_id
                if self.is_runtime_available(runtime_id):
                    if progress is not None:
                        progress.workflow_recovered(runtime_id)
                    continue
                recovery_thread = Thread(
                    target=recover,
                    args=(workflow_app_runtime,),
                    name=f"workflow-runtime-startup-recovery-{runtime_id}",
                    daemon=True,
                )
                with self._lock:
                    self._recovery_threads[runtime_id] = recovery_thread
                recovery_thread.start()
                running[runtime_id] = recovery_thread
                break

        def start_group() -> None:
            """每批结束时已回收全部线程，等待开放期间不持有运行锁。"""
            for _ in range(max_parallel):
                start_next()
            while running:
                runtime_id = completed.get()
                running.pop(runtime_id).join()
                if progress is not None:
                    progress.workflow_recovered(runtime_id)
                start_next()

        try:
            start_group()
            if deferred:
                while not progress.admitted.wait(0.1):
                    if self._stopping.is_set() or progress.stopping.is_set() or progress.failed:
                        return
                pending = iter(deferred)
                start_group()
        finally:
            for recovery_thread in running.values():
                recovery_thread.join()

    def stop(self, *, graceful_only: bool = False) -> None:
        """停止全部 runtime worker；恢复排空时禁止取消工作或强杀。"""

        with self._lock:
            self._stop_pending = True
            self._stopping.set()
        self._monitor_stop_event.set()
        self._monitor_wake_event.set()
        # 先封闭准入，使仍在首轮恢复的 start 能退出；不等待不确定的启动无限结束。
        if not self._manager_lifecycle_lock.acquire(timeout=1.0):
            raise OperationTimeoutError("Workflow manager 启停仍在执行，保留依赖与恢复栅栏")
        try:
            self._finish_stop(graceful_only=graceful_only)
            with self._lock:
                self._stop_pending = False
        finally:
            self._manager_lifecycle_lock.release()

    def _finish_stop(self, *, graceful_only: bool) -> None:
        """确认所有线程、回调和进程组退出后，才释放 cleanup 通道。"""
        with self._lock:
            async_handles = tuple(self._async_runs.values())
        if not graceful_only:
            for async_handle in async_handles:
                async_handle.cancel_event.set()
        monitor_thread = self._monitor_thread
        if monitor_thread is not None:
            if monitor_thread is current_thread():
                raise OperationTimeoutError("Workflow monitor 不能确认自身退出")
            monitor_thread.join(timeout=1.0)
            if monitor_thread.is_alive():
                raise OperationTimeoutError("Workflow monitor 尚未退出，保留依赖")
            self._monitor_thread = None
        with self._lock:
            recovery_threads = tuple(self._recovery_threads.values())
        for recovery_thread in recovery_threads:
            if recovery_thread is current_thread():
                raise OperationTimeoutError("Workflow recovery 不能确认自身退出")
            recovery_thread.join(timeout=1.0)
            if recovery_thread.is_alive():
                raise OperationTimeoutError("Workflow recovery 尚未退出，保留依赖")
        # 启动失败的 recovery 可能登记待清理 handle；必须在线程退出后重新枚举。
        with self._lock:
            runtime_ids = (*self._handles, *getattr(self, "_groups", {}))
        for async_handle in async_handles:
            if graceful_only:
                if not async_handle.completion_event.wait(timeout=30):
                    raise OperationTimeoutError("Workflow 异步工作尚未排空，拒绝自动恢复")
        first_error = None
        for workflow_runtime_id in runtime_ids:
            try:
                if graceful_only:
                    with self._resolve_runtime_lifecycle_lock(workflow_runtime_id):
                        self._stop_runtime(workflow_runtime_id, graceful_only=True)
                else:
                    self.stop_runtime(workflow_runtime_id)
            except ServiceError as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error
        for async_handle in async_handles:
            if not async_handle.completion_event.wait(timeout=1.0):
                raise OperationTimeoutError("Workflow 异步完成回调尚未退出，保留依赖")
        self._close_cleanup_local_buffer_client()

    def is_runtime_available(self, workflow_runtime_id: str) -> bool:
        """判断一个 runtime 当前是否仍有活动 worker 进程。

        参数：
        - workflow_runtime_id：目标 WorkflowAppRuntime id。

        返回：
        - bool：存在活动 worker 进程时返回 True。
        """

        with self._lock:
            groups = getattr(self, "_groups", {}).get(workflow_runtime_id)
            if groups:
                return not groups.closing
            handle = self._handles.get(workflow_runtime_id)
        return handle is not None and handle.process.is_alive()

    def start_runtime(
        self,
        workflow_app_runtime: WorkflowAppRuntime,
        *,
        workflow_runtime_revision_id: str | None = None,
        runtime_generation: int | None = None,
        expected_snapshot_fingerprint: str | None = None,
    ) -> WorkflowRuntimeWorkerState:
        """拉起一个 runtime 对应的单实例 worker 进程。"""

        with self._resolve_runtime_lifecycle_lock(
            workflow_app_runtime.workflow_runtime_id
        ):
            return self._start_runtime(
                workflow_app_runtime,
                workflow_runtime_revision_id=workflow_runtime_revision_id,
                runtime_generation=runtime_generation,
                expected_snapshot_fingerprint=expected_snapshot_fingerprint,
            )

    def _start_runtime(
        self,
        workflow_app_runtime: WorkflowAppRuntime,
        *,
        workflow_runtime_revision_id: str | None = None,
        runtime_generation: int | None = None,
        expected_snapshot_fingerprint: str | None = None,
    ) -> WorkflowRuntimeWorkerState:
        """在当前 runtime 生命周期锁内拉起 worker 进程。"""

        resolved_revision_id = (
            workflow_runtime_revision_id
            or workflow_app_runtime.desired_revision_id
            or workflow_app_runtime.active_revision_id
        )
        if resolved_revision_id is None:
            raise ServiceConfigurationError(
                "workflow runtime worker 启动时缺少 revision id"
            )
        resolved_generation = (
            workflow_app_runtime.revision_generation
            if runtime_generation is None
            else runtime_generation
        )
        resolved_fingerprint = (
            expected_snapshot_fingerprint
            or workflow_app_runtime.loaded_snapshot_fingerprint
        )
        runtime_id = workflow_app_runtime.workflow_runtime_id

        with self._lock:
            if self._stopping.is_set():
                raise InvalidRequestError("Workflow manager 已停止接入，禁止启动 worker")
            existing = self._groups.get(runtime_id)
            if existing:
                if (existing.revision_id != resolved_revision_id or existing.generation != resolved_generation
                        or existing.fingerprint != resolved_fingerprint or existing.closing):
                    raise ResourceConflictError("请先完成原执行组的停止和资源回收")
                return existing.state(self.project_runtime)
            existing_handle = self._handles.get(
                workflow_app_runtime.workflow_runtime_id
            )
        # 旧句柄的收尾可能再次获取全局锁，或等待另一个 Run 归还资源。
        # 当前持有单实例生命周期锁，禁止在全局锁内等待请求或关闭进程。
        if existing_handle is not None:
            if existing_handle.process.is_alive():
                if existing_handle.expected_shutdown:
                    raise ServiceConfigurationError("旧 Workflow Worker 尚未完成回收")
                existing_state = self._read_cached_runtime_state(
                    existing_handle
                ) or self._request_runtime_state(existing_handle)
                if existing_state.observed_state == "running":
                    if (
                        existing_handle.workflow_runtime_revision_id
                        != resolved_revision_id
                        or existing_handle.runtime_generation != resolved_generation
                        or (
                            resolved_fingerprint is not None
                            and existing_handle.expected_snapshot_fingerprint
                            != resolved_fingerprint
                        )
                    ):
                        raise ResourceConflictError(
                            "WorkflowAppRuntime 已由另一版本的 worker 占用"
                        )
                    return existing_state
            self._cleanup_handle(existing_handle)
            self._remove_handle_if_current(
                workflow_app_runtime.workflow_runtime_id, existing_handle
            )

        from ..entry_contracts import published_routes

        key = workflow_app_runtime.metadata.get("contract_snapshot_object_key")
        routes = published_routes(self.dataset_storage.read_json(key)) if key else None
        active = {row["group_id"] for row in (routes or {}).values()}
        if len(active) > 1:
            groups = RuntimeGroups(runtime_id, resolved_revision_id, resolved_generation, resolved_fingerprint, routes)
            return self._start_groups(workflow_app_runtime, groups)
        handle, state = self._spawn_group(workflow_app_runtime, resolved_revision_id, resolved_generation,
                                          resolved_fingerprint, next(iter(active), "default"), routes=routes)
        try:
            with self._lock:
                if self._stopping.is_set() or runtime_id in self._handles:
                    raise ResourceConflictError("Worker 启动期间实例已停止或被接管")
                self._handles[runtime_id] = handle
            self._start_dispatch(handle)
            return state
        except Exception:
            self._cleanup_handle(handle)
            self._remove_handle_if_current(runtime_id, handle)
            raise

    def _spawn_group(self, *args, **kwargs):
        """各应用及组共享原启动并发预算，不能按应用数乘以组数放大。"""
        slot_wait_started = perf_counter()
        with self._spawn_slots:
            slot_wait_ms = round((perf_counter() - slot_wait_started) * 1000.0, 3)
            if self._stopping.is_set():
                raise ServiceConfigurationError("工作流管理器已停止")
            return self._spawn_worker(*args, _slot_wait_ms=slot_wait_ms, **kwargs)

    def _spawn_worker(self, workflow_app_runtime, resolved_revision_id, resolved_generation,
                     resolved_fingerprint, group_id, *, routes=None, groups=None, recovering=False,
                     _slot_wait_ms: float = 0.0):
        """独立核对每个进程的完整快照和身份。只初始化当前执行组使用的资源。"""
        prepare_started = perf_counter()
        worker_instance_id = f"{workflow_app_runtime.workflow_runtime_id}-{uuid4().hex}"

        from backend.service.application.workflows.node_pack_execution import (
            hold_runtime_packages,
        )

        with ExitStack() as setup:
            package_scope = setup.enter_context(ExitStack())
            hold_runtime_packages(self.settings, self.dataset_storage, workflow_app_runtime, package_scope)
            request_queue = self._context.Queue()
            setup.callback(request_queue.close)
            response_queue = self._context.Queue()
            setup.callback(response_queue.close)
            run_cancellation_event = self._context.Event()
            preview_observed = self._context.Event()
            preview_parent_socket, preview_child_socket = socket.socketpair()
            setup.callback(preview_parent_socket.close)
            setup.callback(preview_child_socket.close)
            local_buffer_broker_event_channel = (
                self._resolve_local_buffer_broker_event_channel()
            )
            setup.callback(
                worker_process.close_local_buffer_broker_channel,
                local_buffer_broker_event_channel,
            )
            gateway_channel = self._build_published_inference_gateway_channel()
            setup.callback(worker_process.close_published_inference_gateway_channel, gateway_channel)
            gateway_dispatcher = self._build_published_inference_gateway_dispatcher(
                gateway_channel, project_id=workflow_app_runtime.project_id
            )
            startup_template = self.dataset_storage.read_json(workflow_app_runtime.template_snapshot_object_key)
            from ..startup_dependencies import entry_dependencies
            from ..continuations import task_routes
            from .state_events import subscriptions
            handle = _WorkflowRuntimeProcessHandle(
                workflow_runtime_id=workflow_app_runtime.workflow_runtime_id,
                dependencies=entry_dependencies(startup_template, self.model_modes),
                project_bindings=project_bindings(startup_template), project_id=workflow_app_runtime.project_id,
                state_routes=subscriptions(startup_template, group_id),
                task_submitters=frozenset(n["node_id"] for n in startup_template["nodes"]
                                          if n["node_type_id"].endswith(".submit")),
                task_routes=task_routes(startup_template),
                runtime_owner=workflow_app_runtime.created_by,
                process=None, request_queue=request_queue, response_queue=response_queue,
                group_id=group_id, routes=groups.routes if groups else routes,
                logical_instance_id=groups.instance_id if groups else worker_instance_id,
                variables=groups.variables if groups else InstanceVariables(),
                run_cancellation_event=run_cancellation_event,
                workflow_runtime_revision_id=resolved_revision_id,
                runtime_generation=resolved_generation,
                expected_snapshot_fingerprint=resolved_fingerprint,
                worker_instance_id=worker_instance_id,
                local_buffer_broker_event_channel=local_buffer_broker_event_channel,
                published_inference_gateway_channel=gateway_channel,
                published_inference_gateway_dispatcher=gateway_dispatcher,
                heartbeat_interval_seconds=workflow_app_runtime.heartbeat_interval_seconds,
                heartbeat_timeout_seconds=workflow_app_runtime.heartbeat_timeout_seconds,
                preview_channel=RuntimePreviewChannel(preview_parent_socket, preview_observed),
                package_scope=package_scope,
            )
            project_pipe = self.project_runtime.open(workflow_app_runtime, handle, startup_template)
            if project_pipe is not None:
                setup.callback(project_pipe.close)
            runtime_payload: dict[str, object] = {
                "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                "application_id": workflow_app_runtime.application_id,
                "runtime_owner": workflow_app_runtime.created_by,
                "application_snapshot_object_key": workflow_app_runtime.application_snapshot_object_key,
                "template_snapshot_object_key": workflow_app_runtime.template_snapshot_object_key,
                "contract_snapshot_object_key": workflow_app_runtime.metadata.get(
                    "contract_snapshot_object_key"
                ),
                "dependency_manifest_object_key": workflow_app_runtime.metadata.get(
                    "dependency_manifest_object_key"
                ),
                "workflow_app_version_id": workflow_app_runtime.metadata.get(
                    "workflow_app_version_id"
                ),
                "heartbeat_interval_seconds": workflow_app_runtime.heartbeat_interval_seconds,
                "workflow_runtime_revision_id": resolved_revision_id,
                "runtime_generation": resolved_generation,
                "expected_snapshot_fingerprint": resolved_fingerprint,
                "worker_instance_id": worker_instance_id,
                "instance_snapshot": handle.variables.snapshot(),
                "group_id": group_id,
                "recovering_group": recovering,
            }
            process = self._context.Process(
                target=worker_process.run_workflow_runtime_worker_process,
                kwargs={
                    **({"project_pipe": project_pipe} if project_pipe is not None else {}),
                    "settings_payload": self.settings.model_dump(mode="python"),
                    "runtime_payload": runtime_payload,
                    "local_buffer_broker_event_channel": local_buffer_broker_event_channel,
                    "published_inference_gateway_event_channel": gateway_channel,
                    "request_queue": request_queue,
                    "response_queue": response_queue,
                    "run_cancellation_event": run_cancellation_event,
                    "preview_socket": preview_child_socket,
                    "preview_observed": preview_observed,
                },
                name=f"workflow-runtime-{workflow_app_runtime.workflow_runtime_id}",
                daemon=False,
            )
            handle.process = process
            setup.pop_all()

        try:
            try:
                if gateway_dispatcher is not None:
                    gateway_dispatcher.start()
                spawn_started = perf_counter()
                runtime_payload["parent_spawn_started_perf"] = spawn_started
                runtime_payload["parent_slot_wait_ms"] = _slot_wait_ms
                runtime_payload["parent_prepare_ms"] = round(
                    (spawn_started - prepare_started) * 1000.0, 3
                )
                process.start()
            finally:
                preview_child_socket.close()
                if project_pipe is not None:
                    project_pipe.close()
            handle.response_thread = Thread(
                target=self._run_response_loop,
                args=(handle,),
                name=f"workflow-runtime-response-{workflow_app_runtime.workflow_runtime_id}",
                daemon=True,
            )
            handle.response_thread.start()
            runtime_state = self._wait_for_startup_state(
                handle,
                timeout_seconds=self._resolve_runtime_start_timeout_seconds(
                    has_model_loaders=self._template_has_model_loaders(startup_template)
                ),
            )
            ready_at = perf_counter()
            raw_timings = (
                runtime_state.health_summary.get("startup_timings_ms")
                if isinstance(runtime_state.health_summary, dict)
                else None
            )
            if isinstance(raw_timings, dict):
                enriched = dict(raw_timings)
                state_sent_perf = enriched.pop("_state_sent_perf", None)
                if isinstance(state_sent_perf, (int, float)):
                    enriched["first_heartbeat_ipc_ms"] = round(
                        max(0.0, (ready_at - float(state_sent_perf)) * 1000.0), 3
                    )
                else:
                    child_total = enriched.get("child_total_ms")
                    spawn_import = enriched.get("spawn_and_import_ms")
                    if isinstance(child_total, (int, float)) and isinstance(spawn_import, (int, float)):
                        enriched["first_heartbeat_ipc_ms"] = round(
                            max(0.0, (ready_at - spawn_started) * 1000.0 - float(spawn_import) - float(child_total)),
                            3,
                        )
                enriched["parent_total_group_spawn_ms"] = round(
                    (ready_at - prepare_started) * 1000.0 + _slot_wait_ms, 3
                )
                handle.startup_timings_ms = enriched
                updated_summary = dict(runtime_state.health_summary)
                updated_summary["startup_timings_ms"] = enriched
                runtime_state = replace(runtime_state, health_summary=updated_summary)
                with handle.state_lock:
                    if handle.latest_runtime_state is not None:
                        latest_summary = dict(handle.latest_runtime_state.health_summary)
                        latest_summary["startup_timings_ms"] = enriched
                        handle.latest_runtime_state = replace(
                            handle.latest_runtime_state, health_summary=latest_summary
                        )
            if runtime_state.instance_id != worker_instance_id:
                raise ServiceConfigurationError(
                    "workflow runtime worker instance id 不匹配"
                )
            if (
                resolved_fingerprint is not None
                and runtime_state.loaded_snapshot_fingerprint != resolved_fingerprint
            ):
                raise ServiceConfigurationError(
                    "workflow runtime worker snapshot 指纹不匹配",
                    details={
                        "expected": resolved_fingerprint,
                        "actual": runtime_state.loaded_snapshot_fingerprint,
                    },
                )
            if handle.expected_snapshot_fingerprint is None:
                handle.expected_snapshot_fingerprint = (
                    runtime_state.loaded_snapshot_fingerprint
                )
            handle.variables.merge(handle.startup_changes)
            handle.startup_changes = {}
            return handle, runtime_state
        except Exception:
            try:
                self._cleanup_handle(handle)
            except Exception:
                # 未确认退出时继续登记原句柄，禁止重复获取资源。
                with self._lock:
                    if groups:
                        groups.members[group_id] = handle
                        self._groups.setdefault(groups.runtime_id, groups)
                    else:
                        self._handles.setdefault(workflow_app_runtime.workflow_runtime_id, handle)
                raise
            raise

    def stop_runtime(self, workflow_runtime_id: str) -> WorkflowRuntimeWorkerState:
        """停止一个 runtime 对应的 worker 进程。"""

        with self._resolve_runtime_lifecycle_lock(workflow_runtime_id):
            return self._stop_runtime(workflow_runtime_id)

    def _stop_runtime(self, workflow_runtime_id: str, *, graceful_only: bool = False) -> WorkflowRuntimeWorkerState:
        """在当前 runtime 生命周期锁内停止 worker 进程。"""

        with self._lock:
            groups = getattr(self, "_groups", {}).get(workflow_runtime_id)
            handle = self._handles.get(workflow_runtime_id)
        if groups:
            return self._stop_groups(groups, graceful_only)
        if handle is None:
            return WorkflowRuntimeWorkerState(observed_state="stopped")
        return self._stop_handle(workflow_runtime_id, handle, graceful_only)

    def _stop_handle(self, workflow_runtime_id, handle, graceful_only):
        """先排空并取得本组的完整停止证明，再回收组内资源。"""
        if not handle.process.is_alive():
            # 已退出无法补发正式的关闭证明，自动排空不能借重试绕过确认。
            if graceful_only:
                raise ServiceConfigurationError("Workflow Worker 已退出，无法确认资源释放")
            pid = handle.process.pid
            self._cleanup_handle(handle)
            self._remove_handle_if_current(workflow_runtime_id, handle)
            return WorkflowRuntimeWorkerState(
                observed_state="stopped",
                health_summary={"shutdown": {
                    "confirmed": False, "reason": "already_exited",
                    "group_reaped": handle.cleanup_completed, "worker_pid": pid,
                    "revision_id": handle.workflow_runtime_revision_id,
                    "generation": handle.runtime_generation,
                }},
            )

        if not handle.request_lock.acquire(timeout=10.0):
            raise OperationTimeoutError("Workflow Worker 仍在执行，尚未取得停止权")
        try:
            with handle.state_lock:
                handle.expected_shutdown = True
            message_id = uuid4().hex
            try:
                runtime_state = self._wait_for_runtime_state(
                    handle,
                    message_id=message_id,
                    timeout_seconds=10.0,
                    payload={
                        "message_type": "stop-runtime",
                        "instance_snapshot": handle.variables.snapshot(),
                        "message_id": message_id,
                        "workflow_runtime_id": workflow_runtime_id,
                    },
                )
                # 回执只证明退出动作已完成，还要核对进程确实正常退出。
                handle.process.join(timeout=10)
                if handle.process.is_alive():
                    raise OperationTimeoutError("Workflow Worker 未在停止期限内退出")
                shutdown = runtime_state.health_summary.get("shutdown")
                if (
                    handle.process.exitcode != 0
                    or runtime_state.observed_state != "stopped"
                    or runtime_state.instance_id != handle.worker_instance_id
                    or not isinstance(shutdown, dict)
                    or shutdown.get("confirmed") is not True
                ):
                    raise ServiceConfigurationError(
                        "Workflow Worker 未确认资源完整释放",
                        details={
                            "workflow_runtime_id": workflow_runtime_id,
                            "process_exit_code": handle.process.exitcode,
                            "shutdown": shutdown,
                        },
                    )
            except BaseException:
                # 优雅排空不允许强杀。普通停止即使超时也要收回整个进程组，
                # 回收出错时保留 handle，禁止新实例提前接管。
                if not graceful_only:
                    self._cleanup_handle(handle)
                    self._remove_handle_if_current(workflow_runtime_id, handle)
                raise
            self._cleanup_handle(handle, graceful_only=graceful_only)
            self._remove_handle_if_current(workflow_runtime_id, handle)
            return runtime_state
        finally:
            handle.request_lock.release()

    def restart_runtime(
        self,
        workflow_app_runtime: WorkflowAppRuntime,
        *,
        workflow_runtime_revision_id: str | None = None,
        runtime_generation: int | None = None,
        expected_snapshot_fingerprint: str | None = None,
    ) -> WorkflowRuntimeWorkerState:
        """在同一生命周期临界区内停止并重新拉起 runtime worker。"""

        workflow_runtime_id = workflow_app_runtime.workflow_runtime_id
        with self._resolve_runtime_lifecycle_lock(workflow_runtime_id):
            self._stop_runtime(workflow_runtime_id)
            return self._start_runtime(
                workflow_app_runtime,
                workflow_runtime_revision_id=workflow_runtime_revision_id,
                runtime_generation=runtime_generation,
                expected_snapshot_fingerprint=expected_snapshot_fingerprint,
            )

    def service_status_snapshot(self) -> dict[str, dict[str, object]]:
        """读取已验证的 worker 心跳；不等待执行锁，也不发送 health-check。"""
        with self._lock:
            handles = tuple(self._handles.items())
            result = {key: self._group_status(item) for key, item in getattr(self, "_groups", {}).items()}
        now = monotonic()
        for runtime_id, handle in handles:
            with handle.state_lock:
                state = handle.latest_runtime_state
                timestamp = handle.latest_runtime_state_monotonic
                ready = (
                    not self._stopping.is_set()
                    and not handle.expected_shutdown
                    and handle.process.is_alive()
                    and state is not None
                    and state.observed_state == "running"
                    and timestamp is not None
                    and now - timestamp <= handle.heartbeat_timeout_seconds
                    and handle.response_thread is not None
                    and handle.response_thread.is_alive()
                )
                result[runtime_id] = {
                    "ready": ready,
                    "revision_id": handle.workflow_runtime_revision_id,
                    "generation": handle.runtime_generation,
                    "fingerprint": state.loaded_snapshot_fingerprint if state else None,
                    "worker_instance_id": getattr(handle, "worker_instance_id", None),
                    "busy": bool(getattr(handle, "active_execution_token_id", None) or getattr(handle, "device_action_active", False)),
                    "devices": {k: v["available"] for k, v in self._device_availability(handle).items()},
                }
        return result

    def get_runtime_health(
        self, workflow_runtime_id: str
    ) -> WorkflowRuntimeWorkerState:
        """查询一个 runtime 对应 worker 的健康状态。"""

        # start/restart/recovery 会在同一 lifecycle 锁内等待 worker startup-ready。
        # health 也经过该栅栏，既不会把尚未发布的新 worker 当成 stopped，也不会
        # 对初始化中的进程发 health-check；正常运行时这里只是一次无竞争 RLock。
        with self._resolve_runtime_lifecycle_lock(workflow_runtime_id):
            while True:
                with self._lock:
                    groups = getattr(self, "_groups", {}).get(workflow_runtime_id)
                    if groups:
                        return groups.state(self.project_runtime)
                    handle = self._handles.get(workflow_runtime_id)
                if handle is None:
                    return WorkflowRuntimeWorkerState(observed_state="stopped")
                if not handle.process.is_alive():
                    self._cleanup_handle(handle)
                    removed = self._remove_handle_if_current(
                        workflow_runtime_id,
                        handle,
                    )
                    if not removed:
                        # 旧 handle 检查期间已有新 worker 接管稳定 runtime id；
                        # 重新读取新句柄，不能把旧进程失败返回成当前健康状态。
                        continue
                    return WorkflowRuntimeWorkerState(
                        observed_state="failed",
                        last_error="workflow runtime worker 进程已退出",
                    )
                cached_state = self._read_cached_runtime_state(handle)
                with self._lock:
                    if self._handles.get(workflow_runtime_id) is not handle:
                        continue
                if cached_state is not None:
                    if "project_devices" in cached_state.health_summary or handle.interval_stats:
                        return self._attach_parent_health_summary(handle, cached_state)
                    return cached_state
                return self._request_runtime_state(handle)

    def list_runtime_instances(
        self, workflow_runtime_id: str
    ) -> tuple[WorkflowRuntimeWorkerInstance, ...]:
        """列出一个 runtime 当前可观测的 instance 摘要。

        参数：
        - workflow_runtime_id：目标 WorkflowAppRuntime id。

        返回：
        - tuple[WorkflowRuntimeWorkerInstance, ...]：当前存活 instance 列表；单实例模型下最多返回 1 条。
        """

        runtime_state = self.get_runtime_health(workflow_runtime_id)
        if runtime_state.instance_id is None:
            return ()
        if runtime_state.observed_state == "stopped":
            return ()
        return (
            WorkflowRuntimeWorkerInstance(
                instance_id=runtime_state.instance_id,
                workflow_runtime_id=workflow_runtime_id,
                state=runtime_state.observed_state,
                process_id=runtime_state.process_id,
                current_run_id=runtime_state.current_run_id,
                started_at=runtime_state.started_at,
                heartbeat_at=runtime_state.heartbeat_at,
                loaded_snapshot_fingerprint=runtime_state.loaded_snapshot_fingerprint,
                last_error=runtime_state.last_error,
                health_summary=dict(runtime_state.health_summary),
            ),
        )

    @contextmanager
    def _reserve_device_action(
        self, workflow_runtime_id: str, request: RuntimeDeviceAction
    ) -> Iterator[_WorkflowRuntimeProcessHandle]:
        """在生命周期锁内立即取得空闲槽位，与异步登记和已准入的执行互斥。"""
        with self._lock:
            groups = getattr(self, "_groups", {}).get(workflow_runtime_id)
            handle = (next((h for h in groups.members.values() if h.worker_instance_id == request.worker_instance_id), None)
                      if groups and not groups.closing else self._handles.get(workflow_runtime_id))
            if (
                self._stopping.is_set()
                or handle is None
                or handle.expected_shutdown
                or handle.worker_instance_id != request.worker_instance_id
                or handle.workflow_runtime_revision_id
                != request.workflow_runtime_revision_id
                or handle.runtime_generation != request.runtime_generation
                or not handle.expected_snapshot_fingerprint
            ):
                raise ResourceConflictError("设备所属 Worker 已停止或切换")
            if (
                handle.active_execution_token_id
                or any(
                    run.workflow_app_runtime.workflow_runtime_id == workflow_runtime_id
                    and (not groups or run.execution_metadata.get("workflow_group_id") == handle.group_id)
                    for run in self._async_runs.values()
                )
                or not handle.request_lock.acquire(blocking=False)
            ):
                raise WorkflowRuntimeBusyError()
            handle.device_action_active = True
        try:
            with handle.state_lock:
                state = handle.latest_runtime_state
                last_seen = handle.latest_runtime_state_monotonic
                if (
                    handle.expected_shutdown
                    or not handle.process.is_alive()
                    or state is None
                    or state.observed_state != "running"
                    or state.instance_id != request.worker_instance_id
                    or state.loaded_snapshot_fingerprint
                    != handle.expected_snapshot_fingerprint
                    or last_seen is None
                    or monotonic() - last_seen >= handle.heartbeat_timeout_seconds
                    or handle.heartbeat_timeout_reported
                ):
                    raise ResourceConflictError("Worker 身份或健康状态已过期")
                if handle.active_run_request_ids or state.current_run_id:
                    raise WorkflowRuntimeBusyError()
                resources = state.health_summary.get("worker_resources")
                if not isinstance(resources, dict) or resources.get(
                    "expired_operation"
                ):
                    raise ResourceConflictError("Worker 资源不可用")
                require_advertised_action(resources.get("devices"), request)
            yield handle
        finally:
            with self._lock:
                handle.device_action_active = False
                handle.request_lock.release()

    def apply_device_action(self, workflow_runtime_id: str, *, action: dict) -> dict:
        """向目标实例发送一次有期限的维护命令，只返回该设备的新状态。"""
        request = RuntimeDeviceAction.model_validate(action)
        with (
            self.runtime_lifecycle_guard(
                workflow_runtime_id, acquisition_mode="reject"
            ),
            self._reserve_device_action(workflow_runtime_id, request) as handle,
        ):
            message_id = uuid4().hex
            deadline = monotonic() + DEVICE_ACTION_TIMEOUT_SECONDS
            try:
                reply = self._wait_for_control_response(
                    handle,
                    message_id=message_id,
                    timeout_seconds=DEVICE_ACTION_TIMEOUT_SECONDS,
                    payload={
                        "message_type": "device-action",
                        "message_id": message_id,
                        "workflow_runtime_id": workflow_runtime_id,
                        "expected_snapshot_fingerprint": handle.expected_snapshot_fingerprint,
                        "deadline_monotonic": deadline,
                        "action": request.model_dump(),
                    },
                )
                self._validate_worker_response_identity(reply, handle)
                state = deserialize_runtime_state(reply)
                resources = state.health_summary.get("worker_resources")
                error = reply.get("device_action_error")
                if error == "expired" or monotonic() >= deadline:
                    raise OperationTimeoutError("Worker 设备维护操作超时")
                if (
                    handle.expected_shutdown
                    or reply.get("workflow_runtime_id") != workflow_runtime_id
                    or state.observed_state != "running"
                    or state.instance_id != request.worker_instance_id
                    or state.loaded_snapshot_fingerprint
                    != handle.expected_snapshot_fingerprint
                    or not isinstance(resources, dict)
                    or resources.get("expired_operation")
                ):
                    raise ServiceConfigurationError(
                        "Worker 设备维护回执无效或资源已失效"
                    )
            except (OperationTimeoutError, ServiceConfigurationError):
                # 原生调用可能仍在执行。释放槽位前隔离原进程，禁止后续 Run 复用。
                self._terminate_failed_handle(
                    workflow_runtime_id=workflow_runtime_id, handle=handle
                )
                raise
            if error == "conflict":
                raise ResourceConflictError("设备状态已变化或当前不允许该操作")
            if error:
                raise ServiceConfigurationError("Worker 设备维护操作失败")
            try:
                status = RuntimeDeviceStatus.model_validate(reply.get("device"))
            except ValueError as exc:
                raise ServiceConfigurationError(
                    "Worker 设备操作返回了无效状态"
                ) from exc
            if not status.matches_action_result(request):
                raise ServiceConfigurationError("Worker 设备操作返回了错误设备或过期状态")
            return status.model_dump(mode="json")

    def submit_async_run(
        self,
        *,
        workflow_app_runtime: WorkflowAppRuntime,
        workflow_run_id: str,
        input_bindings: dict[str, object],
        execution_metadata: dict[str, object],
        timeout_seconds: int,
        expected_revision_id: str | None = None,
        expected_generation: int | None = None,
        expected_snapshot_fingerprint: str | None = None,
        callbacks: WorkflowRuntimeAsyncRunCallbacks,
    ) -> None:
        """提交一条异步 WorkflowRun，并在后台线程里串行进入单实例 worker。

        参数：
        - workflow_app_runtime：目标 runtime 的固定快照记录。
        - workflow_run_id：要执行的 WorkflowRun id。
        - input_bindings：本次运行输入。
        - execution_metadata：本次运行元数据。
        - timeout_seconds：本次运行超时秒数。
        - callbacks：后台线程执行过程中的状态回写回调。
        """

        if self._stopping.is_set():
            self.cleanup_parent_local_buffer_leases(execution_metadata)
            raise ServiceConfigurationError(
                "workflow runtime worker manager 当前已停止"
            )
        if not self.is_runtime_available(workflow_app_runtime.workflow_runtime_id):
            self.cleanup_parent_local_buffer_leases(execution_metadata)
            raise ServiceConfigurationError(
                "workflow runtime worker 当前未运行",
                details={
                    "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id
                },
            )

        async_handle = _WorkflowRuntimeAsyncRunHandle(
            workflow_app_runtime=workflow_app_runtime,
            workflow_run_id=workflow_run_id,
            input_bindings=dict(input_bindings),
            execution_metadata=dict(execution_metadata),
            timeout_seconds=timeout_seconds,
            expected_revision_id=expected_revision_id,
            expected_generation=expected_generation,
            expected_snapshot_fingerprint=expected_snapshot_fingerprint,
            callbacks=callbacks,
        )
        async_thread = Thread(
            target=self._run_async_workflow,
            args=(async_handle,),
            name=f"workflow-async-run-{workflow_run_id}",
            daemon=True,
        )
        async_handle.thread = async_thread
        with self._lock:
            runtime_id = workflow_app_runtime.workflow_runtime_id
            handle = self._select_handle(runtime_id, execution_metadata.get(ROUTE_KEY, "invoke"))
            maintaining = handle is not None and (handle.device_action_active or self._async_full(handle))
            rejected = self._stopping.is_set() or handle is None or (
                execution_metadata.get("workflow_worker_id", handle.worker_instance_id) != handle.worker_instance_id
            )
            if not rejected and not maintaining:
                self._async_runs[workflow_run_id] = async_handle
        if rejected or maintaining:
            self.cleanup_parent_local_buffer_leases(execution_metadata)
            if maintaining:
                raise WorkflowRuntimeBusyError("执行组正在维护或异步队列已满")
            raise ServiceConfigurationError("workflow runtime worker manager 正在排空")
        try:
            async_thread.start()
        except Exception as exc:
            with self._lock:
                self._async_runs.pop(workflow_run_id, None)
            self.cleanup_parent_local_buffer_leases(execution_metadata)
            raise ServiceConfigurationError(
                "workflow run 后台线程启动失败",
                details={
                    "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                    "workflow_run_id": workflow_run_id,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc) or type(exc).__name__,
                },
            ) from exc

    def cancel_async_run(
        self, workflow_run_id: str, *, timeout_seconds: float = 10.0
    ) -> bool:
        """取消一条已经提交的异步 WorkflowRun。

        参数：
        - workflow_run_id：目标 WorkflowRun id。
        - timeout_seconds：等待取消完成的最大秒数。

        返回：
        - bool：找到异步句柄并在时限内完成取消时返回 True。
        """

        with self._lock:
            async_handle = self._async_runs.get(workflow_run_id)
        if async_handle is None:
            return False
        async_handle.cancel_event.set()
        return async_handle.completion_event.wait(timeout=max(0.1, timeout_seconds))

    def list_async_run_ids(self, workflow_runtime_id: str) -> tuple[str, ...]:
        """返回已经登记且尚未结束的异步 Run id。"""

        with self._lock:
            return tuple(
                sorted(
                    handle.workflow_run_id
                    for handle in self._async_runs.values()
                    if handle.workflow_app_runtime.workflow_runtime_id
                    == workflow_runtime_id
                )
            )

    def invoke_runtime(
        self,
        *,
        workflow_app_runtime: WorkflowAppRuntime,
        workflow_run_id: str,
        input_bindings: dict[str, object],
        execution_metadata: dict[str, object],
        timeout_seconds: int,
        expected_revision_id: str | None = None,
        expected_generation: int | None = None,
        expected_snapshot_fingerprint: str | None = None,
        cancel_event: Event | None = None,
        cancellation_grace_seconds: float = 0.0,
        on_dispatched: Callable[[], None] | None = None,
        execution_token: WorkflowRuntimeExecutionToken | None = None,
        execution_acquisition_mode: str = "wait",
        public_response_only: bool = False,
    ) -> WorkflowRuntimeWorkerRunResult:
        """通过统一 execution token 向已运行 worker 发起一次调用。"""

        if cancellation_grace_seconds < 0:
            raise ValueError("cancellation_grace_seconds 不能小于 0")
        invoke_started_at = perf_counter()
        deadline = monotonic() + float(timeout_seconds)
        owns_execution_token = execution_token is None
        if execution_token is None:
            execution_token = self.acquire_execution_token(
                workflow_app_runtime=workflow_app_runtime,
                workflow_run_id=workflow_run_id,
                timeout_seconds=timeout_seconds,
                acquisition_mode=execution_acquisition_mode,
                entry_key=execution_metadata.get(ROUTE_KEY, "invoke"),
                target_worker_id=execution_metadata.get("workflow_worker_id"),
                expected_revision_id=expected_revision_id,
                expected_generation=expected_generation,
                expected_snapshot_fingerprint=expected_snapshot_fingerprint,
                cancel_event=cancel_event,
            )
        else:
            self._require_execution_token(
                execution_token,
                workflow_app_runtime=workflow_app_runtime,
                workflow_run_id=workflow_run_id,
            )
        handle = execution_token._handle
        request_lock_wait_ms = execution_token.wait_ms
        worker_process_id = handle.process.pid
        measure_ipc = should_return_workflow_timing_metadata(execution_metadata)
        owner_cleanup_ms = None

        try:
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError(
                    "workflow run 已取消",
                    details={
                        "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                        "workflow_run_id": workflow_run_id,
                    },
                )
            message_id = uuid4().hex
            pending = _WorkflowRuntimePendingResponse()
            process_metadata_source = dict(execution_metadata)
            process_metadata_source[WORKFLOW_EXECUTION_TIMEOUT_SECONDS_KEY] = float(
                timeout_seconds
            )
            process_execution_metadata = build_process_safe_execution_metadata(
                process_metadata_source
            )
            allowed = handle.project_bindings
            if allowed and handle.routes is not None:
                route = handle.routes.get(execution_metadata.get(ROUTE_KEY, "invoke"), {})
                allowed = {key: allowed[key] for key in route.get("node_ids", ()) if key in allowed}
            project_snapshot = self.project_runtime.variables.snapshot(
                workflow_app_runtime.project_id, allowed
            ) if allowed else {}
            # 分发前归属原进程；monitor 可能先于调用线程收到退出/失败消息。
            self._retain_run_resources(handle, workflow_run_id, process_execution_metadata)
            with handle.state_lock:
                if handle.expected_shutdown or not handle.process.is_alive():
                    # 由外层异常处理在释放 state_lock 后统一回收，禁止递归获取同一把锁。
                    raise ServiceConfigurationError(
                        "workflow runtime worker 当前未运行",
                        details={
                            "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id
                        },
                    )
                if handle.run_cancellation_event is not None:
                    handle.run_cancellation_event.clear()
                handle.active_run_request_ids[workflow_run_id] = message_id
                if hasattr(handle, "active_callers"):
                    handle.active_callers[workflow_run_id] = (
                        execution_metadata.get("created_by"), execution_metadata.get("_call_chain", []),
                    )
                handle.pending_responses[message_id] = pending
                queue_put_started_at = perf_counter()
                handle.request_queue.put(
                    {
                        "message_type": "invoke-run",
                        "project_snapshot": project_snapshot,
                        "task_routes": handle.task_routes,
                        "instance_snapshot": handle.variables.snapshot(),
                        "message_id": message_id,
                        "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                        "workflow_run_id": workflow_run_id,
                        "workflow_runtime_revision_id": (
                            expected_revision_id
                            or workflow_app_runtime.active_revision_id
                        ),
                        "runtime_generation": (
                            workflow_app_runtime.revision_generation
                            if expected_generation is None
                            else expected_generation
                        ),
                        "expected_snapshot_fingerprint": (
                            expected_snapshot_fingerprint
                            or workflow_app_runtime.loaded_snapshot_fingerprint
                        ),
                        "worker_instance_id": handle.worker_instance_id,
                        "requested_timeout_seconds": timeout_seconds,
                        "input_bindings": dict(input_bindings),
                        "execution_metadata": process_execution_metadata,
                        "public_response_only": public_response_only,
                        # 内部命令字段，独立于节点可见的 execution_metadata。
                        "_request_put_at": queue_put_started_at if measure_ipc else None,
                    }
                )
                request_queue_put_ms = _elapsed_ms(queue_put_started_at)
            if on_dispatched is not None:
                on_dispatched()

            reply_wait_started_at = perf_counter()
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    worker_response_received = self._cancel_runtime_invocation(
                        workflow_runtime_id=(workflow_app_runtime.workflow_runtime_id),
                        handle=handle,
                        pending=pending,
                        cancellation_grace_seconds=cancellation_grace_seconds,
                        workflow_run_id=workflow_run_id,
                    )
                    raise OperationCancelledError(
                        "workflow run 已取消",
                        details={
                            "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                            "workflow_run_id": workflow_run_id,
                        },
                    )
                remaining_seconds = deadline - monotonic()
                if remaining_seconds <= 0:
                    worker_response_received = self._cancel_runtime_invocation(
                        workflow_runtime_id=(workflow_app_runtime.workflow_runtime_id),
                        handle=handle,
                        pending=pending,
                        cancellation_grace_seconds=cancellation_grace_seconds,
                        workflow_run_id=workflow_run_id,
                    )
                    raise OperationTimeoutError(
                        "等待 workflow runtime worker 同步调用结果超时",
                        details={
                            "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                            "workflow_run_id": workflow_run_id,
                            "worker_process_id": worker_process_id,
                            "worker_instance_id": handle.worker_instance_id,
                            "timeout_seconds": timeout_seconds,
                        },
                    )
                if pending.event.wait(timeout=max(0.1, min(0.2, remaining_seconds))):
                    if pending.error_message is not None:
                        raise ServiceConfigurationError(
                            pending.error_message,
                            details={
                                "workflow_runtime_id": (
                                    workflow_app_runtime.workflow_runtime_id
                                ),
                                "workflow_run_id": workflow_run_id,
                            },
                        )
                    message = pending.response or {}
                    self._validate_worker_response_identity(message, handle)
                    worker_response_received = True
                    if message.get("worker_reusable") is False:
                        # 资源关闭失败的响应不是释放证明，先整组停止再归还输入。
                        resource_cleanup_deferred = True
                        self._terminate_failed_handle(
                            workflow_runtime_id=workflow_app_runtime.workflow_runtime_id, handle=handle,
                        )
                    else:
                        self._acknowledge_run_resources(handle, workflow_run_id)
                    if message.get("state") == "succeeded":
                        if message.get("workflow_run_id") != workflow_run_id or message.get("request_id") != message_id:
                            raise ServiceConfigurationError("Workflow 回执与当前请求不匹配")
                        self._commit_instance_changes(
                            execution_token, message, cancel_event, deadline,
                            project_id=workflow_app_runtime.project_id if allowed else None, allowed=allowed,
                            chain=execution_metadata.get('_state_chain', []) if str(execution_metadata.get(ROUTE_KEY, '')).startswith(('change:', 'timeout:')) else [],
                        )
                        for node, (task_id, attempt) in message.get("task_receipts", {}).items():
                            entry = handle.task_routes[node]
                            self.continuations.register(
                                workflow_app_runtime, workflow_run_id, entry, task_id,
                                submitted=node in handle.task_submitters, observed_attempt=attempt,
                                stopped=handle.expected_shutdown,
                            )
                    elif handle.task_routes:
                        # 明确失败的提交分支不能在重启后自动执行后续业务。
                        self.continuations.recover(workflow_app_runtime, submission=workflow_run_id, review=True)
                    worker_reply_wait_ms = _elapsed_ms(reply_wait_started_at)
                    break
                if not handle.process.is_alive():
                    process_exit_code = handle.process.exitcode
                    self._terminate_failed_handle(
                        workflow_runtime_id=workflow_app_runtime.workflow_runtime_id,
                        handle=handle,
                    )
                    raise ServiceConfigurationError(
                        "workflow runtime worker 进程已退出",
                        details={
                            "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                            "workflow_run_id": workflow_run_id,
                            "process_exit_code": process_exit_code,
                        },
                    )
        except BaseException:
            if getattr(handle, "task_routes", None):
                try:
                    self.continuations.recover(
                        workflow_app_runtime, submission=workflow_run_id,
                        review=True,
                    )
                except Exception:
                    LOGGER.exception("本次续接核对失败，实例重新启动时将再次核对")
            with handle.state_lock:
                pending_cleanup = workflow_run_id in handle.pending_resource_cleanups
                stopping = handle.expected_shutdown
            if pending_cleanup:
                resource_cleanup_deferred = True
                if not stopping:
                    self._terminate_failed_handle(
                        workflow_runtime_id=workflow_app_runtime.workflow_runtime_id, handle=handle,
                    )
            raise
        finally:
            with handle.state_lock:
                handle.pending_responses.pop(
                    message_id if "message_id" in locals() else "", None
                )
                if "message_id" in locals():
                    getattr(handle, "active_callers", {}).pop(workflow_run_id, None)
                    if handle.active_run_request_ids.get(workflow_run_id) == message_id:
                        handle.active_run_request_ids.pop(workflow_run_id, None)
                    handle.node_timeout_states.pop(workflow_run_id, None)
                    handle.active_node_invocations = {
                        invocation_id: invocation
                        for invocation_id, invocation in (
                            handle.active_node_invocations.items()
                        )
                        if invocation.workflow_run_id != workflow_run_id
                    }
            if "message_id" in locals() and not locals().get("resource_cleanup_deferred", False):
                if measure_ipc:
                    cleanup_started_at = perf_counter()
                self.cleanup_workflow_run_local_buffer_owner(workflow_run_id)
                if measure_ipc:
                    owner_cleanup_ms = _elapsed_ms(cleanup_started_at)
            if not locals().get("worker_response_received", False) and not locals().get("resource_cleanup_deferred", False):
                # worker 未返回时无法确认其 finally 是否运行；覆盖入队失败、取消、
                # 超时和进程硬退出，释放 TriggerSource 输入等父进程已知 lease。
                self.cleanup_parent_local_buffer_leases(execution_metadata)
            if owns_execution_token:
                self.release_execution_token(execution_token)

        self._validate_worker_response_identity(message, handle)
        worker_result = deserialize_run_result(message)
        with self._lock:
            groups = getattr(self, "_groups", {}).get(handle.workflow_runtime_id)
            if groups and groups.instance_id == handle.logical_instance_id:
                worker_result = replace(worker_result, worker_state=groups.state(self.project_runtime))
        timings = dict(worker_result.timings)
        if owner_cleanup_ms is not None:
            timings["worker_owner_cleanup_ms"] = owner_cleanup_ms
        timings.update(
            {
                "worker_request_lock_wait_ms": request_lock_wait_ms,
                "worker_request_queue_put_ms": request_queue_put_ms
                if "request_queue_put_ms" in locals()
                else None,
                "worker_reply_wait_ms": worker_reply_wait_ms
                if "worker_reply_wait_ms" in locals()
                else None,
                "worker_manager_invoke_total_ms": _elapsed_ms(invoke_started_at),
                "worker_runtime_mode": "single-instance-sync",
            }
        )
        return replace(worker_result, timings=timings)

    def _commit_instance_changes(
        self, token, message, cancel_event, deadline: float, *, project_id=None, allowed=None, chain=()
    ) -> None:
        """与 token 释放、切版互斥。取消、超时及已失效代次的回执不能写入。"""
        handle = token._handle
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                raise OperationCancelledError("Workflow 调用已取消")
            if monotonic() >= deadline:
                raise OperationTimeoutError("Workflow 调用回执已超时")
            if (not self._current(token.workflow_runtime_id, handle)
                    or handle.expected_shutdown
                    or self._execution_tokens.get(token.token_id) is not token
                    or handle.active_execution_token_id != token.token_id
                    or handle.active_execution_run_id != token.workflow_run_id
                    or message.get("workflow_run_id") != token.workflow_run_id):
                raise ResourceConflictError("Workflow 回执已失效")
            local = message.get("instance_changes") or {}
            previous = handle.variables.snapshot() if local else {}
            public = {}

            def commit_project():
                public.update(self.project_runtime.variables.commit(project_id, allowed, changes))

            changes = message.get("project_changes")
            if changes:
                if not project_id or not allowed:
                    raise ResourceConflictError("该入口未声明项目变量")
                handle.variables.merge(
                    message.get("instance_changes", {}),
                    before_apply=commit_project,
                )
            elif message.get("instance_changes"):
                handle.variables.merge(message["instance_changes"])
            if local or public:
                delta = {k: ({"value": previous[k]} if k in previous else None, {"value": v})
                         for k, v in local.items()}
                self.state_events.notify(handle, delta, public, chain)

    def _cancel_runtime_invocation(
        self,
        *,
        workflow_runtime_id: str,
        handle: _WorkflowRuntimeProcessHandle,
        pending: _WorkflowRuntimePendingResponse,
        cancellation_grace_seconds: float,
        workflow_run_id: str,
    ) -> bool:
        """先协作取消当前 Run，超出 grace 后只隔离当前 Runtime worker。"""

        if handle.run_cancellation_event is not None:
            handle.run_cancellation_event.set()
        grace_deadline = monotonic() + cancellation_grace_seconds
        while handle.process.is_alive():
            remaining_seconds = grace_deadline - monotonic()
            if remaining_seconds <= 0:
                break
            if pending.event.wait(timeout=min(0.05, remaining_seconds)):
                message = pending.response or {}
                self._validate_worker_response_identity(message, handle)
                if message.get("worker_reusable") is not False:
                    self._acknowledge_run_resources(handle, workflow_run_id)
                    return True
                break
        self._terminate_failed_handle(
            workflow_runtime_id=workflow_runtime_id,
            handle=handle,
        )
        return False

    def _retain_run_resources(
        self, handle: _WorkflowRuntimeProcessHandle, run_id: str,
        metadata: dict[str, object],
    ) -> None:
        """失败输入归属旧进程；索引只阻止上层重复清理，不接管真实资源。"""
        with handle.cleanup_lock:
            if handle.cleanup_completed or handle.expected_shutdown:
                raise ServiceConfigurationError("workflow worker 已进入停止，不能交付输入资源")
            with handle.state_lock:
                handle.pending_resource_cleanups[run_id] = metadata
            with self._lock:
                retained = getattr(self, "_retained_resource_handles", None)
                if retained is None:
                    retained = self._retained_resource_handles = {}
                retained[run_id] = handle

    def _acknowledge_run_resources(self, handle: _WorkflowRuntimeProcessHandle, run_id: str) -> None:
        """只接受尚未被 monitor 回收的本次释放证明，禁止交付已撤销输出。"""
        with handle.cleanup_lock:
            with handle.state_lock:
                if run_id not in handle.pending_resource_cleanups:
                    raise ServiceConfigurationError("workflow worker 资源已被回收，迟到响应不可交付")
                handle.pending_resource_cleanups.pop(run_id)
            with self._lock:
                getattr(self, "_retained_resource_handles", {}).pop(run_id, None)

    def _resources_await_process_exit(self, cleanup_items: tuple) -> bool:
        """上层不能绕过仍在执行或等待整组退出的输入所有权。"""
        if not cleanup_items or not getattr(self, "_retained_resource_handles", None):
            return False
        with self._lock:
            retained = getattr(self, "_retained_resource_handles", None)
            if not retained:
                return False
            owners = tuple(retained.items())
        keys = {(item.resource_kind, item.resource_id) for item in cleanup_items}
        for run_id, handle in owners:
            with handle.state_lock:
                metadata = handle.pending_resource_cleanups.get(run_id)
            if metadata is not None and any((item.resource_kind, item.resource_id) in keys
                   for item in list_registered_execution_cleanups(metadata)):
                return True
        return False

    def _run_async_workflow(self, async_handle: _WorkflowRuntimeAsyncRunHandle) -> None:
        """在后台线程里执行一条异步 WorkflowRun。"""

        try:
            worker_result = self.invoke_runtime(
                workflow_app_runtime=async_handle.workflow_app_runtime,
                workflow_run_id=async_handle.workflow_run_id,
                input_bindings=async_handle.input_bindings,
                execution_metadata=async_handle.execution_metadata,
                timeout_seconds=async_handle.timeout_seconds,
                expected_revision_id=async_handle.expected_revision_id,
                expected_generation=async_handle.expected_generation,
                expected_snapshot_fingerprint=(
                    async_handle.expected_snapshot_fingerprint
                ),
                cancel_event=async_handle.cancel_event,
                on_dispatched=lambda: self._mark_async_run_dispatched(async_handle),
            )
            async_handle.callbacks.on_completed(worker_result)
        except OperationCancelledError:
            self.cleanup_parent_local_buffer_leases(async_handle.execution_metadata)
            # 取消状态和 run.cancelled 事件必须先对外可见，不能被后续 worker
            # 恢复启动耗时阻塞。恢复属于 runtime 生命周期，不是本次 run 的完成条件。
            try:
                async_handle.callbacks.on_cancelled(None)
            except Exception:  # noqa: BLE001 - run 状态持久化失败不能阻止 worker 恢复
                LOGGER.exception(
                    "workflow run 取消状态回写失败: workflow_run_id=%s",
                    async_handle.workflow_run_id,
                )
            if async_handle.dispatched_event.is_set() and not self._stopping.is_set():
                self._recover_cancelled_async_runtime(async_handle)
        except OperationTimeoutError as error:
            self.cleanup_parent_local_buffer_leases(async_handle.execution_metadata)
            async_handle.callbacks.on_timed_out(error)
        except ServiceError as error:
            self.cleanup_parent_local_buffer_leases(async_handle.execution_metadata)
            async_handle.callbacks.on_failed(error)
        except Exception as exc:
            self.cleanup_parent_local_buffer_leases(async_handle.execution_metadata)
            async_handle.callbacks.on_failed(
                ServiceConfigurationError(
                    "workflow runtime worker 调用异常退出",
                    details={
                        "workflow_runtime_id": async_handle.workflow_app_runtime.workflow_runtime_id,
                        "workflow_run_id": async_handle.workflow_run_id,
                        "error_type": type(exc).__name__,
                        "error_message": str(exc) or type(exc).__name__,
                    },
                )
            )
        finally:
            async_handle.completion_event.set()
            with self._lock:
                self._async_runs.pop(async_handle.workflow_run_id, None)

    def _recover_cancelled_async_runtime(
        self,
        async_handle: _WorkflowRuntimeAsyncRunHandle,
    ) -> None:
        """仅在 Runtime 仍固定到本次异步请求版本时恢复被取消的 worker。"""

        workflow_runtime_id = async_handle.workflow_app_runtime.workflow_runtime_id
        expected_revision_id = (
            async_handle.expected_revision_id
            or async_handle.workflow_app_runtime.active_revision_id
        )
        expected_generation = (
            async_handle.workflow_app_runtime.revision_generation
            if async_handle.expected_generation is None
            else async_handle.expected_generation
        )
        expected_fingerprint = (
            async_handle.expected_snapshot_fingerprint
            or async_handle.workflow_app_runtime.loaded_snapshot_fingerprint
        )
        if expected_revision_id is None or expected_fingerprint is None:
            return

        with self._resolve_runtime_lifecycle_lock(workflow_runtime_id):
            recovery_target = self._get_recoverable_runtime_target(workflow_runtime_id)
            if recovery_target is None:
                return
            latest, revision_fingerprint = recovery_target
            if (
                latest.active_revision_id != expected_revision_id
                or latest.desired_revision_id != expected_revision_id
                or latest.revision_generation != expected_generation
                or revision_fingerprint != expected_fingerprint
            ):
                # 旧异步任务的取消不能接管已经切换版本的稳定 Runtime id。
                return
            with self._lock:
                if workflow_runtime_id in getattr(self, "_groups", {}):
                    return  # 多组由监视器只恢复故障组。
                current_handle = self._handles.get(workflow_runtime_id)
            if current_handle is not None and current_handle.process.is_alive():
                return

            stored_worker_instance_id = latest.worker_instance_id
            try:
                runtime_state = self._start_runtime(
                    latest,
                    workflow_runtime_revision_id=expected_revision_id,
                    runtime_generation=expected_generation,
                    expected_snapshot_fingerprint=expected_fingerprint,
                )
            except ServiceError as error:
                failed_state = WorkflowRuntimeWorkerState(
                    observed_state="failed",
                    instance_id=stored_worker_instance_id,
                    loaded_snapshot_fingerprint=expected_fingerprint,
                    last_error=error.message,
                    health_summary={
                        "mode": "single-instance-sync",
                        "worker_state": "failed",
                        "last_error": error.message,
                    },
                )
                self._persist_runtime_state_event(
                    workflow_runtime_id=workflow_runtime_id,
                    runtime_state=failed_state,
                    event_type="runtime.failed",
                    message="workflow app runtime 在取消后进入失败状态",
                    expected_revision_id=expected_revision_id,
                    expected_generation=expected_generation,
                    expected_snapshot_fingerprint=expected_fingerprint,
                    expected_worker_instance_id=stored_worker_instance_id,
                    source_worker_instance_id=stored_worker_instance_id,
                )
                return

            with self._lock:
                recovered_handle = self._handles.get(workflow_runtime_id)
            persisted = self._persist_runtime_state_event(
                workflow_runtime_id=workflow_runtime_id,
                runtime_state=runtime_state,
                event_type="runtime.restarted",
                message="workflow app runtime 已在取消后恢复运行",
                expected_revision_id=expected_revision_id,
                expected_generation=expected_generation,
                expected_snapshot_fingerprint=expected_fingerprint,
                expected_worker_instance_id=stored_worker_instance_id,
                source_worker_instance_id=runtime_state.instance_id,
                source_handle=recovered_handle,
            )
            if not persisted:
                self._stop_runtime(workflow_runtime_id)

    @staticmethod
    def _mark_async_run_dispatched(
        async_handle: _WorkflowRuntimeAsyncRunHandle,
    ) -> None:
        """标记一条异步 WorkflowRun 已进入 worker 执行。"""

        if async_handle.dispatched_event.is_set():
            return
        async_handle.dispatched_event.set()
        async_handle.callbacks.on_started()

    def cleanup_parent_local_buffer_leases(
        self,
        execution_metadata: dict[str, object],
        *,
        require_complete: bool = False,
    ) -> int:
        """父进程兜底清理 worker 未能执行的输入资源。"""

        cleanup_items_snapshot = list_registered_execution_cleanups(execution_metadata)
        if not require_complete and self._resources_await_process_exit(cleanup_items_snapshot):
            return 0
        for cleanup_item in cleanup_items_snapshot:
            if (
                cleanup_item.resource_kind in {
                    WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_TREE,
                    WORKFLOW_EXECUTION_CLEANUP_KIND_DATASET_STORAGE_OBJECT,
                }
            ):
                try:
                    self.dataset_storage.delete_tree(cleanup_item.resource_id)
                except Exception as exc:
                    if require_complete:
                        raise
                    LOGGER.warning(
                        "父进程清理 Workflow 输入目录失败: object_key=%s error=%s",
                        cleanup_item.resource_id,
                        exc,
                    )

        cleanup_items = tuple(
            item
            for item in cleanup_items_snapshot
            if item.resource_kind == WORKFLOW_EXECUTION_CLEANUP_KIND_LOCAL_BUFFER_LEASE
        )
        if not cleanup_items:
            return 0
        try:
            client = self._get_cleanup_local_buffer_client()
        except Exception as exc:
            if require_complete:
                raise
            LOGGER.warning("创建 LocalBufferBroker cleanup client 失败: %s", exc)
            return 0
        if client is None:
            if require_complete:
                raise ServiceConfigurationError("待回收的输入 lease 缺少 LocalBufferBroker 通道")
            return 0
        released_count = 0
        for cleanup_item in cleanup_items:
            ownership_receipt_payload = cleanup_item.metadata.get("ownership_receipt")
            try:
                if isinstance(ownership_receipt_payload, dict):
                    client.conditional_release(
                        receipt=LeaseOwnershipReceipt.model_validate(
                            ownership_receipt_payload
                        )
                    )
                else:
                    client.release(cleanup_item.resource_id)
                released_count += 1
            except InvalidRequestError:
                if require_complete and isinstance(ownership_receipt_payload, dict):
                    raise
                # worker 可能已在退出前完成 cleanup；release 保持幂等兜底语义。
                continue
            except Exception as exc:
                self._invalidate_cleanup_local_buffer_client(client)
                if require_complete:
                    raise
                LOGGER.warning(
                    "父进程释放 LocalBufferBroker lease 失败: lease_id=%s error=%s",
                    cleanup_item.resource_id,
                    exc,
                )
                break
        return released_count

    def cleanup_local_buffer_ownership_receipts(
        self,
        receipts: Iterable[LeaseOwnershipReceipt],
    ) -> int:
        """按最新 owner receipt 条件释放尚未交付给 adapter 的输出 lease。

        Worker 在 cleanup 前可能已经把输出图片从 Run owner 转交给 response
        owner。父进程后续持久化或事件发布失败时，旧 cleanup receipt 已失效，
        必须使用 Worker 返回的新 receipt 回收；CAS identity 不匹配时不影响
        已被其他合法生命周期接管的 lease。
        """

        unique_receipts = tuple(
            {
                (
                    receipt.arena_id,
                    receipt.descriptor_index,
                    receipt.descriptor_generation,
                    receipt.lease_id,
                    receipt.broker_epoch,
                    receipt.owner_kind,
                    receipt.owner_id,
                    receipt.deadline_ns,
                ): receipt
                for receipt in receipts
            }.values()
        )
        if not unique_receipts:
            return 0
        try:
            client = self._get_cleanup_local_buffer_client()
        except Exception as exc:
            LOGGER.warning("创建 LocalBufferBroker output cleanup client 失败: %s", exc)
            return 0
        if client is None:
            return 0
        released_count = 0
        for receipt in unique_receipts:
            try:
                status = client.conditional_release(receipt=receipt)
                if status != "stale":
                    released_count += 1
            except InvalidRequestError:
                # deadline sweep、adapter 或其他合法 owner 可能已先完成释放。
                continue
            except Exception as exc:
                LOGGER.warning(
                    "父进程释放 Workflow 输出 lease 失败: lease_id=%s error=%s",
                    receipt.lease_id,
                    exc,
                )
                self._invalidate_cleanup_local_buffer_client(client)
                break
        return released_count

    def cleanup_workflow_run_local_buffer_owner(
        self, workflow_run_id: str, *, require_complete: bool = False,
    ) -> int:
        """按 run owner 前缀释放 worker 可能未登记的临时 ROI lease。"""

        normalized_run_id = workflow_run_id.strip()
        if not normalized_run_id:
            return 0
        if not require_complete and getattr(self, "_retained_resource_handles", None):
            with self._lock:
                if normalized_run_id in getattr(self, "_retained_resource_handles", {}):
                    return 0
        try:
            with self._owner_cleanup_client() as client:
                if client is None:
                    return 0
                return client.release_owner(
                    owner_kind="workflow-runtime",
                    owner_id_prefix=f"{normalized_run_id}:",
                )
        except Exception as exc:
            if require_complete:
                raise
            LOGGER.warning(
                "父进程按 Workflow Run owner 释放 LocalBufferBroker lease 失败: "
                "workflow_run_id=%s error=%s",
                normalized_run_id,
                exc,
            )
            return 0

    @contextmanager
    def _owner_cleanup_client(self) -> Iterator[LocalBufferBrokerClient | None]:
        """同拍清理重叠时独占临时响应路由，生命周期限定在当前同步调用内。"""

        provider = getattr(self, "_cleanup_client_provider", None)
        lock = getattr(self, "_owner_cleanup_lock", None)
        if lock is None:
            lock = vars(self).setdefault("_owner_cleanup_lock", Lock())
        borrowed = provider is not None and lock.acquire(blocking=False)
        if provider is not None and not borrowed:
            # 直达通道只登记本进程响应路由，不启动转发线程。旧宿主仍复用常驻通道。
            temporary = provider()
            if temporary is None:
                raise ServiceConfigurationError("并发清理时 LocalBufferBroker 不可用")
            try:
                yield temporary
            finally:
                temporary.close()
            return
        try:
            client = self._get_cleanup_local_buffer_client()
            try:
                yield client
            except Exception:
                if client is not None:
                    self._invalidate_cleanup_local_buffer_client(client)
                raise
        finally:
            if borrowed:
                lock.release()

    def _get_cleanup_local_buffer_client(self) -> LocalBufferBrokerClient | None:
        """复用父进程 cleanup 控制通道，避免每个 Workflow Run 创建队列。"""

        cleanup_lock = getattr(self, "_cleanup_client_lock", None)
        if cleanup_lock is None:
            cleanup_lock = Lock()
            self._cleanup_client_lock = cleanup_lock
        with cleanup_lock:
            client = getattr(self, "_cleanup_local_buffer_client", None)
            if client is not None:
                return client
            # 清理只在父进程执行，直接登记响应路由，避免经过 Worker 跨进程转发线程。
            provider = getattr(self, "_cleanup_client_provider", None)
            if provider is None:
                # 只提供 Worker 事件通道的独立宿主仍须完成原有租约回收。
                if getattr(self, "local_buffer_broker_event_channel_provider", None) is None:
                    return None
                channel = self._resolve_local_buffer_broker_event_channel()
                if channel is None:
                    return None
                client = LocalBufferBrokerClient(channel)
            else:
                client = provider()
            self._cleanup_local_buffer_client = client
            return client

    def _cleanup_failed_run_response(self, metadata: dict[str, object]) -> None:
        """整组退出后回收已 handoff、但因收尾失败未能交付的响应 owner。"""
        raw_plan = metadata.get(WORKFLOW_OUTPUT_DELIVERY_PLAN_METADATA_KEY)
        if raw_plan is None:
            return
        plan = WorkflowOutputDeliveryPlan.model_validate(raw_plan)
        if plan.attachment_delivery_kind != "local-buffer":
            return
        client = self._get_cleanup_local_buffer_client()
        if client is None:
            raise ServiceConfigurationError("待回收的响应 owner 缺少 LocalBufferBroker 通道")
        try:
            client.release_owner(owner_kind=plan.response_owner_kind, owner_id=plan.response_owner_id)
        except Exception:
            self._invalidate_cleanup_local_buffer_client(client)
            raise

    def _close_cleanup_local_buffer_client(self) -> None:
        """关闭管理器持有的持久化 cleanup 控制通道。"""

        cleanup_lock = getattr(self, "_cleanup_client_lock", None)
        if cleanup_lock is None:
            return
        with cleanup_lock:
            client = getattr(self, "_cleanup_local_buffer_client", None)
            if client is not None:
                client.close()
            self._cleanup_local_buffer_client = None

    def _invalidate_cleanup_local_buffer_client(
        self,
        client: LocalBufferBrokerClient,
    ) -> None:
        """失效断开的 cleanup client，使后续调用可连接重启后的 broker。"""

        cleanup_lock = getattr(self, "_cleanup_client_lock", None)
        if cleanup_lock is None:
            cleanup_lock = Lock()
            self._cleanup_client_lock = cleanup_lock
        should_close = False
        with cleanup_lock:
            if getattr(self, "_cleanup_local_buffer_client", None) is client:
                self._cleanup_local_buffer_client = None
                should_close = True
        if not should_close:
            return
        try:
            client.close()
        except Exception as exc:  # pragma: no cover - 仅记录关闭兜底失败
            LOGGER.warning("关闭失效 LocalBufferBroker cleanup client 失败: %s", exc)

    def _request_runtime_state(
        self, handle: _WorkflowRuntimeProcessHandle
    ) -> WorkflowRuntimeWorkerState:
        """向指定 worker 请求当前状态。"""

        with handle.request_lock:
            message_id = uuid4().hex
            return self._wait_for_runtime_state(
                handle,
                message_id=message_id,
                timeout_seconds=5.0,
                payload={
                    "message_type": "health-check",
                    "message_id": message_id,
                    "workflow_runtime_id": handle.workflow_runtime_id,
                },
            )

    def _wait_for_startup_state(
        self,
        handle: _WorkflowRuntimeProcessHandle,
        *,
        timeout_seconds: float,
    ) -> WorkflowRuntimeWorkerState:
        """等待 worker 首次启动状态消息。"""

        deadline = monotonic() + max(0.1, timeout_seconds)
        while not handle.started_event.wait(timeout=0.1):
            if not handle.process.is_alive():
                # 子进程退出时 Queue 已刷出；响应线程先消费错误，再报告空队列退出。
                # 只有响应线程自身退出才使用退出码兜底，避免抢在具体错误之前清理。
                if handle.response_thread is not None and handle.response_thread.is_alive():
                    if monotonic() < deadline:
                        continue
                process_exit_code = handle.process.exitcode
                raise ServiceConfigurationError(
                    "workflow runtime worker 在启动完成前退出",
                    details={
                        "workflow_runtime_id": handle.workflow_runtime_id,
                        "process_exit_code": process_exit_code,
                    },
                )
            if monotonic() >= deadline:
                raise OperationTimeoutError(
                    "等待 workflow runtime worker 启动状态超时",
                    details={
                        "workflow_runtime_id": handle.workflow_runtime_id,
                        "timeout_seconds": timeout_seconds,
                    },
                )
        if handle.startup_error is not None:
            raise handle.startup_error
        runtime_state = self._read_cached_runtime_state(handle)
        if runtime_state is None:
            raise ServiceConfigurationError("workflow runtime worker 启动状态缺失")
        return runtime_state

    def _wait_for_runtime_state(
        self,
        handle: _WorkflowRuntimeProcessHandle,
        *,
        message_id: str,
        timeout_seconds: float,
        payload: dict[str, object],
    ) -> WorkflowRuntimeWorkerState:
        """等待 worker 返回 runtime-state 消息。"""

        message = self._wait_for_control_response(
            handle, message_id=message_id, timeout_seconds=timeout_seconds, payload=payload
        )
        return self._attach_parent_health_summary(
            handle, deserialize_runtime_state(message)
        )

    def _wait_for_control_response(
        self, handle: _WorkflowRuntimeProcessHandle, *, message_id: str,
        timeout_seconds: float, payload: dict[str, object],
    ) -> dict[str, object]:
        """按消息编号分发控制命令并等待对应回执，保留状态之外的命令结果。"""
        pending = _WorkflowRuntimePendingResponse()
        with handle.state_lock:
            if handle.expected_shutdown and payload["message_type"] == "device-action":
                raise ResourceConflictError("设备所属 Worker 正在停止")
            if not handle.process.is_alive():
                raise ServiceConfigurationError(
                    "workflow runtime worker 当前未运行",
                    details={"workflow_runtime_id": handle.workflow_runtime_id},
                )
            handle.pending_responses[message_id] = pending
            try:
                handle.request_queue.put(dict(payload))
            except Exception as error:
                handle.pending_responses.pop(message_id, None)
                raise ServiceConfigurationError("Workflow Worker 控制消息发送失败") from error
        if not pending.event.wait(timeout=max(0.1, timeout_seconds)):
            with handle.state_lock:
                handle.pending_responses.pop(message_id, None)
            raise OperationTimeoutError(
                "等待 workflow runtime worker 状态响应超时",
                details={
                    "workflow_runtime_id": handle.workflow_runtime_id,
                    "timeout_seconds": timeout_seconds,
                },
            )
        message = pending.response or {}
        if pending.error_message is not None:
            raise ServiceConfigurationError(
                pending.error_message,
                details={"workflow_runtime_id": handle.workflow_runtime_id},
            )
        return message

    def _read_cached_runtime_state(
        self,
        handle: _WorkflowRuntimeProcessHandle,
    ) -> WorkflowRuntimeWorkerState | None:
        """读取父进程缓存的最新 runtime 状态。"""

        with handle.state_lock:
            return handle.latest_runtime_state

    def _attach_parent_health_summary(
        self,
        handle: _WorkflowRuntimeProcessHandle,
        runtime_state: WorkflowRuntimeWorkerState,
    ) -> WorkflowRuntimeWorkerState:
        """把父进程持有的 broker channel 状态合并到 worker health。"""

        health_summary = dict(runtime_state.health_summary)
        if getattr(handle, "interval_stats", None):
            health_summary["interval_stats"] = dict(handle.interval_stats)
        if getattr(handle, "startup_timings_ms", None):
            health_summary["startup_timings_ms"] = dict(handle.startup_timings_ms)
        if getattr(self, "project_runtime", None):
            devices = self.project_runtime.status(handle.worker_instance_id)
            if devices:
                health_summary["project_devices"] = devices
            else:
                health_summary.pop("project_devices", None)
        health_summary["parent_local_buffer_broker_channel"] = (
            build_parent_broker_channel_summary(
                handle.local_buffer_broker_event_channel
            )
        )
        return replace(runtime_state, health_summary=health_summary)

    def _terminate_failed_handle(
        self,
        *,
        workflow_runtime_id: str,
        handle: _WorkflowRuntimeProcessHandle,
    ) -> None:
        """在同步调用超时或崩溃后强制清理句柄。"""

        with handle.state_lock:
            handle.expected_shutdown = True
        self._cleanup_handle(handle)
        self._remove_handle_if_current(workflow_runtime_id, handle)
        # 同步调用线程可能在 monitor 已取得旧句柄快照后完成清理。显式唤醒
        # monitor，使其立即扫描 desired=running 且已缺失 worker 的 Runtime。
        self._recovery_scan_requested.set()
        self._monitor_wake_event.set()

    def _remove_handle_if_current(
        self,
        workflow_runtime_id: str,
        handle: _WorkflowRuntimeProcessHandle,
    ) -> bool:
        """只移除调用方实际观察到的 handle，避免误删后继 worker。"""

        with self._lock:
            groups = getattr(self, "_groups", {}).get(workflow_runtime_id)
            if groups:
                if groups.members.get(handle.group_id) is not handle:
                    return False
                groups.members.pop(handle.group_id)
                if not groups.closing:
                    state = handle.latest_runtime_state
                    groups.failures[handle.group_id] = (state and state.last_error) or "Worker 已退出"
                return True
            if self._handles.get(workflow_runtime_id) is not handle:
                return False
            self._handles.pop(workflow_runtime_id, None)
            return True

    def _cleanup_handle(
        self, handle: _WorkflowRuntimeProcessHandle, *, graceful_only: bool = False
    ) -> None:
        """按单一所有权关闭并回收句柄，自动排空只检查进程组已清空。"""

        # monitor、显式 stop/restart 和 startup 失败可能同时观察到同一个旧
        # handle。清理锁保证 Queue、Process 和 dispatcher 只由一个调用方
        # 关闭；expected_shutdown 让尚未进入清理的 monitor 不再重复接管。
        with handle.cleanup_lock:
            if handle.cleanup_completed:
                return
            with handle.state_lock:
                handle.expected_shutdown = True

            if graceful_only:
                handle.process.stop_group(timeout=10, force=False)
            else:
                handle.process.stop_group(timeout=10)
            # 停止失败时此表留在原 handle，恢复/再次停止仍须完成同一归属的清理。
            with handle.state_lock:
                deferred = tuple(handle.pending_resource_cleanups.items())
            for run_id, metadata in deferred:
                self.cleanup_workflow_run_local_buffer_owner(run_id, require_complete=True)
                self.cleanup_parent_local_buffer_leases(metadata, require_complete=True)
                self._cleanup_failed_run_response(metadata)
                with handle.state_lock:
                    handle.pending_resource_cleanups.pop(run_id, None)
                with self._lock:
                    getattr(self, "_retained_resource_handles", {}).pop(run_id, None)
            handle.response_stop_event.set()
            if handle.preview_channel is not None:
                handle.preview_channel.close()
            response_thread = handle.response_thread
            if response_thread is not None and response_thread.ident is not None:
                response_thread.join(timeout=1.0)
            if handle.published_inference_gateway_dispatcher is not None:
                handle.published_inference_gateway_dispatcher.stop()
            with handle.state_lock:
                for pending in handle.pending_responses.values():
                    pending.error_message = "workflow runtime worker 已退出"
                    pending.event.set()
                handle.pending_responses.clear()
                handle.active_run_request_ids.clear()
                handle.active_node_invocations.clear()
                handle.node_timeout_states.clear()
            handle.request_queue.close()
            handle.request_queue.join_thread()
            handle.response_queue.close()
            handle.response_queue.join_thread()
            worker_process.close_local_buffer_broker_channel(
                handle.local_buffer_broker_event_channel
            )
            worker_process.close_published_inference_gateway_channel(
                handle.published_inference_gateway_channel
            )
            if getattr(handle, "package_scope", None) is not None:
                handle.package_scope.close()
                handle.package_scope = None
            handle.cleanup_completed = True

    def _run_response_loop(self, handle: _WorkflowRuntimeProcessHandle) -> None:
        """持续消费指定 runtime worker 的响应队列。"""

        while not handle.response_stop_event.is_set():
            try:
                message = handle.response_queue.get(timeout=0.2)
            except Empty:
                if handle.started_event.is_set() or handle.process.is_alive():
                    continue
                # 轮询超时和观察到进程退出之间，子进程可能已刷出最后一条启动错误。
                # 在确认退出后无等待地取出它，仍走下方的身份验证和错误还原。
                try:
                    message = handle.response_queue.get_nowait()
                except (Empty, EOFError, OSError, ValueError):
                    handle.startup_error = ServiceConfigurationError(
                        "workflow runtime worker 在启动完成前退出，未返回启动错误",
                        details={"workflow_runtime_id": handle.workflow_runtime_id,
                                 "process_exit_code": handle.process.exitcode},
                    )
                    handle.started_event.set()
                    continue
            except Exception:
                continue
            if not isinstance(message, dict):
                continue

            response_put_at = message.pop("_response_put_at", None)
            if isinstance(response_put_at, float) and isinstance(message.get("timings"), dict):
                message["timings"]["worker_response_ipc_ms"] = _elapsed_ms(response_put_at)
            message_type = str(message.get("message_type") or "")
            request_id = str(message.get("request_id") or "")
            pending: _WorkflowRuntimePendingResponse | None = None
            try:
                self._validate_worker_response_identity(message, handle)
            except ServiceError as error:
                LOGGER.warning(
                    "丢弃身份不匹配的 workflow worker 消息: runtime_id=%s type=%s error=%s",
                    handle.workflow_runtime_id,
                    message_type,
                    error.message,
                )
                if request_id:
                    with handle.state_lock:
                        pending = handle.pending_responses.pop(request_id, None)
                    if pending is not None:
                        pending.error_message = error.message
                        pending.event.set()
                continue

            if message_type == "startup-failed":
                with handle.state_lock:
                    if not handle.started_event.is_set():
                        handle.startup_error = read_startup_failure(message)
                        handle.started_event.set()
                continue

            if message_type in {"node-started", "node-ended"}:
                self._handle_node_lifecycle_message(
                    handle=handle,
                    message=message,
                )
                continue

            runtime_state = try_deserialize_runtime_state_message(message)
            if runtime_state is not None:
                runtime_state = self._attach_parent_health_summary(
                    handle, runtime_state
                )
                should_persist = False
                event_type = "runtime.heartbeat_recovered"
                event_message = "workflow app runtime heartbeat 已恢复"
                with handle.state_lock:
                    handle.latest_runtime_state = runtime_state
                    handle.latest_runtime_state_monotonic = monotonic()
                    handle.background_failure_reported = False
                    if handle.heartbeat_timeout_reported and not handle.expected_shutdown:
                        handle.heartbeat_timeout_reported = False
                        should_persist = True
                    if request_id:
                        pending = handle.pending_responses.pop(request_id, None)
                    elif (
                        message_type == "runtime-state"
                        and not handle.started_event.is_set()
                    ):
                        handle.startup_changes = message.get("instance_changes", {})
                        handle.started_event.set()
                if pending is not None:
                    pending.response = message
                    pending.event.set()
                if should_persist:
                    self._persist_runtime_state_event(
                        workflow_runtime_id=handle.workflow_runtime_id,
                        runtime_state=runtime_state,
                        event_type=event_type,
                        message=event_message,
                        expected_revision_id=(handle.workflow_runtime_revision_id),
                        expected_generation=handle.runtime_generation,
                        expected_snapshot_fingerprint=(
                            handle.expected_snapshot_fingerprint
                        ),
                        expected_worker_instance_id=handle.worker_instance_id,
                        source_worker_instance_id=handle.worker_instance_id,
                        source_handle=handle,
                    )
                continue

            worker_state = try_deserialize_run_result_worker_state(message)
            if worker_state is not None:
                worker_state = self._attach_parent_health_summary(handle, worker_state)
                with handle.state_lock:
                    handle.latest_runtime_state = worker_state
                    handle.latest_runtime_state_monotonic = monotonic()

            if request_id:
                with handle.state_lock:
                    workflow_run_id = str(message.get("workflow_run_id") or "")
                    timeout_state = handle.node_timeout_states.pop(
                        workflow_run_id, None
                    )
                    if (
                        workflow_run_id
                        and handle.active_run_request_ids.get(workflow_run_id)
                        == request_id
                    ):
                        handle.active_run_request_ids.pop(workflow_run_id, None)
                    handle.active_node_invocations = {
                        invocation_id: invocation
                        for invocation_id, invocation in (
                            handle.active_node_invocations.items()
                        )
                        if invocation.workflow_run_id != workflow_run_id
                    }
                    pending = handle.pending_responses.pop(request_id, None)
                if pending is not None:
                    pending.response = (
                        self._build_node_timeout_response(
                            handle=handle,
                            timeout_state=timeout_state,
                        )
                        if timeout_state is not None
                        else message
                    )
                    pending.event.set()

    def _handle_node_lifecycle_message(
        self,
        *,
        handle: _WorkflowRuntimeProcessHandle,
        message: dict[str, object],
    ) -> None:
        """更新一个 worker generation 的 Node Pack invocation map。"""

        message_type = str(message.get("message_type") or "")
        workflow_run_id = str(message.get("workflow_run_id") or "").strip()
        invocation_id = str(message.get("node_invocation_id") or "").strip()
        if (
            not workflow_run_id
            or len(invocation_id) != 32
            or any(character not in "0123456789abcdef" for character in invocation_id)
        ):
            return
        if message_type == "node-ended":
            with handle.state_lock:
                existing = handle.active_node_invocations.get(invocation_id)
                if (
                    existing is not None
                    and existing.workflow_run_id == workflow_run_id
                    and existing.runtime_generation == handle.runtime_generation
                ):
                    handle.active_node_invocations.pop(invocation_id, None)
            # 删除节点只可能推迟下一次检查。已锁定的超时仍按原 grace 处理。
            return

        deadline_value = message.get("deadline_monotonic")
        grace_value = message.get("kill_grace_seconds")
        if (
            not isinstance(deadline_value, int | float)
            or isinstance(deadline_value, bool)
            or not math.isfinite(float(deadline_value))
            or not isinstance(grace_value, int | float)
            or isinstance(grace_value, bool)
            or not math.isfinite(float(grace_value))
            or float(grace_value) < 0
        ):
            return
        node_id = str(message.get("node_id") or "").strip()
        node_pack_id = str(message.get("node_pack_id") or "").strip()
        if not node_id or not node_pack_id:
            return
        with handle.state_lock:
            if workflow_run_id not in handle.active_run_request_ids:
                return
            handle.active_node_invocations[invocation_id] = _NodePackInvocation(
                workflow_run_id=workflow_run_id,
                node_invocation_id=invocation_id,
                node_id=node_id,
                node_pack_id=node_pack_id,
                deadline_monotonic=float(deadline_value),
                kill_grace_seconds=float(grace_value),
                runtime_generation=handle.runtime_generation,
            )
        # 较远的 deadline 由下一轮巡检覆盖，避免每个节点都唤醒全量进程检查。
        if deadline_value <= monotonic() + _MONITOR_INTERVAL_SECONDS:
            self._monitor_wake_event.set()

    def _build_node_timeout_response(
        self,
        *,
        handle: _WorkflowRuntimeProcessHandle,
        timeout_state: _NodePackRunTimeout,
    ) -> dict[str, object]:
        """构造不会被普通失败折叠的权威 Workflow timed_out 结果。"""

        latest_state = handle.latest_runtime_state
        return {
            "message_type": "worker-error",
            "request_id": timeout_state.request_id,
            "workflow_runtime_id": handle.workflow_runtime_id,
            "workflow_run_id": timeout_state.workflow_run_id,
            "workflow_runtime_revision_id": handle.workflow_runtime_revision_id,
            "runtime_generation": handle.runtime_generation,
            "snapshot_fingerprint": handle.expected_snapshot_fingerprint,
            "worker_instance_id": handle.worker_instance_id,
            "group_id": handle.group_id,
            "state": "timed_out",
            "outputs": {},
            "template_outputs": {},
            "node_records": [],
            "timings": {},
            "error_message": "Workflow Node Pack 节点执行超时",
            "error_details": {
                "error_code": "operation_timeout",
                "timeout_phase": "node_pack",
                "node_id": timeout_state.node_id,
                "node_pack_id": timeout_state.node_pack_id,
                "node_invocation_id": timeout_state.node_invocation_id,
                "deadline_monotonic": timeout_state.deadline_monotonic,
                "kill_grace_seconds": max(
                    0.0,
                    timeout_state.force_kill_deadline_monotonic
                    - timeout_state.deadline_monotonic,
                ),
            },
            "worker_state": {
                "observed_state": "running",
                "instance_id": handle.worker_instance_id,
                "process_id": handle.process.pid,
                "current_run_id": None,
                "started_at": latest_state.started_at if latest_state else None,
                "heartbeat_at": now_isoformat(),
                "loaded_snapshot_fingerprint": (handle.expected_snapshot_fingerprint),
                "last_error": None,
                "health_summary": (
                    dict(latest_state.health_summary) if latest_state else {}
                ),
            },
        }

    def _run_monitor_loop(self) -> None:
        """巡检 worker 心跳和异常退出，并把异常状态写入正式事件流。"""

        next_recovery_scan_at = 0.0
        while not self._monitor_stop_event.is_set():
            # 先清唤醒再观测状态，避免观测后到达的节点 deadline 或恢复请求被清掉。
            self._monitor_wake_event.clear()
            # 在读取句柄前确定上限，扫描期间刚注册的 Worker 也能按期被检查。
            check_by = monotonic() + _MONITOR_INTERVAL_SECONDS
            with self._lock:
                handles = (*self._handles.items(), *(
                    (key, handle) for key, groups in getattr(self, "_groups", {}).items()
                    for handle in groups.members.values() if not groups.closing
                ))
            now = monotonic()
            for workflow_runtime_id, handle in handles:
                runtime_state_to_persist: WorkflowRuntimeWorkerState | None = None
                event_type: str | None = None
                message: str | None = None
                remove_handle = False
                # cleanup_lock 覆盖 Process 句柄检查：同步超时、显式 stop/restart
                # 可能并行 close() 该句柄。若 monitor 使用旧快照读取已关闭的
                # Process，会抛出 ValueError 并导致整个恢复监控线程退出。
                with handle.cleanup_lock:
                    if handle.cleanup_completed:
                        continue
                    node_timeout_to_force = self._monitor_node_pack_timeouts(
                        handle=handle,
                        now=now,
                    )
                    with handle.state_lock:
                        process_alive = handle.process.is_alive()
                        latest_runtime_state = handle.latest_runtime_state
                        latest_runtime_state_monotonic = (
                            handle.latest_runtime_state_monotonic
                        )
                        if node_timeout_to_force is not None and (
                            handle.node_timeout_states.get(
                                node_timeout_to_force.workflow_run_id
                            )
                            != node_timeout_to_force
                            or handle.active_run_request_ids.get(
                                node_timeout_to_force.workflow_run_id
                            )
                            != node_timeout_to_force.request_id
                        ):
                            node_timeout_to_force = None
                        resource_health = (
                            latest_runtime_state.health_summary.get("worker_resources")
                            if latest_runtime_state is not None else None
                        )
                        if node_timeout_to_force is not None:
                            timeout_request_id = node_timeout_to_force.request_id
                            pending = handle.pending_responses.pop(
                                timeout_request_id, None
                            )
                            if pending is not None:
                                pending.response = self._build_node_timeout_response(
                                    handle=handle,
                                    timeout_state=node_timeout_to_force,
                                )
                                pending.event.set()
                            handle.active_run_request_ids.pop(
                                node_timeout_to_force.workflow_run_id, None
                            )
                            handle.node_timeout_states.pop(
                                node_timeout_to_force.workflow_run_id, None
                            )
                            handle.active_node_invocations = {
                                invocation_id: invocation
                                for invocation_id, invocation in (
                                    handle.active_node_invocations.items()
                                )
                                if invocation.workflow_run_id
                                != node_timeout_to_force.workflow_run_id
                            }
                            handle.expected_shutdown = True
                            runtime_state_to_persist = build_synthetic_runtime_state(
                                previous_state=latest_runtime_state,
                                observed_state="failed",
                                last_error=(
                                    "Workflow Node Pack 节点执行超时，grace 到期后终止 worker"
                                ),
                            )
                            handle.latest_runtime_state = runtime_state_to_persist
                            handle.latest_runtime_state_monotonic = now
                            event_type = "runtime.node_timed_out"
                            message = (
                                "workflow runtime Node Pack timeout 后已终止 worker"
                            )
                            remove_handle = True
                        elif (
                            not handle.expected_shutdown
                            and isinstance(resource_health, dict)
                            and resource_health.get("expired_operation")
                        ):
                            # 健康快照由子进程独立心跳提供，不在监控线程调用资源。
                            handle.expected_shutdown = True
                            failure_reason = (
                                "Workflow Worker 资源回收或监督失败"
                                if resource_health.get("failure_kind") == "resource_failure"
                                else "Workflow Worker 资源操作超时"
                            )
                            runtime_state_to_persist = build_synthetic_runtime_state(
                                previous_state=latest_runtime_state,
                                observed_state="failed",
                                last_error=failure_reason,
                            )
                            handle.latest_runtime_state = runtime_state_to_persist
                            event_type = "runtime.failed"
                            message = f"{failure_reason}，隔离进程组"
                            remove_handle = True
                        elif not process_alive:
                            if handle.expected_shutdown:
                                # stop/restart 调用方持有生命周期锁并负责移除、回收句柄；
                                # monitor 不能并发关闭相同 Queue/Process 资源。
                                continue
                            if not handle.background_failure_reported:
                                handle.background_failure_reported = True
                                runtime_state_to_persist = (
                                    build_synthetic_runtime_state(
                                        previous_state=latest_runtime_state,
                                        observed_state="failed",
                                        last_error="workflow runtime worker 进程已退出",
                                    )
                                )
                                handle.latest_runtime_state = runtime_state_to_persist
                                handle.latest_runtime_state_monotonic = now
                                event_type = "runtime.failed"
                                message = "workflow runtime worker 进程异常退出"
                            remove_handle = True
                        elif (
                            not handle.expected_shutdown
                            and latest_runtime_state is not None
                            and latest_runtime_state_monotonic is not None
                            and now - latest_runtime_state_monotonic
                            > float(handle.heartbeat_timeout_seconds)
                        ):
                            # 一次丢失先闭锁，连续两个窗口均无心跳才回收失联进程。
                            if handle.heartbeat_timeout_reported:
                                handle.expected_shutdown = True
                                remove_handle = True
                            handle.heartbeat_timeout_reported = True
                            runtime_state_to_persist = build_synthetic_runtime_state(
                                previous_state=latest_runtime_state,
                                observed_state="failed",
                                last_error="workflow runtime heartbeat 超时",
                            )
                            handle.latest_runtime_state = runtime_state_to_persist
                            handle.latest_runtime_state_monotonic = now
                            event_type = "runtime.heartbeat_timed_out"
                            message = "工作流连续两次心跳超时，回收进程" if remove_handle else "工作流心跳超时"
                if (
                    runtime_state_to_persist is not None
                    and event_type is not None
                    and message is not None
                ):
                    self._persist_runtime_state_event(
                        workflow_runtime_id=workflow_runtime_id,
                        runtime_state=runtime_state_to_persist,
                        event_type=event_type,
                        message=message,
                        expected_revision_id=(handle.workflow_runtime_revision_id),
                        expected_generation=handle.runtime_generation,
                        expected_snapshot_fingerprint=(
                            handle.expected_snapshot_fingerprint
                        ),
                        expected_worker_instance_id=handle.worker_instance_id,
                        source_worker_instance_id=handle.worker_instance_id,
                        source_handle=handle,
                    )
                if remove_handle:
                    detect_perf = perf_counter()
                    with self._lock:
                        groups_for_timing = self._groups.get(workflow_runtime_id)
                        if groups_for_timing is not None:
                            groups_for_timing.group_exit_detected_perf[handle.group_id] = detect_perf
                    try:
                        self._cleanup_handle(handle)
                    except Exception:
                        LOGGER.exception("Workflow 进程组未完成回收，保留归属并阻止自动恢复")
                        continue
                    if self._remove_handle_if_current(workflow_runtime_id, handle):
                        cleanup_done_perf = perf_counter()
                        with self._lock:
                            groups_for_timing = self._groups.get(workflow_runtime_id)
                            if groups_for_timing is not None:
                                groups_for_timing.group_cleanup_done_perf[handle.group_id] = cleanup_done_perf
                        self._recovery_scan_requested.set()
            scan_now = monotonic()
            if scan_now >= next_recovery_scan_at or self._recovery_scan_requested.is_set():
                # 扫描前清标记；扫描期间产生的新恢复请求保留到下一轮，不丢唤醒。
                self._recovery_scan_requested.clear()
                next_recovery_scan_at = scan_now + 0.5
                try:
                    self._schedule_desired_runtime_recoveries()
                except Exception:  # noqa: BLE001 - 数据库暂时不可用不能终止监控线程
                    LOGGER.exception("扫描 WorkflowAppRuntime 自动恢复状态失败")
            wait_seconds = self._resolve_monitor_wait_seconds(
                handles, check_by=min(check_by, next_recovery_scan_at),
            )
            self._monitor_wake_event.wait(wait_seconds)

    def _monitor_node_pack_timeouts(
        self,
        *,
        handle: _WorkflowRuntimeProcessHandle,
        now: float,
    ) -> _NodePackRunTimeout | None:
        """固化已到期 invocation，并返回 grace 已耗尽的最早 Run。"""

        with handle.state_lock:
            expired_invocations = sorted(
                (
                    invocation
                    for invocation in handle.active_node_invocations.values()
                    if invocation.runtime_generation == handle.runtime_generation
                    and invocation.deadline_monotonic <= now
                ),
                key=lambda item: (
                    item.deadline_monotonic,
                    item.node_invocation_id,
                ),
            )
            for invocation in expired_invocations:
                request_id = handle.active_run_request_ids.get(
                    invocation.workflow_run_id
                )
                if request_id is None:
                    continue
                force_deadline = (
                    invocation.deadline_monotonic + invocation.kill_grace_seconds
                )
                existing_timeout = handle.node_timeout_states.get(
                    invocation.workflow_run_id
                )
                if existing_timeout is None:
                    handle.node_timeout_states[invocation.workflow_run_id] = (
                        _NodePackRunTimeout(
                            workflow_run_id=invocation.workflow_run_id,
                            request_id=request_id,
                            node_invocation_id=invocation.node_invocation_id,
                            node_id=invocation.node_id,
                            node_pack_id=invocation.node_pack_id,
                            deadline_monotonic=invocation.deadline_monotonic,
                            observed_monotonic=now,
                            force_kill_deadline_monotonic=force_deadline,
                            runtime_generation=handle.runtime_generation,
                        )
                    )
                elif force_deadline < existing_timeout.force_kill_deadline_monotonic:
                    handle.node_timeout_states[invocation.workflow_run_id] = replace(
                        existing_timeout,
                        force_kill_deadline_monotonic=force_deadline,
                    )
                if handle.run_cancellation_event is not None:
                    handle.run_cancellation_event.set()

            force_candidates = tuple(
                timeout_state
                for timeout_state in handle.node_timeout_states.values()
                if timeout_state.runtime_generation == handle.runtime_generation
                and timeout_state.force_kill_deadline_monotonic <= now
            )
            if not force_candidates:
                return None
            return min(
                force_candidates,
                key=lambda item: (
                    item.force_kill_deadline_monotonic,
                    item.node_invocation_id,
                ),
            )

    @staticmethod
    def _resolve_monitor_wait_seconds(
        handles: tuple[tuple[str, _WorkflowRuntimeProcessHandle], ...],
        *,
        check_by: float,
    ) -> float:
        """在巡检和恢复上限 check_by 内，按最早节点或强制退出截止时间等待。"""

        next_deadline: float | None = None
        for _, handle in handles:
            with handle.state_lock:
                deadlines = [
                    invocation.deadline_monotonic
                    for invocation in handle.active_node_invocations.values()
                ]
                deadlines.extend(
                    timeout_state.force_kill_deadline_monotonic
                    for timeout_state in handle.node_timeout_states.values()
                )
            if deadlines:
                candidate = min(deadlines)
                next_deadline = (
                    candidate
                    if next_deadline is None
                    else min(next_deadline, candidate)
                )
        now = monotonic()
        remaining = min(_MONITOR_INTERVAL_SECONDS, max(0.0, check_by - now))
        if next_deadline is None:
            return remaining
        return min(remaining, max(0.001, next_deadline - now))

    def _schedule_desired_runtime_recoveries(self) -> None:
        """扫描 desired=running 记录并并行调度缺失 worker 的恢复。"""

        if self._stopping.is_set():
            return
        recoverable_runtimes = self._load_recoverable_desired_runtimes()
        now = monotonic()
        max_parallel = max(1, self.settings.workflow_runtime.model_startup_parallelism)
        for workflow_app_runtime in recoverable_runtimes:
            runtime_id = workflow_app_runtime.workflow_runtime_id
            with self._lock:
                groups = getattr(self, "_groups", {}).get(runtime_id)
                if groups:
                    self._schedule_group_recovery(groups, workflow_app_runtime, now, max_parallel)
                    continue
            if self.is_runtime_available(runtime_id):
                continue
            with self._lock:
                # 异步 run 的数据库终态会先于事件追加完成。必须等回调完整返回后
                # 再恢复 worker，避免 runtime.recovered 先于 runtime.failed 发布，
                # 也避免请求上下文结束时仍有后台线程写临时存储。
                if any(
                    async_handle.workflow_app_runtime.workflow_runtime_id == runtime_id
                    for async_handle in self._async_runs.values()
                ):
                    continue
                recovery_thread = self._recovery_threads.get(runtime_id)
                if recovery_thread is not None and recovery_thread.is_alive():
                    continue
                active_count = sum(
                    1 for item in self._recovery_threads.values() if item.is_alive()
                )
                if active_count >= max_parallel:
                    break
                if self._recovery_next_attempt_at.get(runtime_id, 0.0) > now:
                    continue
                recovery_thread = Thread(
                    target=self._recover_desired_runtime,
                    args=(workflow_app_runtime,),
                    name=f"workflow-runtime-recovery-{runtime_id}",
                    daemon=True,
                )
                self._recovery_threads[runtime_id] = recovery_thread
                recovery_thread.start()

    def _load_recoverable_desired_runtimes(
        self,
    ) -> tuple[WorkflowAppRuntime, ...]:
        """读取 active revision 与当前 generation 一致的期望运行 Runtime。"""

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            return tuple(
                runtime
                for runtime in unit_of_work.workflow_runtime.list_recoverable_workflow_app_runtimes()
                if not recovery_blocked(runtime)
            )
        finally:
            unit_of_work.close()

    def _recover_desired_runtime(
        self,
        workflow_app_runtime: WorkflowAppRuntime,
    ) -> None:
        """恢复一个缺失的 desired=running runtime，并记录结果和退避。"""

        runtime_id = workflow_app_runtime.workflow_runtime_id
        failure_context: tuple[WorkflowAppRuntime, str] | None = None
        recovery_worker_instance_id: str | None = None
        try:
            if self._stopping.is_set():
                return
            with self.runtime_lifecycle_guard(runtime_id, acquisition_mode="reject"):
                # 调度后可能已有显式 start 完成；后台恢复不能排在控制操作后再次夺取准入。
                if self._stopping.is_set() or self.is_runtime_available(runtime_id):
                    return
                recovery_target = self._get_recoverable_runtime_target(runtime_id)
                if recovery_target is None:
                    return
                latest, expected_fingerprint = recovery_target
                failure_context = recovery_target
                expected_revision_id = latest.active_revision_id
                if expected_revision_id is None:
                    return
                expected_generation = latest.revision_generation
                stored_worker_instance_id = latest.worker_instance_id
                if missing_cuda_for_snapshot(latest, self.dataset_storage, self.session_factory):
                    reason = "未检测到可用的 NVIDIA CUDA 设备，已停止依赖 GPU 的工作流。"
                    self._persist_runtime_state_event(
                        workflow_runtime_id=runtime_id,
                        runtime_state=WorkflowRuntimeWorkerState(
                            observed_state="stopped", last_error=reason,
                            health_summary={"device_unavailable": "cuda"},
                        ),
                        event_type="runtime.device_unavailable",
                        message=reason,
                        expected_revision_id=expected_revision_id,
                        expected_generation=expected_generation,
                        expected_snapshot_fingerprint=expected_fingerprint,
                        expected_worker_instance_id=stored_worker_instance_id,
                        source_worker_instance_id=None,
                        stop_for_device=True,
                    )
                    return
                runtime_state = self._start_runtime(
                    latest,
                    workflow_runtime_revision_id=expected_revision_id,
                    runtime_generation=expected_generation,
                    expected_snapshot_fingerprint=expected_fingerprint,
                )
                recovery_worker_instance_id = runtime_state.instance_id
                if self._stopping.is_set():
                    self._stop_runtime(runtime_id)
                    return
                with self._lock:
                    recovered_handle = self._handles.get(runtime_id)
                persisted = self._persist_runtime_state_event(
                    workflow_runtime_id=runtime_id,
                    runtime_state=runtime_state,
                    event_type="runtime.recovered",
                    message="workflow app runtime 已按持久化期望状态恢复",
                    expected_revision_id=expected_revision_id,
                    expected_generation=expected_generation,
                    expected_snapshot_fingerprint=expected_fingerprint,
                    expected_worker_instance_id=stored_worker_instance_id,
                    source_worker_instance_id=runtime_state.instance_id,
                    source_handle=recovered_handle,
                )
                if not persisted:
                    self._stop_runtime(runtime_id)
                    return
            with self._lock:
                self._recovery_failures.pop(runtime_id, None)
                self._recovery_next_attempt_at.pop(runtime_id, None)
        except WorkflowRuntimeBusyError:
            # 由既有下一次缺失 worker 扫描复核，不把正常启停记为恢复故障。
            return
        except Exception as error:  # noqa: BLE001 - 单个 runtime 失败不能终止恢复线程
            if recovery_worker_instance_id is not None:
                try:
                    with self._resolve_runtime_lifecycle_lock(runtime_id):
                        with self._lock:
                            failed_handle = self._handles.get(runtime_id)
                            failed_groups = self._groups.get(runtime_id)
                        if ((failed_handle and failed_handle.worker_instance_id == recovery_worker_instance_id)
                                or (failed_groups and failed_groups.instance_id == recovery_worker_instance_id)):
                            self._stop_runtime(runtime_id)
                except Exception:  # noqa: BLE001 - 恢复失败后的清理不能覆盖原错误
                    pass
            recovery = (build_recovery_failure(error, failure_context[0])
                        if failure_context is not None else None)
            with self._lock:
                failure_count = (recovery["attempt"] if recovery is not None
                                 else self._recovery_failures.get(runtime_id, 0) + 1)
                self._recovery_failures[runtime_id] = failure_count
                self._recovery_next_attempt_at[runtime_id] = monotonic() + min(
                    60.0,
                    float(2 ** min(failure_count - 1, 6)),
                )
            if failure_context is None:
                return
            failed_runtime, expected_fingerprint = failure_context
            expected_revision_id = failed_runtime.active_revision_id
            if expected_revision_id is None:
                return
            runtime_state = build_synthetic_runtime_state(
                previous_state=None,
                observed_state="failed",
                last_error=f"workflow runtime 自动恢复失败: {error}",
            )
            runtime_state = replace(
                runtime_state,
                instance_id=failed_runtime.worker_instance_id,
                loaded_snapshot_fingerprint=expected_fingerprint,
                health_summary={"recovery": recovery},
            )
            try:
                self._persist_runtime_state_event(
                    workflow_runtime_id=runtime_id,
                    runtime_state=runtime_state,
                    event_type="runtime.recovery_failed",
                    message=("workflow app runtime 自动恢复失败，将按退避策略重试"
                             if recovery["retryable"] else
                             "workflow app runtime 自动恢复已暂停；修正配置后点击启动，节点已改变时需重新发布"),
                    expected_revision_id=expected_revision_id,
                    expected_generation=failed_runtime.revision_generation,
                    expected_snapshot_fingerprint=expected_fingerprint,
                    expected_worker_instance_id=(failed_runtime.worker_instance_id),
                    source_worker_instance_id=failed_runtime.worker_instance_id,
                )
            except Exception:  # noqa: BLE001 - 数据库暂时不可用时保持恢复循环存活
                pass
        finally:
            with self._lock:
                self._recovery_threads.pop(runtime_id, None)

    def _get_recoverable_runtime_target(
        self,
        workflow_runtime_id: str,
    ) -> tuple[WorkflowAppRuntime, str] | None:
        """读取仍可恢复的 active revision 及其不可变 snapshot 指纹。"""

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            workflow_app_runtime = (
                unit_of_work.workflow_runtime.get_workflow_app_runtime(
                    workflow_runtime_id
                )
            )
            if (
                workflow_app_runtime is None
                or workflow_app_runtime.desired_state != "running"
                or recovery_blocked(workflow_app_runtime)
                or workflow_app_runtime.active_revision_id is None
                or workflow_app_runtime.desired_revision_id
                != workflow_app_runtime.active_revision_id
            ):
                return None
            revision = unit_of_work.workflow_runtime.get_workflow_runtime_revision(
                workflow_app_runtime.active_revision_id
            )
            if (
                revision is None
                or revision.state != "active"
                or revision.generation != workflow_app_runtime.revision_generation
            ):
                return None
            return (
                workflow_app_runtime,
                revision.expected_snapshot_fingerprint,
            )
        finally:
            unit_of_work.close()

    def _persist_runtime_state_event(
        self,
        *,
        workflow_runtime_id: str,
        runtime_state: WorkflowRuntimeWorkerState,
        event_type: str,
        message: str,
        expected_revision_id: str | None,
        expected_generation: int,
        expected_snapshot_fingerprint: str | None,
        expected_worker_instance_id: str | None,
        source_worker_instance_id: str | None,
        source_handle: _WorkflowRuntimeProcessHandle | None = None,
        stop_for_device: bool = False,
    ) -> bool:
        """仅在 revision 与 worker epoch 未变化时回写后台状态和事件。"""

        if expected_revision_id is None or expected_snapshot_fingerprint is None:
            return False
        if (
            runtime_state.instance_id is not None
            and runtime_state.instance_id != source_worker_instance_id
        ):
            return False
        if (
            runtime_state.loaded_snapshot_fingerprint is not None
            and runtime_state.loaded_snapshot_fingerprint
            != expected_snapshot_fingerprint
        ):
            return False
        if source_handle is not None:
            with self._lock:
                current_handle = self._current(workflow_runtime_id, source_handle)
                groups = getattr(self, "_groups", {}).get(workflow_runtime_id)
                if groups and current_handle and source_handle.worker_instance_id == source_worker_instance_id:
                    runtime_state = groups.state(self.project_runtime)
                    message = f"执行组 {source_handle.group_id} · {message}"
                    source_handle = None
                    expected_worker_instance_id = source_worker_instance_id = groups.instance_id
            if source_handle and (
                not current_handle
                or source_handle.workflow_runtime_revision_id != expected_revision_id
                or source_handle.runtime_generation != expected_generation
                or source_handle.expected_snapshot_fingerprint
                != expected_snapshot_fingerprint
                or source_handle.worker_instance_id != source_worker_instance_id
            ):
                return False

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        updated_runtime: WorkflowAppRuntime | None = None
        try:
            workflow_app_runtime = (
                unit_of_work.workflow_runtime.get_workflow_app_runtime(
                    workflow_runtime_id
                )
            )
            if (
                workflow_app_runtime is None
                or workflow_app_runtime.desired_state != "running"
                or workflow_app_runtime.active_revision_id != expected_revision_id
                or workflow_app_runtime.desired_revision_id != expected_revision_id
                or workflow_app_runtime.revision_generation != expected_generation
                or workflow_app_runtime.worker_instance_id
                != expected_worker_instance_id
            ):
                return False
            revision = unit_of_work.workflow_runtime.get_workflow_runtime_revision(
                expected_revision_id
            )
            if (
                revision is None
                or revision.state != "active"
                or revision.generation != expected_generation
                or revision.expected_snapshot_fingerprint
                != expected_snapshot_fingerprint
            ):
                return False
            updated_runtime = replace(
                workflow_app_runtime,
                observed_state=runtime_state.observed_state,
                updated_at=now_isoformat(),
                heartbeat_at=runtime_state.heartbeat_at,
                worker_instance_id=source_worker_instance_id,
                worker_process_id=runtime_state.process_id,
                loaded_snapshot_fingerprint=expected_snapshot_fingerprint,
                last_error=runtime_state.last_error,
                health_summary=dict(runtime_state.health_summary),
            )
            if stop_for_device:
                updated_runtime = replace(
                    updated_runtime,
                    desired_state="stopped",
                    last_stopped_at=updated_runtime.updated_at,
                    loaded_snapshot_fingerprint=None,
                )
            updated = unit_of_work.workflow_runtime.update_workflow_app_runtime_state_if_current(
                updated_runtime,
                expected_generation=expected_generation,
                expected_revision_id=expected_revision_id,
                expected_worker_instance_id=expected_worker_instance_id,
                expected_desired_state="running",
            )
            if not updated:
                unit_of_work.rollback()
                return False
            unit_of_work.commit()
        finally:
            unit_of_work.close()
        if updated_runtime is None:
            return False
        append_workflow_app_runtime_event(
            dataset_storage=self.dataset_storage,
            service_event_bus=self.service_event_bus,
            session_factory=self.session_factory,
            workflow_app_runtime=updated_runtime,
            event_type=event_type,
            message=message,
        )
        self._notify_runtime_status_changed(workflow_runtime_id)
        return True

    def _resolve_runtime_start_timeout_seconds(
        self, *, has_model_loaders: bool = False
    ) -> float:
        """返回 runtime worker 启动阶段的控制面等待超时。"""

        configured_timeout_seconds = float(
            self.settings.deployment_process_supervisor.startup_timeout_seconds
        )
        if not has_model_loaders:
            return max(configured_timeout_seconds, 5.0)
        model_startup_timeout_seconds = float(
            self.settings.workflow_runtime.model_startup_timeout_seconds
        )
        return max(
            configured_timeout_seconds,
            model_startup_timeout_seconds,
            5.0,
        )

    def _resolve_runtime_lifecycle_lock(self, workflow_runtime_id: str) -> RLock:
        """返回当前 Runtime 的唯一锁；活动调用持有强引用，历史 ID 不常驻。"""

        with self._runtime_lifecycle_registry_lock:
            lock = self._runtime_lifecycle_locks.get(workflow_runtime_id)
            if lock is None:
                lock = RLock()
                self._runtime_lifecycle_locks[workflow_runtime_id] = lock
            return lock

    @contextmanager
    def event_admission_guard(self, workflow_runtime_id: str, *, scheduled: bool) -> Iterator[None]:
        """多组定时和 SDK 事件只协调准入。外部事件不无限排队，也不等执行结束。"""
        with self._lock:
            groups = self._groups.get(workflow_runtime_id)
        if groups is None:
            yield
            return
        if not groups.event_admission.acquire(timeout=-1 if scheduled else 0.1):
            raise WorkflowRuntimeBusyError(details={
                "workflow_runtime_id": workflow_runtime_id, "busy_phase": "event_admission",
            })
        try:
            yield
        finally:
            groups.event_admission.release()

    @contextmanager
    def runtime_lifecycle_guard(
        self, workflow_runtime_id: str, *, acquisition_mode: str = "wait",
    ) -> Iterator[None]:
        """同一 Runtime 控制操作串行化；实时 reject 准入不等待控制锁。"""

        if acquisition_mode not in {"wait", "reject"}:
            raise InvalidRequestError(
                "Workflow Runtime lifecycle acquisition_mode 不合法",
                details={"acquisition_mode": acquisition_mode},
            )
        lock = self._resolve_runtime_lifecycle_lock(workflow_runtime_id)
        if not lock.acquire(blocking=acquisition_mode == "wait"):
            raise WorkflowRuntimeBusyError(details={
                "workflow_runtime_id": workflow_runtime_id,
                "busy_phase": "runtime_lifecycle",
            })
        try:
            yield
        finally:
            lock.release()

    def acquire_execution_token(
        self,
        *,
        workflow_app_runtime: WorkflowAppRuntime,
        workflow_run_id: str,
        timeout_seconds: float,
        acquisition_mode: str,
        entry_key: str = "invoke",
        target_worker_id: str | None = None,
        expected_revision_id: str | None = None,
        expected_generation: int | None = None,
        expected_snapshot_fingerprint: str | None = None,
        cancel_event: Event | None = None,
    ) -> WorkflowRuntimeExecutionToken:
        """按 wait/reject 模式取得唯一真实 Runtime 执行权。"""

        if self._stopping.is_set():
            raise InvalidRequestError("Workflow manager 已停止接入，禁止执行")
        if acquisition_mode not in {"wait", "reject"}:
            raise InvalidRequestError(
                "Workflow Runtime execution acquisition_mode 不合法",
                details={"acquisition_mode": acquisition_mode},
            )
        wait_started_at = perf_counter()
        deadline = monotonic() + float(timeout_seconds)
        workflow_runtime_id = workflow_app_runtime.workflow_runtime_id
        lifecycle_lock = self._resolve_runtime_lifecycle_lock(workflow_runtime_id)
        lifecycle_lock_acquired = False
        request_lock_acquired = False
        handle: _WorkflowRuntimeProcessHandle | None = None
        try:
            if acquisition_mode == "reject":
                lifecycle_lock_acquired = lifecycle_lock.acquire(blocking=False)
                if not lifecycle_lock_acquired:
                    raise WorkflowRuntimeBusyError(
                        details={
                            "workflow_runtime_id": workflow_runtime_id,
                            "workflow_run_id": workflow_run_id,
                            "busy_phase": "runtime_lifecycle",
                        }
                    )
            else:
                while not lifecycle_lock_acquired:
                    self._raise_if_execution_cancelled(
                        cancel_event,
                        workflow_runtime_id=workflow_runtime_id,
                        workflow_run_id=workflow_run_id,
                    )
                    remaining_seconds = deadline - monotonic()
                    if remaining_seconds <= 0:
                        raise OperationTimeoutError(
                            "等待 workflow runtime 生命周期操作完成超时",
                            details={
                                "workflow_runtime_id": workflow_runtime_id,
                                "workflow_run_id": workflow_run_id,
                                "timeout_seconds": timeout_seconds,
                                "timeout_phase": "runtime_lifecycle_lock",
                            },
                        )
                    lifecycle_lock_acquired = lifecycle_lock.acquire(
                        timeout=max(0.001, min(0.1, remaining_seconds))
                    )

            with self._lock:
                handle = self._select_handle(workflow_runtime_id, entry_key)
            if handle and target_worker_id is not None and target_worker_id != handle.worker_instance_id:
                raise ResourceConflictError("排队期间执行组已重新启动")
            if handle is None or handle.expected_shutdown or not handle.process.is_alive():
                raise ServiceConfigurationError(
                    "workflow runtime worker 当前未运行",
                    details={"workflow_runtime_id": workflow_runtime_id},
                )
            self._validate_handle_identity(
                handle,
                workflow_app_runtime=workflow_app_runtime,
                expected_revision_id=expected_revision_id,
                expected_generation=expected_generation,
                expected_snapshot_fingerprint=expected_snapshot_fingerprint,
            )

            # 异步调用可以等本组的令牌，但不能一直占用整实例生命周期锁。
            lifecycle_lock.release()
            lifecycle_lock_acquired = False
            if acquisition_mode == "reject":
                request_lock_acquired = handle.request_lock.acquire(blocking=False)
                if not request_lock_acquired:
                    raise WorkflowRuntimeBusyError(
                        details={
                            "workflow_runtime_id": workflow_runtime_id,
                            "workflow_run_id": workflow_run_id,
                            "busy_phase": "execution",
                        }
                    )
            else:
                while not request_lock_acquired:
                    self._raise_if_execution_cancelled(
                        cancel_event,
                        workflow_runtime_id=workflow_runtime_id,
                        workflow_run_id=workflow_run_id,
                    )
                    if not handle.process.is_alive():
                        self._terminate_failed_handle(
                            workflow_runtime_id=workflow_runtime_id,
                            handle=handle,
                        )
                        raise ServiceConfigurationError(
                            "workflow runtime worker 当前未运行",
                            details={"workflow_runtime_id": workflow_runtime_id},
                        )
                    remaining_seconds = deadline - monotonic()
                    if remaining_seconds <= 0:
                        raise OperationTimeoutError(
                            "等待 workflow runtime worker 可用执行槽位超时",
                            details={
                                "workflow_runtime_id": workflow_runtime_id,
                                "workflow_run_id": workflow_run_id,
                                "timeout_seconds": timeout_seconds,
                                "timeout_phase": "request_lock",
                            },
                        )
                    request_lock_acquired = handle.request_lock.acquire(
                        timeout=max(0.001, min(0.1, remaining_seconds))
                    )

            with self._lock:
                current_handle = self._select_handle(workflow_runtime_id, entry_key)
                if current_handle is handle and hasattr(self, "readiness") and getattr(handle, "dependencies", None):
                    self.readiness.require(handle, entry_key, self._observation(workflow_runtime_id))
                if self._stopping.is_set():
                    raise InvalidRequestError("Workflow manager 已停止接入，禁止分配执行 token")
                if current_handle is not handle or handle.expected_shutdown:
                    raise ResourceConflictError(
                        "WorkflowAppRuntime worker 已在调用前切换版本",
                        details={"workflow_runtime_id": workflow_runtime_id},
                    )
                self._validate_handle_identity(
                    handle,
                    workflow_app_runtime=workflow_app_runtime,
                    expected_revision_id=expected_revision_id,
                    expected_generation=expected_generation,
                    expected_snapshot_fingerprint=expected_snapshot_fingerprint,
                )
                token = WorkflowRuntimeExecutionToken(
                    token_id=f"workflow-runtime-token-{uuid4().hex}",
                    workflow_runtime_id=workflow_runtime_id,
                    workflow_run_id=workflow_run_id,
                    workflow_runtime_revision_id=(
                        handle.workflow_runtime_revision_id or ""
                    ),
                    runtime_generation=handle.runtime_generation,
                    snapshot_fingerprint=(handle.expected_snapshot_fingerprint or ""),
                    worker_instance_id=handle.worker_instance_id or "",
                    acquisition_mode=acquisition_mode,
                    acquired_at_monotonic=monotonic(),
                    wait_ms=_elapsed_ms(wait_started_at),
                    _handle=handle,
                )
                dependencies = getattr(handle, "dependencies", None) or {}
                devices = dependencies.get("invoke" if entry_key == "trigger" else entry_key, {}).get("devices")
                if devices:
                    self.project_runtime.reserve(handle.worker_instance_id, token.token_id, devices)
                handle.active_execution_token_id = token.token_id
                handle.active_execution_run_id = workflow_run_id
                execution_tokens = getattr(self, "_execution_tokens", None)
                if execution_tokens is None:
                    execution_tokens = {}
                    self._execution_tokens = execution_tokens
                token_ids_by_runtime = getattr(
                    self, "_execution_token_ids_by_runtime", None
                )
                if token_ids_by_runtime is None:
                    token_ids_by_runtime = {}
                    self._execution_token_ids_by_runtime = token_ids_by_runtime
                execution_tokens[token.token_id] = token
                token_ids_by_runtime.setdefault(workflow_runtime_id, set()).add(
                    token.token_id
                )
            request_lock_acquired = False
            return token
        finally:
            if request_lock_acquired and handle is not None:
                handle.request_lock.release()
            if lifecycle_lock_acquired:
                lifecycle_lock.release()

    def release_execution_token(
        self,
        token: WorkflowRuntimeExecutionToken,
    ) -> bool:
        """按 token identity 幂等释放；旧 handle token 不能影响新代执行权。"""

        handle = token._handle
        with self._lock:
            execution_tokens = getattr(self, "_execution_tokens", {})
            registered = execution_tokens.get(token.token_id)
            if registered is not token:
                return False
            if handle.active_execution_token_id != token.token_id:
                return False
            if getattr(self, "project_runtime", None) is not None:
                self.project_runtime.release(token.token_id)
            execution_tokens.pop(token.token_id, None)
            token_ids_by_runtime = getattr(self, "_execution_token_ids_by_runtime", {})
            runtime_token_ids = token_ids_by_runtime.get(token.workflow_runtime_id)
            if runtime_token_ids is not None:
                runtime_token_ids.discard(token.token_id)
                if not runtime_token_ids:
                    token_ids_by_runtime.pop(token.workflow_runtime_id, None)
            handle.active_execution_token_id = None
            handle.active_execution_run_id = None
        handle.request_lock.release()
        return True

    def list_execution_token_run_ids(
        self,
        workflow_runtime_id: str,
    ) -> tuple[str, ...]:
        """返回当前真实 execution token 对应的 Run id。"""

        with self._lock:
            execution_tokens = getattr(self, "_execution_tokens", {})
            token_ids = getattr(self, "_execution_token_ids_by_runtime", {}).get(
                workflow_runtime_id,
                (),
            )
            return tuple(
                sorted(
                    execution_tokens[token_id].workflow_run_id
                    for token_id in token_ids
                    if token_id in execution_tokens
                )
            )

    def _require_execution_token(
        self,
        token: WorkflowRuntimeExecutionToken,
        *,
        workflow_app_runtime: WorkflowAppRuntime,
        workflow_run_id: str,
    ) -> None:
        """校验调用方提供的 token 仍是当前 handle 的唯一执行权。"""

        with self._lock:
            registered = getattr(self, "_execution_tokens", {}).get(token.token_id)
            if (
                registered is not token
                or not self._current(token.workflow_runtime_id, token._handle)
                or token._handle.expected_shutdown
                or token._handle.active_execution_token_id != token.token_id
                or token.workflow_runtime_id != workflow_app_runtime.workflow_runtime_id
                or token.workflow_run_id != workflow_run_id
            ):
                raise ResourceConflictError(
                    "Workflow Runtime execution token 已失效",
                    details={
                        "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                        "workflow_run_id": workflow_run_id,
                        "token_id": token.token_id,
                    },
                )

    @staticmethod
    def _raise_if_execution_cancelled(
        cancel_event: Event | None,
        *,
        workflow_runtime_id: str,
        workflow_run_id: str,
    ) -> None:
        """在等待 execution token 时统一处理取消。"""

        if cancel_event is not None and cancel_event.is_set():
            raise OperationCancelledError(
                "workflow run 已取消",
                details={
                    "workflow_runtime_id": workflow_runtime_id,
                    "workflow_run_id": workflow_run_id,
                },
            )

    @staticmethod
    def _validate_handle_identity(
        handle: _WorkflowRuntimeProcessHandle,
        *,
        workflow_app_runtime: WorkflowAppRuntime,
        expected_revision_id: str | None,
        expected_generation: int | None,
        expected_snapshot_fingerprint: str | None,
    ) -> None:
        """拒绝把固定来源的请求发送到另一 revision 的 worker。"""

        revision_id = expected_revision_id or workflow_app_runtime.active_revision_id
        generation = (
            workflow_app_runtime.revision_generation
            if expected_generation is None
            else expected_generation
        )
        fingerprint = (
            expected_snapshot_fingerprint
            or workflow_app_runtime.loaded_snapshot_fingerprint
        )
        worker_instance_id = workflow_app_runtime.worker_instance_id
        if (
            revision_id is None
            or handle.workflow_runtime_revision_id != revision_id
            or handle.runtime_generation != generation
            or fingerprint is None
            or handle.expected_snapshot_fingerprint != fingerprint
            or not worker_instance_id
            or (handle.logical_instance_id or handle.worker_instance_id) != worker_instance_id
        ):
            raise ResourceConflictError(
                "WorkflowAppRuntime worker 身份与请求固定来源不一致",
                details={
                    "workflow_runtime_id": workflow_app_runtime.workflow_runtime_id,
                    "expected_revision_id": revision_id,
                    "actual_revision_id": handle.workflow_runtime_revision_id,
                    "expected_generation": generation,
                    "actual_generation": handle.runtime_generation,
                    "expected_snapshot_fingerprint": fingerprint,
                    "actual_snapshot_fingerprint": (
                        handle.expected_snapshot_fingerprint
                    ),
                    "expected_worker_instance_id": worker_instance_id,
                    "actual_worker_instance_id": handle.worker_instance_id,
                },
            )

    @staticmethod
    def _validate_worker_response_identity(
        message: dict[str, object],
        handle: _WorkflowRuntimeProcessHandle,
    ) -> None:
        """确认响应来自本次接管的 worker epoch 和固定 revision。"""

        response_revision_id = message.get("workflow_runtime_revision_id")
        response_generation = message.get("runtime_generation")
        response_fingerprint = message.get("snapshot_fingerprint")
        response_instance_id = message.get("worker_instance_id")
        if (
            handle.expected_snapshot_fingerprint is None
            and response_revision_id == handle.workflow_runtime_revision_id
            and response_generation == handle.runtime_generation
            and response_instance_id == handle.worker_instance_id
            and isinstance(response_fingerprint, str)
            and response_fingerprint
        ):
            # 未显式提供预期指纹的内部兼容调用，只允许同一 revision/generation/
            # worker epoch 的首条消息固定一次，后续消息仍执行严格相等校验。
            handle.expected_snapshot_fingerprint = response_fingerprint
        if (
            (handle.routes is not None and message.get("group_id") != handle.group_id)
            or response_revision_id != handle.workflow_runtime_revision_id
            or response_generation != handle.runtime_generation
            or response_fingerprint != handle.expected_snapshot_fingerprint
            or response_instance_id != handle.worker_instance_id
        ):
            raise ServiceConfigurationError(
                "workflow runtime worker 响应身份不匹配",
                details={
                    "expected_revision_id": handle.workflow_runtime_revision_id,
                    "actual_revision_id": response_revision_id,
                    "expected_generation": handle.runtime_generation,
                    "actual_generation": response_generation,
                    "expected_worker_instance_id": handle.worker_instance_id,
                    "actual_worker_instance_id": response_instance_id,
                },
            )

    def _snapshot_has_model_loaders(self, template_snapshot_object_key: str) -> bool:
        """快速判断固定 snapshot 是否包含 Load Checkpoint 节点。"""

        try:
            payload = self.dataset_storage.read_json(template_snapshot_object_key)
        except Exception:
            return False
        return self._template_has_model_loaders(payload)

    @staticmethod
    def _template_has_model_loaders(payload):
        """启动判定和项目资源共用同一次读取的固定模板。"""
        nodes = payload.get("nodes") if isinstance(payload, dict) else None
        if not isinstance(nodes, list):
            return False
        return any(
            isinstance(node, dict)
            and node.get("enabled", True) is not False
            and str(node.get("node_type_id") or "").endswith(".load-checkpoint")
            for node in nodes
        )

    def _resolve_local_buffer_broker_event_channel(
        self,
    ) -> LocalBufferBrokerEventChannel | None:
        """读取当前 broker 事件通道。"""

        if self.local_buffer_broker_event_channel_provider is None:
            return None
        return self.local_buffer_broker_event_channel_provider()

    def _build_published_inference_gateway_channel(
        self,
    ) -> PublishedInferenceGatewayEventChannel | None:
        """为一个 runtime worker 创建 PublishedInferenceGateway 事件通道。"""

        if self.published_inference_gateway is None:
            return None
        from backend.service.application.deployments import (
            PublishedInferenceGatewayEventChannel,
        )

        return PublishedInferenceGatewayEventChannel(
            request_queue=self._context.Queue(),
            response_queue=self._context.Queue(),
            request_timeout_seconds=self.settings.deployment_process_supervisor.request_timeout_seconds,
        )

    def _build_published_inference_gateway_dispatcher(
        self,
        channel: PublishedInferenceGatewayEventChannel | None,
        *, project_id: str,
    ) -> PublishedInferenceGatewayDispatcher | None:
        """为一个 runtime worker 创建父进程 gateway dispatcher。"""

        if channel is None or self.published_inference_gateway is None:
            return None
        from backend.service.application.deployments import (
            PublishedInferenceGatewayDispatcher,
        )

        return PublishedInferenceGatewayDispatcher(
            channel=channel, gateway=self.published_inference_gateway, deployment_project_id=project_id
        )


def _elapsed_ms(started_at: float) -> float:
    """把 monotonic 起点转换为毫秒耗时。"""

    return round((perf_counter() - started_at) * 1000.0, 3)
