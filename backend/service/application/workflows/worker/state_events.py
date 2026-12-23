"""按已提交的变量变化唤醒对应执行组，超时等待使用单调时钟。"""

import json
import logging
from threading import Condition, Lock, Thread
from time import monotonic

from backend.service.application.errors import ResourceConflictError, WorkflowRuntimeBusyError

from ..runtime.invokes import WorkflowRuntimeInvokeRequest

LOG = logging.getLogger(__name__)


def subscriptions(template, group):
    """只订阅发布图中本组已启用的状态入口。"""
    return {n["node_id"]: (n["node_type_id"].split(".")[-1], n["parameters"])
            for n in template["nodes"] if n.get("enabled", True)
            and n["node_type_id"] in {"core.event.change", "core.event.timeout"}
            and n["parameters"].get("group_id", "default") == group}


def changed(old, new):
    """JSON 中 false 与 0 不同，对象顺序不影响比较。"""
    return json.dumps(old, sort_keys=True) != json.dumps(new, sort_keys=True)


class StateEvents:
    """仅有订阅的执行组需要监听。提交方只通知，不在变量锁内执行工作流。"""

    def __init__(self):
        self._lock = Lock()
        self._groups = {}

    def attach(self, handle, invoke, stopping):
        if not handle.state_routes or not invoke:
            return
        group = Subscription(handle, invoke, stopping)
        with self._lock:
            self._groups[handle.worker_instance_id] = group
        Thread(target=self._run, args=(group,), name="workflow-state", daemon=True).start()

    def _run(self, group):
        try:
            group.run()
        finally:
            with self._lock:
                self._groups.pop(group.handle.worker_instance_id, None)

    def notify(self, writer, local, project, chain):
        """跨组共享同一个实例变量容器，项目值只发往同项目。"""
        with self._lock:
            targets = tuple(self._groups.values())
        for target in targets:
            if writer.project_id == target.handle.project_id:
                target.publish(local if writer.variables is target.handle.variables else {}, project, chain)


class Subscription:
    """同一入口最多保留一个尚未受理的最新变化，不积压历史设备命令。"""

    def __init__(self, handle, invoke, stopping, clock=monotonic):
        self.handle, self.invoke, self.stopping = handle, invoke, stopping
        self.clock = clock
        self.signal = Condition()
        self.pending = {}
        self.dispatching = None
        self.due = {node: clock() + p.get("timeout_ms", 5000) / 1000
                    for node, (kind, p) in handle.state_routes.items() if kind == "timeout"}

    def publish(self, local, project, chain):
        """同值写入重置看门狗，清除不产生新读数。"""
        with self.signal:
            for node, (kind, p) in self.handle.state_routes.items():
                name = p["name"]
                public = p.get("scope", "project") == "project"
                update = (project if public else local).get(name)
                if not update:
                    continue
                old, new = update
                if new is None:
                    if self.dispatching == node:
                        self.dispatching = None
                    self.pending.pop(node, None)
                    continue
                if kind == "timeout":
                    self.due[node] = self.clock() + p.get("timeout_ms", 5000) / 1000
                    self.pending.pop(node, None)
                    continue
                if old and not changed(old["value"], new["value"]):
                    continue
                self._queue(node, chain, {"name": name, "value": new["value"], "initial": old is None,
                                         "previous": old["value"] if old else None})
            self.signal.notify()

    def _queue(self, node, chain, value):
        """限制跨应用事件回路，每条因果链只进入同一入口一次。"""
        identity = [self.handle.workflow_runtime_id, node]
        if identity not in chain and len(chain) < 32:
            self.pending[node] = (value, [*chain, identity], self.clock())

    def take(self):
        """调用方持有条件锁。超时一次后须等下次提交才重新计时。"""
        now = self.clock()
        for node, due in tuple(self.due.items()):
            if due <= now:
                del self.due[node]
                p = self.handle.state_routes[node][1]
                self._queue(node, [], {"name": p["name"], "timeout_ms": p.get("timeout_ms", 5000)})
        if self.pending:
            node = next(iter(self.pending))
            self.dispatching = node
            return node, self.pending.pop(node)
        return None

    def active(self):
        h = self.handle
        return not (h.expected_shutdown or h.response_stop_event.is_set() or self.stopping.is_set())

    def run(self):
        """使用现有准入和执行超时，短暂等待提交方归还同组执行权。"""
        h = self.handle
        while self.active():
            with self.signal:
                item = self.take()
                if item is None:
                    delay = min(self.due.values(), default=self.clock() + 1) - self.clock()
                    self.signal.wait(max(0, min(1, delay)))
                    continue
            node, (value, chain, stamp) = item
            kind, p = h.state_routes[node]
            key = kind + ":" + node
            request = WorkflowRuntimeInvokeRequest(
                entry_key=key, expected_runtime_generation=h.runtime_generation,
                expected_worker_instance_id=h.logical_instance_id or h.worker_instance_id,
                expected_group_worker_id=h.worker_instance_id, public_response_only=True,
                timeout_seconds=p.get("execution_timeout_seconds") or None,
                execution_metadata={"state_event": value, "_state_chain": chain},
            )
            while self.active():
                with self.signal:
                    if self.dispatching != node or node in self.pending or node in self.due:
                        break
                try:
                    result = self.invoke(h.workflow_runtime_id, request, created_by=getattr(h, "runtime_owner", None),
                                         execution_acquisition_mode="reject")
                    if result.workflow_run.state != "succeeded":
                        LOG.warning("状态入口执行失败 %s %s", h.workflow_runtime_id, key)
                    break
                except WorkflowRuntimeBusyError:
                    if self.clock() - stamp >= p.get("wait_ms", 1000) / 1000:
                        LOG.warning("状态入口等待超时 %s %s", h.workflow_runtime_id, key)
                        break
                    h.response_stop_event.wait(.02)
                except ResourceConflictError:
                    LOG.warning("状态入口未就绪 %s %s", h.workflow_runtime_id, key)
                    break
                except Exception:
                    LOG.exception("状态入口派发失败 %s %s", h.workflow_runtime_id, key)
                    break
