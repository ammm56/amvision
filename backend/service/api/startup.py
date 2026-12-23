"""工作台与后台恢复的交接点，状态只属于本次服务进程。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from threading import Event, Thread
from time import monotonic

from backend.bootstrap.core import report_startup_phase


@dataclass
class StartupProgress:
    """记录本次启动的阶段和计数，不向客户端暴露节点或模型路径。"""

    enabled: bool = False
    observer: Thread | None = None
    finished: Event = field(default_factory=Event)
    completed: set[str] = field(default_factory=set)
    http_ready: Event = field(default_factory=Event)
    workspace: Event = field(default_factory=Event)
    stopping: Event = field(default_factory=Event)
    failed: bool = False
    admitted: Event = field(default_factory=Event)
    required_counts: tuple[int, int] = (0, 0)
    background: set[tuple[str, str]] = field(default_factory=set)

    _gate: object | None = field(default=None, repr=False)
    workflow_total: int = 0
    workflow_done: int = 0
    trigger_total: int = 0
    trigger_ready: int = 0
    trigger_failed: int = 0
    deployment_total: int = 0
    deployment_ready: int = 0
    daemon_ready: bool = False

    def hold_background(self, buffers_root) -> None:
        """在 Broker 发布前持锁。进程退出自动释放，不依赖机器时钟或遗留文件。"""
        from backend.service.infrastructure.ipc.startup_gate import hold_startup_gate

        if self.background:
            self._gate = hold_startup_gate(buffers_root)

    def release_background(self) -> None:
        """只有本轮拥有锁的服务能够放行独立推理进程。"""
        gate = self._gate
        if gate is not None:
            gate.release()
            self._gate = None

    def observe_required(self, resources: list[dict]) -> None:
        """工作台只开放一次。后续故障由实时状态接口持续报告。"""
        if self.admitted.is_set():
            return
        required = [item for item in resources if (item["kind"], item["id"]) not in self.background]
        ready = sum(item["ready"] is True for item in required)
        self.required_counts = ready, len(required)
        if (required and ready == len(required) and self.workspace.is_set()
                and not self.failed and not self.stopping.is_set()):
            self.admitted.set()
            self.release_background()

    def workflow_recovered(self, runtime_id: str) -> None:
        """管理器已收回本次恢复线程，后续还要核对实际进程。"""
        self.completed.add(runtime_id)
        self.workflow_done += 1

    def stop(self) -> None:
        """先禁止打开新入口，再收回依赖探测线程。"""
        self.stopping.set()
        self.release_background()
        if self.observer is not None:
            self.observer.join()

    def snapshot(self, phase: str) -> dict[str, object]:
        """仅取内存计数，页面刷新不访问数据库或控制队列。"""
        return {
            "format_id": "amvision.startup.v1",
            "phase": "failed" if self.failed else phase,
            "workspace_ready": (self.admitted.is_set() if self.enabled else self.workspace.is_set())
                               and not self.failed and phase in {"starting", "ready"},
            "required": {"ready": self.required_counts[0], "total": self.required_counts[1]},
            "workflows": {"completed": self.workflow_done, "total": self.workflow_total},
            "triggers": {"ready": self.trigger_ready, "failed": self.trigger_failed, "total": self.trigger_total},
            "deployments": {"ready": self.deployment_ready, "total": self.deployment_total},
            "daemon_ready": self.daemon_ready,
            "triggers_checked": self.trigger_ready + self.trigger_failed >= self.trigger_total,
        }

    async def run(self, initialize, on_complete) -> None:
        """在线程中执行原有的有序启动链，失败时关闭新业务接入。"""
        started = monotonic()
        try:
            await asyncio.to_thread(initialize)
            if not self.stopping.is_set():
                on_complete()
                report_startup_phase("backend-service.recovery-complete", started)
        except Exception:
            self.failed = True
            self.stopping.set()
            logging.getLogger(__name__).exception("后台恢复失败，停止业务接入")
            raise

    async def wait_workspace(self, task: asyncio.Task) -> None:
        """基础启动失败直接向 lifespan 传播，不开放半初始化的工作台。"""
        while not (self.http_ready.is_set() or self.workspace.is_set() or task.done()):
            await asyncio.sleep(0.02)
        if task.done():
            await task


class ProductionRecovery:
    """逐组核对运行版本和部署，单个模型失败不影响其他入口。"""

    def __init__(self, runtime, service, plans):
        self.runtime = runtime
        self.progress = runtime.startup_progress
        self.service = service
        # 同一实例可同时有必需和后台入口，不能提前打开后一组监听。
        self.pending = []
        for plan in plans:
            immediate, deferred = [], []
            for source in plan.sources:
                key = ("triggers", getattr(source, "trigger_source_id", source))
                (deferred if self.progress.background and key in self.progress.background else immediate).append(source)
            for required, items in ((True, immediate), (False, deferred)):
                if not items:
                    continue
                if not plan.routes:
                    self.pending.append(replace(plan, sources=tuple(items), required=required))
                    continue
                from backend.service.application.workflows.startup_dependencies import trigger_channels

                for source in items:
                    channels = trigger_channels(plan.routes, source)
                    self.pending.append(replace(plan, sources=(source,), required=required, channels=channels))
        self.progress.trigger_total = sum(len(item.sources) for item in plans)
        self.configs = {}

    def start(self) -> None:
        """后台查询控制面，不在 ASGI 线程等待模型。"""
        thread = Thread(target=self._run, name="production-startup", daemon=True)
        thread.start()
        self.progress.observer = thread

    def _probe(self) -> bool:
        """使用本次 daemon 的 mmap 应答，不能信任数据库中上次运行的 PID。"""
        progress = self.progress
        if self.runtime.settings.inference_daemon.runtime_owner == "daemon":
            client = self.runtime.detection_sync_deployment_process_supervisor
            snapshot = client.startup_snapshot(timeout_seconds=0.5)
        else:
            snapshot = self.runtime.deployment_runtime_reconciler.readiness_snapshot()
        progress.deployment_total = snapshot.get("desired_running_count", 0)
        progress.deployment_ready = snapshot.get("reconcile_ready_count", 0)
        progress.daemon_ready = snapshot.get("ready") is True
        return snapshot.get("control_ready", True) and snapshot.get("local_buffer", {}).get("ready", True)

    def _channels_ready(self, plan) -> bool:
        """复用解析出的配置，每轮向真实通道重新核对运行状态。"""
        reconciler = self.runtime.deployment_runtime_reconciler
        for key, mode in plan.channels:
            identity = (plan.project_id, key, mode)
            if identity not in self.configs:
                view = reconciler.lookup_service.get_deployment_instance(key)
                if view.project_id != plan.project_id:
                    return False
                binding = reconciler.bindings_by_task_type[view.task_type]
                self.configs[identity] = (
                    binding.get_supervisor(mode), binding.deployment_service.resolve_process_config(key),
                )
            supervisor, config = self.configs[identity]
            if supervisor.get_status(config).process_state != "running":
                return False
        return True

    @staticmethod
    def _worker_ready(plan, observed) -> bool:
        """启监听前检查自身组、设备和所依赖的必需组。真实模型状态由 _channels_ready 单独核对。"""
        if (plan.channels is None or observed.get("revision_id") != plan.revision_id
                or observed.get("generation") != plan.generation):
            return False
        if not plan.routes:
            return observed.get("ready") is True
        from backend.service.application.workflows.readiness import assess

        # 此时还没有监听，不能以监听自身为先决条件。绑定已由 trigger_channels 校验。
        status = assess(plan.routes, observed, dict.fromkeys(plan.channels, True))
        entry = getattr(plan.sources[0], "entry_id", None)
        selected = status["entries"].get(f"trigger:{entry}" if entry else "invoke")
        return bool(selected and selected["ready"])

    def _advance(self, control_ready: bool) -> None:
        """只处理本轮已结束恢复的运行版本，监听前再次锁定版本并验证映射。"""
        progress = self.progress
        finished = progress.finished.is_set()
        candidates = [
            plan for plan in self.pending
            if (finished or plan.runtime_id in progress.completed)
            and (plan.required or progress.admitted.is_set())
        ]
        if not candidates:
            return
        workers = self.runtime.workflow_runtime_worker_manager.service_status_snapshot()
        for plan in candidates:
            if progress.stopping.is_set():
                break
            problem = None
            observed = workers.get(plan.runtime_id, {})
            if not self._worker_ready(plan, observed):
                problem = "工作流实例或运行快照未就绪"
            elif plan.channels:
                try:
                    available = control_ready and self._channels_ready(plan)
                except Exception:
                    available = False
                    if progress.daemon_ready:
                        logging.getLogger(__name__).exception("部署通道核对失败")
                if not available:
                    if not progress.daemon_ready:
                        continue
                    problem = "工作流依赖的模型部署未就绪，请检查对应通道后重新启用"
            for source in plan.sources:
                if progress.stopping.is_set():
                    return
                restored = self.service.restore_planned_source(source, plan.snapshot_key, problem)
                if restored.observed_state == "running":
                    progress.trigger_ready += 1
                else:
                    progress.trigger_failed += 1
            self.pending.remove(plan)

    def _run(self) -> None:
        """独立观察到完整恢复或收到停机信号，控制面未建立时仍可恢复无模型入口。"""
        progress = self.progress
        started = monotonic()
        reported = False
        while not progress.stopping.is_set():
            try:
                control_ready = self._probe()
            except Exception:
                logging.getLogger(__name__).debug("等待推理控制通道建立", exc_info=True)
                progress.daemon_ready = False
                control_ready = False
            try:
                self._advance(control_ready)
            except Exception:
                logging.getLogger(__name__).exception("触发入口恢复失败")
                progress.failed = True
                return
            if not self.pending and not reported:
                report_startup_phase("backend-service.trigger-checks-complete", started)
                reported = True
            if not self.pending and progress.daemon_ready:
                return
            progress.stopping.wait(0.5)
