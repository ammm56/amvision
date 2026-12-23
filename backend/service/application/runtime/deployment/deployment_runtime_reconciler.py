"""Deployment runtime 持久化期望状态协调器。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event, Lock, Thread, current_thread
from time import monotonic
from typing import Protocol
from uuid import uuid4

from backend.service.application.deployments.deployment_instance_service import (
    SqlAlchemyDeploymentInstanceService,
)
from backend.service.application.errors import (
    InvalidRequestError,
    OperationTimeoutError,
)
from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from backend.service.application.runtime.deployment.deployment_runtime_state_service import (
    DeploymentRuntimeStateService,
)
from backend.service.application.runtime.device_capabilities import (
    NvidiaDeviceUnavailableError,
)
from backend.service.application.runtime.support.safe_counter import (
    JSON_SAFE_INTEGER_MAX,
    normalize_safe_counter_value,
)
from backend.service.domain.deployments.deployment_runtime_state import (
    DeploymentRuntimeMode,
    DeploymentRuntimeState,
)
from backend.service.infrastructure.persistence.startup_policy import is_required
from backend.service.settings import BackendServiceDeploymentRuntimeReconcilerConfig

LOGGER = logging.getLogger(__name__)


class AsyncInferenceGatewayRegistry(Protocol):
    """描述协调器需要的 async gateway registry 最小接口。"""

    def ensure_dispatcher_for_deployment(self, deployment_instance_id: str) -> object:
        """确保 deployment 的 dispatcher 已启动。"""

        ...

    def stop_dispatcher_for_deployment(self, deployment_instance_id: str) -> None:
        """停止 deployment 的 dispatcher。"""

        ...


@dataclass(frozen=True)
class DeploymentRuntimeBinding:
    """描述一个 task type 与 sync/async 运行组件的绑定。"""

    deployment_service: SqlAlchemyDeploymentInstanceService
    sync_supervisor: DeploymentProcessSupervisor
    async_supervisor: DeploymentProcessSupervisor
    async_gateway_registry: AsyncInferenceGatewayRegistry

    def get_supervisor(
        self, runtime_mode: DeploymentRuntimeMode
    ) -> DeploymentProcessSupervisor:
        """按 runtime mode 返回 supervisor。"""

        return self.sync_supervisor if runtime_mode == "sync" else self.async_supervisor


class DeploymentRuntimeReconciler:
    """把数据库 desired state 持续收敛为实际 deployment 子进程状态。"""

    def __init__(
        self,
        *,
        state_service: DeploymentRuntimeStateService,
        lookup_service: SqlAlchemyDeploymentInstanceService,
        bindings_by_task_type: dict[str, DeploymentRuntimeBinding],
        settings: BackendServiceDeploymentRuntimeReconcilerConfig,
        startup_plan: Callable | None = None,
        startup_buffers_root=None,
        controller_id: str | None = None,
        dependency_readiness_provider: Callable[[], dict[str, object]] | None = None,
    ) -> None:
        """绑定状态服务、deployment 服务、运行组件、依赖探测和协调参数。"""

        self.state_service = state_service
        self.lookup_service = lookup_service
        self.bindings_by_task_type = dict(bindings_by_task_type)
        self.settings = settings
        self.startup_plan = startup_plan
        self._startup_buffers_root = startup_buffers_root
        self._deferred = False
        self.controller_id = controller_id or f"deployment-controller-{uuid4().hex}"
        self.dependency_readiness_provider = dependency_readiness_provider
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._lifecycle_lock = Lock()
        self._round_lock = Lock()
        self._stop_pending = False
        self._readiness_lock = Lock()
        self._dependency_snapshot: dict[str, object] = {
            "ready": dependency_readiness_provider is None,
            "error": None,
        }
        self._initial_reconcile_completed = False
        self._desired_running_count = 0
        self._startup_ready_channels: set[tuple[str, str, int]] = set()
        self._reconcile_ready_count = 0
        self._last_round_failure_count = 0
        self._last_round_not_ready_count = 0
        self._lease_clock_error: str | None = None
        self._recovery_in_progress = False
        self._supervisor_counter_lock = Lock()
        # 只复用按任务类型选出的监督器，不缓存模型、配置或就绪结论。
        self._recent_bindings: dict[
            tuple[str, DeploymentRuntimeMode, int], tuple[DeploymentRuntimeBinding, float]
        ] = {}
        self._supervisor_restart_counters: dict[
            tuple[str, DeploymentRuntimeMode, int],
            tuple[int, int],
        ] = {}

    @property
    def is_running(self) -> bool:
        """返回协调线程是否存活。"""

        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        """启动协调线程；线程启动后立即执行第一轮恢复。"""

        if not self.settings.enabled:
            dependency_snapshot = self._read_dependency_snapshot()
            with self._readiness_lock:
                self._dependency_snapshot = dependency_snapshot
                self._initial_reconcile_completed = True
                self._desired_running_count = 0
                self._reconcile_ready_count = 0
                self._last_round_failure_count = 0
                self._last_round_not_ready_count = 0
                self._recovery_in_progress = False
            return
        with self._lifecycle_lock:
            if self._stop_pending or (self._thread is not None and self._stop_event.is_set()):
                raise InvalidRequestError("Deployment 协调器停止尚未确认，禁止恢复")
            if self.is_running:
                return
            self._stop_event.clear()
            with self._readiness_lock:
                self._initial_reconcile_completed = False
                self._reconcile_ready_count = 0
                self._recovery_in_progress = False
            self._thread = Thread(
                target=self._run_loop,
                name="deployment-runtime-reconciler",
                daemon=True,
            )
            try:
                self._thread.start()
            except BaseException:
                self._thread = None
                self._stop_event.set()
                self._stop_pending = True
                raise

    def stop(self) -> None:
        """停止协调线程，不改变持久化 desired state。"""

        with self._lifecycle_lock:
            self._stop_pending = True
            self._stop_event.set()
            thread = self._thread
        if thread is not None:
            if thread is current_thread():
                raise OperationTimeoutError("Deployment 协调线程不能确认自身退出")
            thread.join(
                timeout=max(1.0, self.settings.reconcile_interval_seconds * 2)
            )
            if thread.is_alive():
                raise OperationTimeoutError("Deployment 协调尚未结束，保留运行时和数据库资源")
        with self._lifecycle_lock:
            if not self._round_lock.acquire(blocking=False):
                raise OperationTimeoutError("Deployment 恢复仍在执行，保留运行时和数据库资源")
            self._round_lock.release()
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None
                self._stop_pending = False

    def reconcile_once(self) -> None:
        """执行一轮协调；单条 deployment 失败不会阻断其余恢复。"""

        with self._round_lock:
            self._reconcile_once()

    def release_controller_leases(self) -> None:
        """仅供 daemon 在协调线程和模型进程全部退出后调用。"""
        if self.is_running or not self._stop_event.is_set():
            raise InvalidRequestError("部署协调器尚未停止，不能释放租约")
        self.state_service.release_controller_leases(self.controller_id)

    def _reconcile_once(self) -> None:
        """持有轮次锁读取期望状态；首轮恢复结束前不发布就绪。"""

        if self._stop_event.is_set():
            return
        dependency_snapshot = self._read_dependency_snapshot()
        if self._stop_event.is_set():
            return
        with self._readiness_lock:
            self._lease_clock_error = None
        if dependency_snapshot.get("ready") is not True:
            with self._readiness_lock:
                self._dependency_snapshot = dependency_snapshot
                self._initial_reconcile_completed = False
                self._desired_running_count = 0
                self._reconcile_ready_count = 0
                self._last_round_failure_count = 0
                self._last_round_not_ready_count = 0
                self._recovery_in_progress = False
            return
        desired_states = self.state_service.list_desired_running_states()
        existing_ids = self.state_service.list_existing_deployment_ids()
        for binding in self.bindings_by_task_type.values():
            for supervisor in (binding.sync_supervisor, binding.async_supervisor):
                prune = getattr(supervisor, "prune_deleted_deployments", None)
                if callable(prune):
                    prune(existing_ids)
        self._prune_supervisor_restart_counters(desired_states)
        with self._readiness_lock:
            initial_recovery = not self._initial_reconcile_completed
            # 先发布已确认的依赖和目标数量，不能在模型预热期间保留默认依赖状态。
            self._dependency_snapshot = dependency_snapshot
            self._desired_running_count = len(desired_states)
            if initial_recovery:
                # 首轮可能分批跨过多个续租周期，只保留同一通道、同一代的成功结果。
                if not self._deferred:
                    self._startup_ready_channels.clear()
                self._startup_ready_channels.intersection_update(
                    (state.deployment_instance_id, state.runtime_mode, state.generation)
                    for state in desired_states
                )
                self._reconcile_ready_count = len(self._startup_ready_channels)
        self._deferred = False
        scheduled = self._startup_order(desired_states) if initial_recovery and self.startup_plan else desired_states
        failure_count, not_ready_count = self._reconcile_states(
            scheduled,
            parallelism=self._startup_parallelism() if initial_recovery else 1,
        )
        if self._stop_event.is_set():
            return
        with self._readiness_lock:
            self._dependency_snapshot = dependency_snapshot
            self._initial_reconcile_completed = not self._deferred
            self._last_round_failure_count = failure_count
            self._last_round_not_ready_count = not_ready_count
            self._reconcile_ready_count = sum(
                state.desired_state == "running" for state in scheduled
            ) - failure_count - not_ready_count
            self._recovery_in_progress = False

    def _startup_parallelism(self) -> int:
        """扩展并行仅适用于有足够 CPU 和可用内存的机器。"""
        from backend.service.settings import startup_parallelism_limit

        return startup_parallelism_limit(self.settings.startup_parallelism)

    def _startup_order(self, states: tuple[DeploymentRuntimeState, ...]) -> tuple[DeploymentRuntimeState, ...]:
        """优先处理启用入口，并把无关的 CPU 和 GPU 工作交错送入有界线程池。"""
        targets = {(s.deployment_instance_id, s.runtime_mode): s for s in states}
        priority = set()
        views = {}
        try:
            plans = self.startup_plan()
        except Exception:
            LOGGER.exception("无法读取触发依赖清单，仅执行持久化部署恢复")
            return states
        for plan in plans:
            for key, auto in (plan.channels or {}).items():
                deployment_id, mode = key
                try:
                    view = self.lookup_service.get_deployment_instance(deployment_id)
                    if view.project_id != plan.project_id:
                        continue
                    views[deployment_id] = view
                    if getattr(plan, "required", True) and (
                        getattr(plan, "priority", None) is None or key in plan.priority
                    ):
                        priority.add(key)
                    if auto and key not in targets and deployment_id not in self.settings.manual_deployments:
                        state = self.state_service.get_runtime_state(
                            deployment_instance_id=deployment_id, runtime_mode=mode,
                        )
                        if state.desired_state == "stopped":
                            targets[key] = state
                except Exception:
                    LOGGER.exception("触发依赖不可用，跳过预热 %s", key)

        groups = {0: ([], []), 1: ([], []), 2: ([], [])}
        for key, state in targets.items():
            try:
                view = views.get(key[0]) or self.lookup_service.get_deployment_instance(key[0])
                views[key[0]] = view
                gpu = view.device_name.lower().startswith(("gpu", "cuda")) or view.runtime_backend == "tensorrt"
            except Exception:  # noqa: BLE001 - 排序失败不能跳过原有的恢复和诊断
                gpu = False  # 原协调路径负责上报缺失的持久化部署。
            # 先处理产线实例引用的通道，再恢复独立的必需部署，最后处理后台资源。
            required = is_required(getattr(views.get(key[0]), "metadata", None))
            level = 0 if key in priority else 1 if required else 2
            groups[level][int(gpu)].append(state)
        # 暂缓的通道仍计入目标总数。继续正常巡检和续租，不占用恢复线程等待页面。
        if any(groups[2]) and self._background_blocked():
            self._deferred = True
            del groups[2]
        ordered = []
        for cpu, gpu in groups.values():
            # 长耗时部署优先，避免所有重模型集中在最后一批。
            cpu.sort(key=lambda item: getattr(views.get(item.deployment_instance_id), "runtime_backend", "") == "openvino")
            for index in range(max(len(cpu), len(gpu))):
                for queue in (cpu, gpu):
                    if index < len(queue):
                        ordered.append(queue[index])
        return tuple(ordered)

    def _background_blocked(self) -> bool:
        """查询当前服务实例的启动锁，不读取上次启动的持久化健康状态。"""
        from backend.service.infrastructure.ipc.startup_gate import background_blocked

        return self._startup_buffers_root is not None and background_blocked(self._startup_buffers_root)

    def _prepare_temporary(self, state: DeploymentRuntimeState) -> None:
        """节点授权的预热只属于当前 daemon，不修改持久化启动意图或抢占租约。"""
        key = state.deployment_instance_id
        mode = state.runtime_mode
        self.state_service.validate_recovery_device(key)
        view = self.lookup_service.get_deployment_instance(key)
        binding = self.bindings_by_task_type[view.task_type]
        config = binding.deployment_service.resolve_process_config(key)
        supervisor = binding.get_supervisor(mode)

        def unchanged() -> bool:
            current = self.state_service.get_runtime_state(deployment_instance_id=key, runtime_mode=mode)
            return current.generation == state.generation and current.desired_state == "stopped"

        if self._stop_event.is_set() or not unchanged():
            return
        supervisor.start_deployment(config)
        if mode == "async":
            binding.async_gateway_registry.ensure_dispatcher_for_deployment(key)
        # 排队或加载期间若有显式停止指令，不能让临时进程重新接管。
        latest = self.state_service.get_runtime_state(deployment_instance_id=key, runtime_mode=mode)
        if latest.generation != state.generation and latest.desired_state == "stopped":
            if mode == "async":
                binding.async_gateway_registry.stop_dispatcher_for_deployment(key)
            supervisor.stop_deployment(config)

    def _reconcile_states(
        self,
        states: tuple[DeploymentRuntimeState, ...],
        *,
        parallelism: int,
    ) -> tuple[int, int]:
        """首轮最多保留指定数量的在途恢复；停止后不领取剩余部署。"""

        failures = 0
        not_ready = 0
        if parallelism <= 1 or len(states) <= 1:
            for state in states:
                if self._stop_event.is_set():
                    break
                failed, pending = self._reconcile_one(state)
                failures += failed
                not_ready += pending
            return failures, not_ready

        remaining = iter(states)
        with ThreadPoolExecutor(
            max_workers=parallelism, thread_name_prefix="deployment-startup-recovery",
        ) as executor:
            active = set()

            def fill_available() -> None:
                """仅按空闲配额提交工作，避免把未领取的部署积压到线程池。"""

                while len(active) < parallelism and not self._stop_event.is_set():
                    state = next(remaining, None)
                    if state is None:
                        break
                    active.add(executor.submit(self._reconcile_one, state))

            fill_available()
            while active:
                completed, active = wait(active, return_when=FIRST_COMPLETED)
                for future in completed:
                    failed, pending = future.result()
                    failures += failed
                    not_ready += pending
                fill_available()
        return failures, not_ready

    def _reconcile_one(self, state: DeploymentRuntimeState) -> tuple[int, int]:
        """隔离单项失败并汇总结果，数据库失败仍由外层轮次报告。"""

        if self._stop_event.is_set():
            return 0, 1
        if state.desired_state == "stopped":
            try:
                self._prepare_temporary(state)
            except Exception:
                LOGGER.exception("触发依赖预热失败 %s，相关入口保持关闭", state.deployment_instance_id)
            return 0, 0
        try:
            ready = self._reconcile_running_state(state)
        except Exception as error:  # noqa: BLE001 - 协调循环必须隔离单项失败
            self._record_reconcile_failure(state, error)
            self._record_startup_channel(state, False)
            return 1, 0
        self._record_startup_channel(state, ready)
        return 0, int(not ready)

    def _record_startup_channel(self, state: DeploymentRuntimeState, ready: bool) -> None:
        """等待后台恢复时重复巡检不清零、不重复计数，失败即时撤回。"""
        with self._readiness_lock:
            if not self._initial_reconcile_completed:
                key = (state.deployment_instance_id, state.runtime_mode, state.generation)
                if ready:
                    self._startup_ready_channels.add(key)
                else:
                    self._startup_ready_channels.discard(key)
                self._reconcile_ready_count = len(self._startup_ready_channels)

    def readiness_snapshot(self) -> dict[str, object]:
        """返回 daemon probe 使用的依赖与首轮恢复就绪状态。"""

        with self._readiness_lock:
            dependency_snapshot = dict(self._dependency_snapshot)
            initial_reconcile_completed = self._initial_reconcile_completed
            desired_running_count = self._desired_running_count
            ready_count = self._reconcile_ready_count
            failure_count = self._last_round_failure_count
            not_ready_count = self._last_round_not_ready_count
            recovery_in_progress = self._recovery_in_progress
            lease_clock_error = self._lease_clock_error
        dependency_ready = dependency_snapshot.get("ready") is True
        return {
            "ready": (
                not self._stop_event.is_set()
                and dependency_ready
                and initial_reconcile_completed
                and failure_count == 0
                and not_ready_count == 0
                and not recovery_in_progress
            ),
            "local_buffer": dependency_snapshot,
            "initial_reconcile_completed": initial_reconcile_completed,
            "desired_running_count": desired_running_count,
            "reconcile_ready_count": ready_count,
            "reconcile_failure_count": failure_count,
            "reconcile_not_ready_count": not_ready_count,
            "recovery_in_progress": recovery_in_progress,
            **({"lease_clock_error": lease_clock_error} if lease_clock_error else {}),
        }

    def _read_dependency_snapshot(self) -> dict[str, object]:
        """执行可选依赖探测，并把异常收束为未就绪状态。"""

        provider = self.dependency_readiness_provider
        if provider is None:
            return {"ready": True, "error": None}
        try:
            snapshot = provider()
        except Exception as error:  # noqa: BLE001 - 依赖故障不得终止协调线程
            return {
                "ready": False,
                "error": str(error) or type(error).__name__,
            }
        if not isinstance(snapshot, dict):
            return {"ready": False, "error": "依赖探测未返回结构化状态"}
        return dict(snapshot)

    def _run_loop(self) -> None:
        """持续执行协调并隔离数据库临时故障。"""

        while not self._stop_event.is_set():
            try:
                self.reconcile_once()
            except Exception:
                LOGGER.exception("deployment runtime 协调循环发生异常，将继续重试")
            if not self._deferred:
                self._stop_event.wait(self.settings.reconcile_interval_seconds)
                continue
            # 开放后立即继续；到达正常巡检周期则先给必需通道续租。
            deadline = monotonic() + self.settings.reconcile_interval_seconds
            while monotonic() < deadline and not self._stop_event.wait(0.1):
                try:
                    if not self._background_blocked():
                        break
                except OSError:
                    # 下一次完整协调会重新核对并报告异常，不因锁文件暂不可读丢失巡检线程。
                    self._stop_event.wait(max(0, deadline - monotonic()))
                    break

    def _heartbeat_if_unchanged(self, state: DeploymentRuntimeState) -> bool:
        """逐轮核对 PID 和重启计数，稳定通道只做一次有条件的心跳写入。"""
        key = (state.deployment_instance_id, state.runtime_mode, state.generation)
        with self._supervisor_counter_lock:
            cached = self._recent_bindings.get(key)
            counter = self._supervisor_restart_counters.get(key)
        if (
            cached is None or monotonic() >= cached[1] or not state.process_id
            or state.observed_state != "running" or state.controller_owner_id != self.controller_id
            or state.last_error_code or state.last_error_message or state.consecutive_failure_count
        ):
            return False
        binding = cached[0]
        supervisor = binding.get_supervisor(state.runtime_mode)
        current = supervisor.registered_status(state.deployment_instance_id)
        if (
            current is None or current.process_state != "running" or current.process_id != state.process_id
            or _read_supervisor_restart_counter(current) != counter
        ):
            return False
        if not self.state_service.try_heartbeat(
            state, owner_id=self.controller_id, lease_seconds=self.settings.controller_lease_seconds
        ):
            return False
        if state.runtime_mode == "async":
            binding.async_gateway_registry.ensure_dispatcher_for_deployment(state.deployment_instance_id)
        return True

    def _reconcile_running_state(self, state: DeploymentRuntimeState) -> bool:
        """恢复或续租一条 desired=running 状态，并返回本轮是否已就绪。"""

        counter_key = (state.deployment_instance_id, state.runtime_mode, state.generation)
        with self._supervisor_counter_lock:
            first_claim = counter_key not in self._supervisor_restart_counters
        in_backoff = _is_future_timestamp(state.next_restart_at)
        if in_backoff and not first_claim:
            return False
        if not first_claim and self._heartbeat_if_unchanged(state):
            return True
        if not self.state_service.try_claim(
            state=state,
            owner_id=self.controller_id,
            lease_seconds=self.settings.controller_lease_seconds,
        ):
            # 跨机复制数据库或时钟回拨后，旧租约的写入时间可能晚于本机时间。
            # 只报告异常，不抢占其他控制器仍持有的租约。
            if (
                state.controller_owner_id
                and state.controller_owner_id != self.controller_id
                and _is_future_timestamp(state.updated_at, margin_seconds=120)
                and _is_future_timestamp(state.controller_lease_expires_at, margin_seconds=120)
            ):
                with self._readiness_lock:
                    self._lease_clock_error = (
                        f"部署租约写入时间 {state.updated_at} 晚于本机时间 "
                        f"{datetime.now(UTC).isoformat()}（UTC），租约到期时间 "
                        f"{state.controller_lease_expires_at}。请核对系统日期、时间和时区后重试。"
                    )
            return False

        current = self.state_service.get_runtime_state(
            deployment_instance_id=state.deployment_instance_id,
            runtime_mode=state.runtime_mode,
        )
        if current.generation != state.generation or current.desired_state != "running":
            return True

        # 先核对持久化的设备绑定，避免解析不可用的引擎或等待旧机器的退避周期。
        if first_claim:
            try:
                self.state_service.validate_recovery_device(state.deployment_instance_id)
            except NvidiaDeviceUnavailableError as error:
                if self._stop_event.is_set():
                    return False
                if not self.state_service.stop_for_missing_device(
                    current, owner_id=self.controller_id, message=error.message
                ):
                    return False
                with self._readiness_lock:
                    self._desired_running_count -= 1
                LOGGER.warning(
                    "已停止缺少 NVIDIA 设备的部署 id=%s mode=%s",
                    state.deployment_instance_id, state.runtime_mode,
                )
                return True
        if in_backoff:
            return False
        view = self.lookup_service.get_deployment_instance(state.deployment_instance_id)
        binding = self.bindings_by_task_type.get(view.task_type)
        if binding is None:
            raise RuntimeError(f"未注册 deployment task type: {view.task_type}")
        process_config = binding.deployment_service.resolve_process_config(
            state.deployment_instance_id
        )
        supervisor = binding.get_supervisor(state.runtime_mode)
        status = supervisor.get_status(process_config)
        restart_delta = self._consume_supervisor_restart_delta(
            key=counter_key,
            process_status=status,
        )
        observed_restart_count = min(
            JSON_SAFE_INTEGER_MAX,
            current.restart_count + restart_delta,
        )
        if status.process_state != "running":
            if self._stop_event.is_set():
                return False
            # start_deployment 会同步完成所有实例预热。开始该阻塞操作前必须立即
            # 撤销 daemon readiness，不能在数秒预热窗口继续发布上一轮 ready。
            with self._readiness_lock:
                self._recovery_in_progress = True
            # 每次由持久化协调器重建缺失进程都属于一次恢复重启。
            # supervisor 的进程内计数在 daemon 重启后会归零，因此先在
            # 持久层累加，再由状态服务的单调合并保留历史值。
            recovery_restart_count = min(
                JSON_SAFE_INTEGER_MAX,
                observed_restart_count + 1,
            )
            observed = self.state_service.record_observed_state(
                deployment_instance_id=state.deployment_instance_id,
                runtime_mode=state.runtime_mode,
                generation=state.generation,
                observed_state="starting",
                process_id=None,
                restart_count=recovery_restart_count,
            )
            # 回写遇到并发停止或重启时会返回新一代状态，不能再启动旧配置。
            if self._stop_event.is_set():
                return False
            if observed.generation != state.generation or observed.desired_state != "running":
                return observed.desired_state == "stopped"
            status = supervisor.start_deployment(process_config)
            self._replace_supervisor_restart_counter(
                key=counter_key,
                process_status=status,
            )
            observed_restart_count = recovery_restart_count

        latest = self.state_service.get_runtime_state(
            deployment_instance_id=state.deployment_instance_id,
            runtime_mode=state.runtime_mode,
        )
        if self._stop_event.is_set():
            return False
        if latest.generation != state.generation or latest.desired_state != "running":
            supervisor.stop_deployment(process_config)
            if state.runtime_mode == "async":
                binding.async_gateway_registry.stop_dispatcher_for_deployment(
                    state.deployment_instance_id
                )
            return True
        if state.runtime_mode == "async":
            binding.async_gateway_registry.ensure_dispatcher_for_deployment(
                state.deployment_instance_id
            )
        self.state_service.record_process_status(
            deployment_instance_id=state.deployment_instance_id,
            runtime_mode=state.runtime_mode,
            generation=state.generation,
            process_status=status,
            restart_count=observed_restart_count,
        )
        if status.process_state == "running" and hasattr(supervisor, "registered_status"):
            # 仍周期性全量解析配置，以发现不改变通道代次的外部模型文件变化。
            with self._supervisor_counter_lock:
                self._recent_bindings[counter_key] = (binding, monotonic() + min(
                    10.0, self.settings.controller_lease_seconds / 2
                ))
        return status.process_state == "running"

    def _consume_supervisor_restart_delta(
        self,
        *,
        key: tuple[str, DeploymentRuntimeMode, int],
        process_status: object,
    ) -> int:
        """读取 supervisor 进程内计数增量，不把 daemon 重置误作累计值。"""

        current = _read_supervisor_restart_counter(process_status)
        with self._supervisor_counter_lock:
            previous = self._supervisor_restart_counters.get(key)
            self._supervisor_restart_counters[key] = current
        if previous is None:
            return 0
        previous_value = _safe_counter_absolute(previous)
        current_value = _safe_counter_absolute(current)
        if current_value < previous_value:
            return 0
        return current_value - previous_value

    def _replace_supervisor_restart_counter(
        self,
        *,
        key: tuple[str, DeploymentRuntimeMode, int],
        process_status: object,
    ) -> None:
        """在显式重建进程后建立新的 supervisor 计数基线。"""

        with self._supervisor_counter_lock:
            self._supervisor_restart_counters[key] = (
                _read_supervisor_restart_counter(process_status)
            )

    def _prune_supervisor_restart_counters(
        self,
        desired_states: tuple[DeploymentRuntimeState, ...],
    ) -> None:
        """移除已停止、删除或换代的计数基线，避免控制面长期增长。"""

        active_keys = {
            (state.deployment_instance_id, state.runtime_mode, state.generation)
            for state in desired_states
        }
        with self._supervisor_counter_lock:
            stale_keys = self._supervisor_restart_counters.keys() - active_keys
            for key in stale_keys:
                self._supervisor_restart_counters.pop(key, None)
                self._recent_bindings.pop(key, None)

    def _record_reconcile_failure(
        self,
        state: DeploymentRuntimeState,
        error: Exception,
    ) -> None:
        """记录启动失败和指数退避时间。"""

        current = self.state_service.get_runtime_state(
            deployment_instance_id=state.deployment_instance_id,
            runtime_mode=state.runtime_mode,
        )
        if current.generation != state.generation or current.desired_state != "running":
            return
        failure_count = current.consecutive_failure_count + 1
        delay = self._build_restart_delay(state, failure_count)
        # 成功重试会清空持久化 last_error，日志保留首次恢复失败的上下文。
        LOGGER.warning(
            "deployment 恢复失败 id=%s mode=%s generation=%s retry_seconds=%.3f: %s",
            state.deployment_instance_id,
            state.runtime_mode,
            state.generation,
            delay,
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        self.state_service.record_observed_state(
            deployment_instance_id=state.deployment_instance_id,
            runtime_mode=state.runtime_mode,
            generation=state.generation,
            observed_state="failed",
            process_id=None,
            restart_count=current.restart_count,
            last_error_code="deployment_reconcile_failed",
            last_error_message=str(error),
            next_restart_at=(datetime.now(UTC) + timedelta(seconds=delay)).isoformat(),
            consecutive_failure_count=failure_count,
        )

    def _build_restart_delay(
        self,
        state: DeploymentRuntimeState,
        failure_count: int,
    ) -> float:
        """构建有上限且带稳定抖动的指数退避秒数。"""

        maximum = self.settings.restart_backoff_max_seconds
        base = min(maximum, self.settings.restart_backoff_initial_seconds)
        remaining_doublings = max(0, failure_count - 1)
        # 达到上限后立即停止倍增，运行次数只与配置的退避范围相关，不与可能很大的失败计数相关。
        while remaining_doublings > 0 and base < maximum:
            base = min(maximum, base * 2.0)
            remaining_doublings -= 1
        digest = sha256(
            f"{state.deployment_instance_id}:{state.runtime_mode}".encode()
        ).digest()
        unit = int.from_bytes(digest[:8], "big") / float(2**64 - 1)
        jitter = (unit * 2.0 - 1.0) * self.settings.restart_backoff_jitter_ratio
        minimum = min(0.1, maximum)
        return min(maximum, max(minimum, base * (1.0 + jitter)))


def _is_future_timestamp(value: str | None, *, margin_seconds: float = 0) -> bool:
    """判断 ISO 8601 时间是否超出当前时间和允许偏差。"""

    if value is None:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed > datetime.now(UTC) + timedelta(seconds=margin_seconds)


def _read_supervisor_restart_counter(process_status: object) -> tuple[int, int]:
    """读取 supervisor 的 ``rollover_count/value`` 安全计数快照。"""

    return (
        normalize_safe_counter_value(
            getattr(process_status, "restart_count_rollover_count", 0)
        ),
        normalize_safe_counter_value(getattr(process_status, "restart_count", 0)),
    )


def _safe_counter_absolute(counter: tuple[int, int]) -> int:
    """把安全计数快照转换为仅供 Python 内部比较的绝对数。"""

    rollover_count, value = counter
    return rollover_count * JSON_SAFE_INTEGER_MAX + value
