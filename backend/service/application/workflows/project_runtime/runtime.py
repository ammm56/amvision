"""项目运行时。业务 Worker 只有按发布图限定的调用权，持有进程随使用者集合启停。"""

from __future__ import annotations

import logging
from collections import defaultdict

from backend.contracts.workflows.node_roles import system_action
from contextlib import ExitStack, contextmanager
from threading import Event, Lock, Thread
from types import SimpleNamespace
from weakref import WeakValueDictionary

from amvar_node_sdk.devices import DeviceConflict, DeviceFault, DeviceInputError
from backend.contracts.workflows.devices import DEVICE_MARKER, DEVICE_PREFIX, device_operations
from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from backend.service.application.errors import InvalidRequestError, ResourceConflictError, WorkflowRuntimeBusyError

from .catalog import (
    ProjectDeviceCatalog,
    find_incompatible_device_references,
    inspect_project_device_references,
)
from .channel import serve
from .supervisor import DriverHost
from .variables import ProjectVariables


class ProjectRuntime:
    """由 WorkflowRuntimeWorkerManager 持有。项目隔离，互斥锁按驱动划分。"""

    def __init__(self, manager):
        self.manager = manager
        self.storage = manager.dataset_storage
        self.catalog = ProjectDeviceCatalog(self.storage)
        self.variables = ProjectVariables(self.storage)
        self._lock = Lock()
        self._gates = WeakValueDictionary()
        self._hosts = {}
        self._preparing = set()  # 同一项目和驱动只预热一次，其他组沿用共享连接。
        self._sessions = {}
        self._claims = {}  # 连接代次 -> (执行令牌，尚未完成的操作节点集合)

    def open(self, runtime, handle, template):
        """只为实际使用项目资源的实例建立通道，不额外常驻每台设备一个进程。"""
        if not any(
            node.get("enabled", True) and (
                node.get("node_type_id", "").startswith(DEVICE_PREFIX)
                or system_action(node.get("node_type_id", "")) == "workflow.invoke"
            )
            for node in template.get("nodes", [])
        ):
            return None
        endpoint, child = self.manager._context.Pipe()
        session = _Session(self, runtime, handle, endpoint, template)
        with self._lock:
            self._sessions[handle.worker_instance_id] = session
        handle.package_scope.callback(self._close, session)
        session.start()
        return child

    def _close(self, session):
        """只在业务进程组已确认退出后释放使用权。"""
        session.close()
        with self._lock:
            self._sessions.pop(session.handle.worker_instance_id, None)

    @contextmanager
    def acquire(self, spec, leases, deadline, cancelled, *, pending=None):
        """单个 Worker 的全部节点共用同一份登记，后续失败由 ExitStack 逆序回收。"""
        key = spec["project_id"], spec["driver"]
        with self._lock:
            gate = self._gates.setdefault(key, Lock())
        acquired = False
        with gate:
            with self._lock:
                host = self._hosts.get(key)
                if host is None:
                    host = pending.pop(spec["driver"], None) if pending else None
                    if host is None:
                        host = DriverHost(self.manager, spec)
                    else:
                        host.spec = spec
                    self._hosts[key] = host
            if any(host.spec[name] != spec[name] for name in ("pack_id", "version", "digests")):
                raise DeviceConflict("请先停止使用原驱动的实例，再更换设备提供包")
            try:
                host.attach(leases, deadline, cancelled)
                acquired = True
            finally:
                if not acquired:
                    self._retire(key, host)
        try:
            yield host
        finally:
            with gate:
                host.detach(leases[0].worker_id)
                self._retire(key, host)

    def _retire(self, key, host):
        """只有最后一个使用者完成归还，才关闭持有进程。"""
        if host.unused:
            host.close()
            with self._lock:
                self._hosts.pop(key, None)

    def status(self, worker_id):
        """返回节点到连接代次的快照，不在查询路径执行 I/O。"""
        with self._lock:
            session = self._sessions.get(worker_id)
        if session is None:
            return {}
        rows = session.status()
        with self._lock:
            for row in rows.values():
                if row.get("connection_id") in self._claims:
                    row["busy"] = True
        return rows

    def reserve(self, worker_id, token, nodes):
        """在派发前一次性取得不等待的连接。只做内存检查，不跨 I/O 持锁。"""
        rows = self.status(worker_id)
        pending = defaultdict(set)
        with self._lock:
            for node in nodes:
                row = rows.get(node)
                if not row or not row["available"]:
                    raise ResourceConflictError("设备不可用", details={"reason": "device_unavailable"})
                if row.get("wait_ms"):
                    continue
                connection = row["connection_id"]
                if row["busy"] or connection in self._claims:
                    raise WorkflowRuntimeBusyError("共享设备忙，未提交操作", details={"reason": "device_busy"})
                pending[connection].add(node)
            for connection, operations in pending.items():
                self._claims[connection] = (token, operations)

    def release(self, token, node=None):
        """最后一个操作返回时提前归还，未执行的分支随执行令牌释放。"""
        with self._lock:
            for connection, (owner, pending) in tuple(self._claims.items()):
                if owner == token:
                    pending.discard(node)
                    if node is None or not pending:
                        del self._claims[connection]

    def list_devices(self, project_id, *, node_definitions=()):
        """工作台仅显示当前项目的设备、实际使用关系及静态引用。"""
        with self._lock:
            hosts = dict(self._hosts)
        rows = self.catalog.list_devices(project_id)
        active_map = {row["device_id"]: set(row["runtime_ids"]) for row in rows}
        references_by_device, _ = inspect_project_device_references(
            self.storage,
            getattr(self.manager, "session_factory", None),
            project_id,
            active_runtime_ids_by_device=active_map,
        )
        result = []
        for row in rows:
            host = hosts.get((project_id, row["driver"]))
            status = host.status((project_id, "shared", row["device_id"])) if host else {}
            references = references_by_device.get(
                row["device_id"],
                {
                    "stopped_runtime_ids": [],
                    "draft_application_ids": [],
                    "version_ids": [],
                },
            )
            result.append({**row, "status": status, "references": references})
        return result

    def inspect_device_references(self, project_id):
        """盘点项目内各共享设备的静态引用与对应模板集合。"""
        rows = self.catalog.list_devices(project_id)
        active_map = {row["device_id"]: set(row["runtime_ids"]) for row in rows}
        return inspect_project_device_references(
            self.storage,
            getattr(self.manager, "session_factory", None),
            project_id,
            active_runtime_ids_by_device=active_map,
        )

    def find_incompatible_references(
        self,
        project_id,
        *,
        device_id: str,
        candidate,
        node_definitions,
    ):
        """检查共享设备候选配置是否会破坏已引用它的草稿、停止实例或发布版本。"""
        _, entries_by_device = self.inspect_device_references(project_id)
        return find_incompatible_device_references(
            entries_by_device.get(device_id, []),
            device_id=device_id,
            candidate=candidate,
            node_definitions=node_definitions,
        )

    def bind_reader(self, trigger_source, node_id, driver):
        """为触发器借用正式运行版本已有的读取节点，不接受任意地址、写入或新连接。"""
        runtime_id = trigger_source.workflow_runtime_id
        with self.manager._lock:
            groups = self.manager._groups.get(runtime_id)
            if groups:
                owner = next((e["group_id"] for e in groups.routes.values() if node_id in e["node_ids"]), None)
                handle = groups.members.get(owner) if not groups.closing else None
            else:
                handle = self.manager._handles.get(runtime_id)
        if not handle or handle.expected_shutdown or handle.cleanup_completed:
            raise ResourceConflictError("运行实例未就绪")
        with self._lock:
            session = self._sessions.get(handle.worker_instance_id)
        if session is None or session.runtime.project_id != trigger_source.project_id:
            raise InvalidRequestError("当前实例没有可供该入口使用的设备")
        route = session._routes.get(node_id)
        if not route or route[2].action != "read" or route[2].driver != driver:
            raise InvalidRequestError("请选择当前运行版本中对应的设备读取节点")
        host, lease, operation = route
        point = next(item for item in lease.settings.channels if item.key == operation.channel)

        def read(deadline, cancelled):
            """切版、停机和取消期间不再向旧实例投递。"""
            def stopped():
                return cancelled() or handle.expected_shutdown or session.stop.is_set()

            if stopped() or session._routes.get(node_id) is not route:
                raise ResourceConflictError("原运行实例已停止")
            return host.invoke(lease, operation, None, deadline, stopped)

        return lease.settings.connection, point.parameters, read


class _Session:
    """父进程的实例授权边界。版本、项目、配置和物理目标均不能由单次请求改写。"""

    def __init__(self, parent, runtime, handle, endpoint, template):
        self.parent = parent
        self.runtime = runtime
        self.handle = handle
        from backend.contracts.workflows.entries import startup_scope
        self.template = startup_scope(WorkflowGraphTemplate.model_validate(template), handle.group_id)
        self.endpoint = endpoint
        self.stop = Event()
        self._thread = Thread(
            target=self._serve, daemon=True, name="workflow-project-channel",
        )
        self._scope = ExitStack()
        self._routes = {}
        self._prepared = False
        self._lock = Lock()

    def start(self):
        """与 Worker 并行准备空宿主，不延迟 Worker 的进程创建。"""
        self._pending = {}
        self._preparing_key = None
        self._thread.start()

    def _serve(self):
        """每组最多准备一个空进程。只有正式登记核验通过后才能加载驱动及打开设备。"""
        with self._lock:
            for node in self.template.nodes:
                if self.stop.is_set():
                    return
                if not node.enabled or not node.node_type_id.startswith(DEVICE_PREFIX):
                    continue
                driver = node.node_type_id.removeprefix(DEVICE_PREFIX)
                key = (self.runtime.project_id, driver)
                with self.parent._lock:
                    if key in self.parent._hosts or key in self.parent._preparing:
                        continue
                    self.parent._preparing.add(key)
                    self._preparing_key = key
                host = DriverHost(self.parent.manager, {"driver": driver})
                self._pending[driver] = host
                try:
                    host.prewarm()
                except Exception:
                    # 空进程尚未取得设备授权，失败时由正式登记路径报告实际启动结果。
                    logging.getLogger(__name__).warning("设备宿主预热失败，登记时按需创建", exc_info=True)
                    self._discard_pending()
                break
        serve(self.endpoint, self._request, self.stop)

    def _discard_pending(self):
        """启动取消、绑定失败或复用现有连接时退出未使用的空宿主。"""
        if self._preparing_key is not None:
            with self.parent._lock:
                self.parent._preparing.discard(self._preparing_key)
            self._preparing_key = None
        while self._pending:
            self._pending.popitem()[1].close()

    def close(self):
        """撤销新请求，已发出的动作由持有者结算。"""
        self.stop.set()
        if self._thread.ident is not None:
            self._thread.join(timeout=5)
        with self._lock:
            self._routes = {}
            self._discard_pending()
            self._scope.close()
        self.endpoint.close()

    def status(self):
        """一条连接的不同读写节点分别计算依赖。"""
        snapshots = {}
        actions = {}
        for key, (host, lease, operation) in self._routes.items():
            if lease.slot not in snapshots:
                status = host.status(lease.slot)
                # 同一总线的每个测点只带本通道采样，不向其他应用泄露未授权点位。
                status.pop("users", None)
                snapshots[lease.slot] = status, status.pop("samples", {})
            status, samples = snapshots[lease.slot]
            actions[key] = {
                **status, "device_id": lease.device_id, "channel": operation.channel,
                "action": operation.action, "resource_id": operation.resource_id, "wait_ms": operation.wait_ms,
                "sample": samples.get(operation.channel),
            }
        return actions

    def _attach(self, message, deadline, cancelled):
        """从只读发布图还原资源参数，不接受调用者控制的路径、连接配置或使用者 ID。"""
        from ..node_pack_execution import locked_package_closure

        if self._prepared or cancelled():
            raise DeviceConflict("重复或过期的实例登记")
        handle = self.handle
        if (
            message["fingerprint"] != (handle.expected_snapshot_fingerprint or message["fingerprint"])
            or message["project_id"] != self.runtime.project_id
            or message["worker_id"] != handle.worker_instance_id
        ):
            raise DeviceConflict("资源使用者身份不一致")
        caller = {
            "project_id": self.runtime.project_id, "application_id": self.runtime.application_id,
            "runtime_id": handle.workflow_runtime_id, "worker_id": handle.worker_instance_id,
            "group_id": handle.group_id, "instance_id": handle.logical_instance_id,
            "revision_id": handle.workflow_runtime_revision_id, "generation": handle.runtime_generation,
            "fingerprint": message["fingerprint"],
        }
        definitions = {
            key: SimpleNamespace(metadata={DEVICE_MARKER: value})
            for key, value in message["actions"].items()
        }
        references, operations = device_operations(self.template, definitions)
        settings = self.parent.manager.settings.custom_nodes
        managed = settings.installation_root
        dependencies = None
        if managed and operations:
            dependencies = self.parent.storage.read_json(self.runtime.metadata["dependency_manifest_object_key"])
        routes = {}
        with ExitStack() as stack:
            leases = stack.enter_context(self.parent.catalog.bind(caller, references, operations))
            # 只有同一独立资源被多个执行组实际使用时，才需要指定持有组。
            for index, lease in enumerate(leases):
                if not lease.device_id and len({
                    e["group_id"] for e in (handle.routes or {}).values() if lease.resource_id in e["node_ids"]
                }) > 1:
                    leases[index] = lease.model_copy(update={"owner_group": references[lease.resource_id].owner_group})
            by_driver = defaultdict(list)
            for lease in leases:
                by_driver[lease.settings.driver].append(lease)
            for driver, group in by_driver.items():
                op = group[0].operations[0]
                info = definitions[op.node_type_id].metadata[DEVICE_MARKER]
                pack = info["pack_id"]
                spec = {
                    "project_id": self.runtime.project_id, "driver": driver,
                    "type_id": op.node_type_id, "pack_id": pack, "version": info["version"],
                    "digests": locked_package_closure(dependencies, pack) if managed else {},
                    "root": str(managed or self.parent.storage.root_dir),
                }
                host = stack.enter_context(self.parent.acquire(spec, group, deadline, cancelled, pending=self._pending))
                for lease in group:
                    for action in lease.operations:
                        routes[action.node_id] = host, lease, action
            if cancelled():
                raise DeviceConflict("设备使用者已退出")
            self._scope = stack.pop_all()
        self._discard_pending()
        self._routes = routes
        self._prepared = True
        return True

    def _invoke_app(self, message, deadline, cancelled):
        """只接受当前组的已发布目标，继承调用身份并走原有实例准入。"""
        import json
        from time import monotonic

        from backend.service.application.errors import ResourceNotFoundError, ServiceError
        from backend.service.application.workflows.runtime.invokes import WorkflowRuntimeInvokeRequest

        handle = self.handle
        caller = handle.active_callers.get(message["run"])
        node = next((item for item in self.template.nodes if item.node_id == message["node_id"]
                     and item.enabled and system_action(item.node_type_id) == "workflow.invoke"), None)
        if not caller or not node or message["run"] not in handle.active_run_request_ids:
            return {"error": "调用来源已失效"}
        actor, chain = caller
        target = node.parameters.get("runtime_id")
        if not actor or not target or not isinstance(chain, list) or not all(isinstance(i, str) for i in chain):
            return {"error": "调用身份或运行实例无效"}
        chain = [*chain, handle.workflow_runtime_id]
        if target in chain:
            return {"error": "禁止循环调用工作流应用"}
        manager = self.parent.manager
        try:
            runtime = manager.graph_runtime(target)
            if runtime.project_id != self.runtime.project_id:
                return {"error": "当前项目找不到目标实例"}
            remaining = deadline - monotonic()
            if handle.expected_shutdown or cancelled() or remaining <= 0:
                return {"error": "原调用已结束"}
            result = manager.graph_invoke(target, WorkflowRuntimeInvokeRequest(
                input_bindings=message["inputs"], execution_metadata={"_call_chain": chain},
                expected_app_version_id=runtime.metadata["workflow_app_version_id"],
                timeout_seconds=max(1, int(remaining)), public_response_only=True,
            ), created_by=actor, execution_acquisition_mode="reject")
        except ResourceNotFoundError:
            return {"error": "当前项目找不到目标实例"}
        except WorkflowRuntimeBusyError:
            return {"error": "目标实例忙，本次未受理"}
        except ServiceError:
            return {"error": "目标实例不可用或调用失败，请核对实例和执行记录"}
        run = result.workflow_run
        if run.state != "succeeded":
            return {"error": f"目标执行未成功，请检查执行记录 {run.workflow_run_id}"}
        reply = {"run_id": run.workflow_run_id, "state": run.state, "outputs": result.raw_outputs}
        try:
            if len(json.dumps(reply, ensure_ascii=False, allow_nan=False).encode()) <= 1024 * 1024:
                return reply
        except (TypeError, ValueError):
            pass
        return {"error": f"目标已执行，输出须为不超过 1 MiB 的 JSON，请检查执行记录 {run.workflow_run_id}"}

    def _request(self, message, deadline, cancelled):
        """按绑定的操作节点派发，禁止在业务参数中附带新目标。"""
        if message["kind"] == "attach":
            try:
                with self._lock:
                    return self._attach(message, deadline, cancelled)
            except (InvalidRequestError, ResourceConflictError) as exc:
                raise DeviceInputError("设备未登记或被占用") from exc
        if message["kind"] == "workflow.invoke" and self._prepared:
            return self._invoke_app(message, deadline, cancelled)
        if message["kind"] != "action" or not self._prepared:
            raise DeviceFault("项目设备尚未就绪")
        route = self._routes.get(message["node_id"])
        if route is None or route[2].resource_id != message["resource_id"]:
            raise DeviceConflict("节点没有此设备使用权")
        host, lease, operation = route
        if cancelled() or self.handle.expected_shutdown and not self.handle.process.is_alive():
            raise DeviceConflict("原实例已停止")
        token = self.handle.active_execution_token_id
        try:
            return host.invoke(lease, operation, message.get("value"), deadline, cancelled)
        finally:
            if token:
                self.parent.release(token, operation.node_id)
