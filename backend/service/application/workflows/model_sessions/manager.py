"""每个 Workflow AppRuntime 独立持有的模型 session 管理器。"""

from __future__ import annotations

import json
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from threading import Lock, RLock
from time import monotonic
from typing import Iterator
from weakref import WeakValueDictionary

from backend.contracts.workflows.workflow_graph import (
    WorkflowGraphNode,
    WorkflowGraphTemplate,
)
from backend.service.application.errors import (
    ResourceInUseError,
    ServiceConfigurationError,
)
from backend.service.application.workflows.execution.registry import (
    WorkflowNodeRuntimeRegistry,
)

from .contracts import (
    WorkflowModelSessionLoadResult,
    WorkflowModelSessionProvider,
    WorkflowModelSessionReference,
)

WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY = "workflow_model_session_scope_id"
WORKFLOW_MODEL_SESSION_SCOPE_WAIT_ENABLED_METADATA_KEY = (
    "workflow_model_session_scope_wait_enabled"
)


@dataclass
class WorkflowModelSessionLease:
    """描述一个 loader 节点独占的模型 session 和串行执行锁。"""

    reference: WorkflowModelSessionReference
    provider: WorkflowModelSessionProvider
    load_result: WorkflowModelSessionLoadResult
    configuration_fingerprint: str
    validation_summary: dict[str, object]
    _execution_lock: RLock = field(default_factory=RLock, repr=False)

    @contextmanager
    def locked_session(self, *, capability: str) -> Iterator[object]:
        """按单 session 串行策略返回进程内模型对象。"""

        if capability not in self.reference.capabilities:
            raise ServiceConfigurationError(
                "模型 session 不支持当前节点所需能力",
                details={
                    "loader_node_id": self.reference.loader_node_id,
                    "model_family": self.reference.model_family,
                    "capability": capability,
                    "capabilities": list(self.reference.capabilities),
                },
            )
        with self._execution_lock:
            yield self.load_result.session


@dataclass(frozen=True)
class _ModelSessionPreparation:
    """描述一个等待加载的独立 loader。"""

    loader_node: WorkflowGraphNode
    provider: WorkflowModelSessionProvider
    consumer_node_type_ids: tuple[str, ...]
    key: tuple[str, str]
    configuration_fingerprint: str


@dataclass(frozen=True)
class _PreparedModelSession:
    """描述已完成加载、warmup 和验证但尚未发布的 session。"""

    preparation: _ModelSessionPreparation
    load_result: WorkflowModelSessionLoadResult
    validation_summary: dict[str, object]


class WorkflowModelSessionManager:
    """管理一个进程内、按 scope 隔离的模型 session。"""

    def __init__(
        self,
        *,
        runtime_registry: WorkflowNodeRuntimeRegistry,
        max_parallel_loads: int = 2,
    ) -> None:
        """初始化空管理器；provider 从当前 runtime registry 动态读取。"""

        if int(max_parallel_loads) <= 0:
            raise ServiceConfigurationError(
                "Workflow model session 并行加载数必须为正整数"
            )
        self.runtime_registry = runtime_registry
        self.max_parallel_loads = int(max_parallel_loads)
        self._leases: dict[tuple[str, str], WorkflowModelSessionLease] = {}
        self._generation_by_key: dict[tuple[str, str], int] = {}
        # 持有者和等待者以局部强引用保持同一把锁；空闲 scope 不永久占用系统句柄。
        self._scope_locks: WeakValueDictionary[str, RLock] = WeakValueDictionary()
        self._scope_last_used_monotonic: dict[str, float] = {}
        self._lock = Lock()
        # 记录当前 prepare_template 周期内的有效 loader 数，供并行加载的节点协调单机显存预算。
        self._preparing_loader_count: int = 0

    def get_preparing_loader_count(self) -> int:
        """返回当前模板准备周期内的模型 loader 数量（非准备期返回 1）。"""

        with self._lock:
            return max(1, int(self._preparing_loader_count))

    @contextmanager
    def locked_scope(
        self,
        scope_id: str,
        *,
        wait: bool = True,
    ) -> Iterator[None]:
        """锁定一次完整 graph execution，避免同 scope 运行与重载交错。"""

        normalized_scope_id = _normalize_scope_id(scope_id)
        scope_lock = self._get_scope_lock(normalized_scope_id)
        acquired = scope_lock.acquire(blocking=wait)
        if not acquired:
            raise ResourceInUseError(
                "当前 Workflow App 的 Preview Run 正在执行，请等待完成后重试",
                details={"scope_id": normalized_scope_id},
            )
        try:
            self._touch_scope(normalized_scope_id)
            yield
        finally:
            self._touch_scope(normalized_scope_id)
            scope_lock.release()

    def prepare_template(
        self,
        *,
        scope_id: str,
        template: WorkflowGraphTemplate,
        runtime_context: object,
        active_loader_node_ids: set[str] | None = None,
    ) -> tuple[WorkflowModelSessionReference, ...]:
        """按完整图对齐 lease，并只准备本次执行需要的 loader。

        ``template`` 始终表示完整 Workflow App 图，用于判断 loader 是否被删除、
        禁用或修改。``active_loader_node_ids`` 只表示本次节点级执行祖先闭包中实际
        需要运行的 loader，不能据此回收同一应用中的其他已有 lease。
        """

        normalized_scope_id = _normalize_scope_id(scope_id)
        with self.locked_scope(normalized_scope_id):
            return self._prepare_template_in_locked_scope(
                scope_id=normalized_scope_id,
                template=template,
                runtime_context=runtime_context,
                active_loader_node_ids=active_loader_node_ids,
            )

    def _prepare_template_in_locked_scope(
        self,
        *,
        scope_id: str,
        template: WorkflowGraphTemplate,
        runtime_context: object,
        active_loader_node_ids: set[str] | None,
    ) -> tuple[WorkflowModelSessionReference, ...]:
        """在 scope execution lock 内对齐 loader 集合并准备 session。"""

        nodes_by_id = {node.node_id: node for node in template.nodes if node.enabled}
        outgoing_types: dict[str, list[str]] = {}
        for edge in template.edges:
            source_node = nodes_by_id.get(edge.source_node_id)
            target_node = nodes_by_id.get(edge.target_node_id)
            if source_node is None or target_node is None:
                continue
            outgoing_types.setdefault(source_node.node_id, []).append(
                target_node.node_type_id
            )

        loader_nodes = tuple(
            node
            for node in template.nodes
            if node.enabled
            and self.runtime_registry.get_model_session_provider(node.node_type_id)
            is not None
        )
        expected_loader_node_ids = {node.node_id for node in loader_nodes}
        normalized_active_loader_node_ids = (
            expected_loader_node_ids
            if active_loader_node_ids is None
            else {
                str(node_id).strip()
                for node_id in active_loader_node_ids
                if str(node_id).strip() in expected_loader_node_ids
            }
        )
        stale_leases = self._remove_stale_scope_leases(
            scope_id=scope_id,
            expected_loader_node_ids=expected_loader_node_ids,
        )
        self._close_leases_best_effort(stale_leases)

        reused_references: dict[str, WorkflowModelSessionReference] = {}
        pending_preparations: list[_ModelSessionPreparation] = []
        replaced_leases: list[WorkflowModelSessionLease] = []
        for loader_node in loader_nodes:
            if loader_node.node_id not in normalized_active_loader_node_ids:
                continue
            provider = self.runtime_registry.get_model_session_provider(
                loader_node.node_type_id
            )
            if provider is None:
                continue
            consumer_node_type_ids = tuple(
                sorted(set(outgoing_types.get(loader_node.node_id, ())))
            )
            if not consumer_node_type_ids:
                raise ServiceConfigurationError(
                    "Load Checkpoint 节点没有连接到模型消费节点",
                    details={
                        "loader_node_id": loader_node.node_id,
                        "loader_node_type_id": loader_node.node_type_id,
                    },
                )
            key = (scope_id, loader_node.node_id)
            fingerprint = _build_configuration_fingerprint(
                loader_node=loader_node,
                consumer_node_type_ids=consumer_node_type_ids,
            )
            with self._lock:
                current = self._leases.get(key)
                if (
                    current is not None
                    and current.configuration_fingerprint == fingerprint
                ):
                    reused_references[loader_node.node_id] = current.reference
                    continue
                if current is not None:
                    self._leases.pop(key, None)
            if current is not None:
                replaced_leases.append(current)
            pending_preparations.append(
                _ModelSessionPreparation(
                    loader_node=loader_node,
                    provider=provider,
                    consumer_node_type_ids=consumer_node_type_ids,
                    key=key,
                    configuration_fingerprint=fingerprint,
                )
            )

        # 先释放被替换的 generation，避免新旧模型同时驻留造成显存峰值。
        # close 保持串行，设备 allocator 的释放顺序由 provider 明确控制。
        self._close_leases_best_effort(tuple(replaced_leases))

        active_loader_count = len(reused_references) + len(pending_preparations)
        with self._lock:
            self._preparing_loader_count = active_loader_count
        try:
            newly_prepared = self._prepare_sessions_parallel(
                preparations=tuple(pending_preparations),
                runtime_context=runtime_context,
            )
        finally:
            with self._lock:
                self._preparing_loader_count = 0
        published_references: dict[str, WorkflowModelSessionReference] = {}
        leases_to_publish: list[
            tuple[
                tuple[str, str],
                str,
                WorkflowModelSessionReference,
                WorkflowModelSessionLease,
            ]
        ] = []
        try:
            for prepared_session in newly_prepared:
                preparation = prepared_session.preparation
                load_result = prepared_session.load_result
                with self._lock:
                    generation = (
                        self._generation_by_key.get(preparation.key, 0) + 1
                    )
                reference = WorkflowModelSessionReference(
                    scope_id=scope_id,
                    loader_node_id=preparation.loader_node.node_id,
                    loader_node_type_id=preparation.loader_node.node_type_id,
                    generation=generation,
                    model_family=load_result.model_family,
                    model_asset_id=load_result.model_asset_id,
                    checkpoint_sha256=load_result.checkpoint_sha256,
                    resolved_device=load_result.resolved_device,
                    resolved_precision=load_result.resolved_precision,
                    capabilities=load_result.capabilities,
                )
                lease = WorkflowModelSessionLease(
                    reference=reference,
                    provider=preparation.provider,
                    load_result=load_result,
                    configuration_fingerprint=(
                        preparation.configuration_fingerprint
                    ),
                    validation_summary=dict(
                        prepared_session.validation_summary
                    ),
                )
                leases_to_publish.append(
                    (
                        preparation.key,
                        preparation.loader_node.node_id,
                        reference,
                        lease,
                    )
                )
        except Exception as exc:
            self._close_prepared_sessions_best_effort(
                prepared_sessions=newly_prepared,
                original_error=exc,
            )
            raise

        # 单个 scope 已由 locked_scope 串行化；这里再一次性写入全局索引，确保
        # 健康检查和节点解析不会观察到“只发布了一半 loader”的中间状态。
        with self._lock:
            for key, loader_node_id, reference, lease in leases_to_publish:
                self._generation_by_key[key] = reference.generation
                self._leases[key] = lease
                published_references[loader_node_id] = reference
                self._scope_last_used_monotonic[scope_id] = monotonic()
        self._touch_scope(scope_id)
        return tuple(
            reused_references.get(loader_node.node_id)
            or published_references[loader_node.node_id]
            for loader_node in loader_nodes
            if loader_node.node_id in normalized_active_loader_node_ids
        )

    def _prepare_sessions_parallel(
        self,
        *,
        preparations: tuple[_ModelSessionPreparation, ...],
        runtime_context: object,
    ) -> tuple[_PreparedModelSession, ...]:
        """并行准备不同 loader，并在任一失败时回滚本轮全部新 session。"""

        if not preparations:
            return ()
        if len(preparations) == 1:
            return (
                self._load_validate_session(
                    preparation=preparations[0],
                    runtime_context=runtime_context,
                ),
            )

        worker_count = min(self.max_parallel_loads, len(preparations))
        futures: list[Future[_PreparedModelSession]] = []
        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="workflow-model-loader",
        ) as executor:
            futures = [
                executor.submit(
                    self._load_validate_session,
                    preparation=preparation,
                    runtime_context=runtime_context,
                )
                for preparation in preparations
            ]

        completed: list[_PreparedModelSession] = []
        first_error: Exception | None = None
        # 按图中 loader 顺序读取结果，保证错误与健康信息可重复。
        for future in futures:
            try:
                completed.append(future.result())
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            self._close_prepared_sessions_best_effort(
                prepared_sessions=tuple(completed),
                original_error=first_error,
            )
            raise first_error
        return tuple(completed)

    def _load_validate_session(
        self,
        *,
        preparation: _ModelSessionPreparation,
        runtime_context: object,
    ) -> _PreparedModelSession:
        """在一个独立加载线程内完成 provider 的完整启动协议。"""

        return self._load_validate_session_without_timeout(
            preparation=preparation,
            runtime_context=runtime_context,
        )

    @staticmethod
    def _load_validate_session_without_timeout(
        *,
        preparation: _ModelSessionPreparation,
        runtime_context: object,
    ) -> _PreparedModelSession:
        """完成 provider 启动协议，由所属 runtime 统一管理生命周期。"""

        load_result: WorkflowModelSessionLoadResult | None = None
        try:
            load_result = preparation.provider.load(
                loader_node=preparation.loader_node,
                consumer_node_type_ids=preparation.consumer_node_type_ids,
                runtime_context=runtime_context,
            )
            warmup_result = preparation.provider.warmup(
                load_result=load_result,
                consumer_node_type_ids=preparation.consumer_node_type_ids,
                runtime_context=runtime_context,
            )
            validation_summary = preparation.provider.validate(
                load_result=load_result,
                warmup_result=warmup_result,
                consumer_node_type_ids=preparation.consumer_node_type_ids,
                runtime_context=runtime_context,
            )
            return _PreparedModelSession(
                preparation=preparation,
                load_result=load_result,
                validation_summary=dict(validation_summary),
            )
        except Exception as exc:
            if load_result is not None:
                try:
                    preparation.provider.close(load_result.session)
                except Exception as close_error:
                    exc.add_note(
                        "模型启动失败后的 session 释放也失败："
                        f"{type(close_error).__name__}: {close_error}"
                    )
            raise

    @staticmethod
    def _close_prepared_sessions_best_effort(
        *,
        prepared_sessions: tuple[_PreparedModelSession, ...],
        original_error: Exception,
    ) -> None:
        """尽力关闭本轮全部未发布 session，并保留原始加载错误。"""

        for prepared_session in prepared_sessions:
            try:
                prepared_session.preparation.provider.close(
                    prepared_session.load_result.session
                )
            except Exception as close_error:
                original_error.add_note(
                    "未发布模型 session 释放失败："
                    f"loader_node_id="
                    f"{prepared_session.preparation.loader_node.node_id}, "
                    f"{type(close_error).__name__}: {close_error}"
                )

    def enforce_scope_limit(
        self,
        *,
        scope_prefix: str,
        current_scope_id: str,
        max_scope_count: int,
    ) -> tuple[str, ...]:
        """在加载当前 scope 前按最近使用顺序回收其他闲置 scope。"""

        normalized_prefix = str(scope_prefix).strip()
        normalized_scope_id = _normalize_scope_id(current_scope_id)
        normalized_limit = int(max_scope_count)
        if not normalized_prefix:
            raise ServiceConfigurationError("Workflow model session scope_prefix 不能为空")
        if normalized_limit <= 0:
            raise ServiceConfigurationError(
                "Workflow model session scope 数量上限必须为正整数"
            )
        with self._lock:
            existing_scope_ids = {
                lease_scope_id
                for lease_scope_id, _loader_node_id in self._leases
                if lease_scope_id.startswith(normalized_prefix)
            }
            candidate_scope_ids = sorted(
                existing_scope_ids - {normalized_scope_id},
                key=lambda item: self._scope_last_used_monotonic.get(item, 0.0),
            )
        retained_other_count = max(0, normalized_limit - 1)
        evict_count = max(0, len(candidate_scope_ids) - retained_other_count)
        evicted: list[str] = []
        for candidate_scope_id in candidate_scope_ids[:evict_count]:
            self.close_scope(candidate_scope_id, wait=False)
            evicted.append(candidate_scope_id)
        self._touch_scope(normalized_scope_id)
        return tuple(evicted)

    def build_reference_payload(
        self, *, scope_id: str, loader_node_id: str
    ) -> dict[str, object]:
        """返回 loader handler 输出的稳定 session 引用。"""

        lease = self._require_lease(
            scope_id=scope_id, loader_node_id=loader_node_id
        )
        return lease.reference.to_payload()

    def resolve_reference(
        self,
        payload: object,
        *,
        expected_model_family: str,
        capability: str,
    ) -> WorkflowModelSessionLease:
        """校验端口引用并解析成当前作用域内的 lease。"""

        if not isinstance(payload, dict):
            raise ServiceConfigurationError("模型节点缺少有效的 model session 引用")
        if payload.get("format_id") != "amvision.workflow-model-session-ref.v1":
            raise ServiceConfigurationError("模型节点收到不支持的 model session 引用")
        scope_id = str(payload.get("scope_id") or "").strip()
        loader_node_id = str(payload.get("loader_node_id") or "").strip()
        lease = self._require_lease(
            scope_id=scope_id, loader_node_id=loader_node_id
        )
        if lease.reference.model_family != expected_model_family:
            raise ServiceConfigurationError(
                "模型 session family 与消费节点不匹配",
                details={
                    "expected": expected_model_family,
                    "actual": lease.reference.model_family,
                },
            )
        if int(payload.get("generation") or -1) != lease.reference.generation:
            raise ServiceConfigurationError("模型 session 引用已失效")
        if capability not in lease.reference.capabilities:
            raise ServiceConfigurationError(
                "模型 session 不支持当前消费节点",
                details={
                    "capability": capability,
                    "capabilities": list(lease.reference.capabilities),
                },
            )
        return lease

    def close_scope(self, scope_id: str, *, wait: bool = True) -> None:
        """关闭一个 scope；非等待模式用于防止删除或切换撞上正在执行的图。"""

        normalized_scope_id = _normalize_scope_id(scope_id)
        scope_lock = self._get_scope_lock(normalized_scope_id)
        acquired = scope_lock.acquire(blocking=wait)
        if not acquired:
            raise ResourceInUseError(
                "当前 Workflow App 的 Preview Run 正在执行，暂不能释放模型",
                details={"scope_id": normalized_scope_id},
            )
        try:
            self._close_scope_in_locked_scope(normalized_scope_id)
        finally:
            scope_lock.release()

    def close_all(self) -> None:
        """关闭管理器中的全部模型 session。"""

        with self._lock:
            scope_ids = tuple(sorted({scope_id for scope_id, _node_id in self._leases}))
        first_error: Exception | None = None
        for scope_id in scope_ids:
            try:
                self.close_scope(scope_id)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                else:
                    first_error.add_note(
                        "其他模型 scope 释放失败："
                        f"scope_id={scope_id}, "
                        f"{type(exc).__name__}: {exc}"
                    )
        if first_error is not None:
            raise first_error

    def build_health_summary(self, *, scope_id: str | None = None) -> dict[str, object]:
        """返回不包含模型对象和路径的健康摘要。"""

        with self._lock:
            leases = tuple(
                lease
                for (lease_scope_id, _node_id), lease in self._leases.items()
                if scope_id is None or lease_scope_id == scope_id
            )
            return {
                "isolation": (
                    "workflow-preview"
                    if scope_id is not None and scope_id.startswith("preview:")
                    else "workflow-runtime"
                ),
                "execution_policy": "single-session-serial",
                "startup_policy": "parallel-loaders-atomic-publish",
                "startup_parallelism": self.max_parallel_loads,
                "scope_id": scope_id,
                "managed_scope_count": len(
                    {lease_scope_id for lease_scope_id, _node_id in self._leases}
                ),
                "ready_session_count": len(leases),
                "sessions": [
                    self._serialize_session_health_entry(lease)
                    for lease in leases
                ],
            }

    @staticmethod
    def _serialize_session_health_entry(
        lease: WorkflowModelSessionLease,
    ) -> dict[str, object]:
        """序列化单个模型 session 的脱敏健康摘要。"""

        entry: dict[str, object] = {
            "loader_node_id": lease.reference.loader_node_id,
            "generation": lease.reference.generation,
            "model_family": lease.reference.model_family,
            "model_asset_id": lease.reference.model_asset_id,
            "device": lease.reference.resolved_device,
            "precision": lease.reference.resolved_precision,
            "capabilities": list(lease.reference.capabilities),
            "state": "ready",
            "validation": dict(lease.validation_summary),
            "load_timings_ms": dict(lease.load_result.metadata.get("timings_ms", {}))
            if isinstance(lease.load_result.metadata.get("timings_ms"), dict)
            else {},
        }
        quantization_mode = lease.load_result.metadata.get("quantization_mode")
        if isinstance(quantization_mode, str) and quantization_mode.strip():
            entry["quantization_mode"] = quantization_mode.strip()
        device_selection = lease.load_result.metadata.get("auto_device_selection")
        if isinstance(device_selection, dict):
            entry["auto_device_selection"] = dict(device_selection)
        return entry

    def _require_lease(
        self, *, scope_id: str, loader_node_id: str
    ) -> WorkflowModelSessionLease:
        with self._lock:
            lease = self._leases.get((scope_id, loader_node_id))
        if lease is None:
            raise ServiceConfigurationError(
                "当前 Workflow runtime 没有就绪的模型 session",
                details={
                    "scope_id": scope_id,
                    "loader_node_id": loader_node_id,
                },
            )
        return lease

    def _get_scope_lock(self, scope_id: str) -> RLock:
        """活跃持有者/等待者共用 RLock，无引用后才允许释放和重新创建。"""

        with self._lock:
            scope_lock = self._scope_locks.get(scope_id)
            if scope_lock is None:
                scope_lock = RLock()
                self._scope_locks[scope_id] = scope_lock
            return scope_lock

    def _touch_scope(self, scope_id: str) -> None:
        """更新 scope 最近使用时间，供 Preview 容量回收使用。"""

        with self._lock:
            # 没有模型 lease 的普通图不进入模型 LRU，避免每个预览会话残留键值。
            if scope_id in self._scope_last_used_monotonic:
                self._scope_last_used_monotonic[scope_id] = monotonic()

    def _remove_stale_scope_leases(
        self,
        *,
        scope_id: str,
        expected_loader_node_ids: set[str],
    ) -> tuple[WorkflowModelSessionLease, ...]:
        """移除图中已经删除或禁用的 loader lease。"""

        with self._lock:
            stale_keys = tuple(
                key
                for key in self._leases
                if key[0] == scope_id and key[1] not in expected_loader_node_ids
            )
            removed = tuple(self._leases.pop(key) for key in stale_keys)
            if not any(key[0] == scope_id for key in self._leases):
                self._scope_last_used_monotonic.pop(scope_id, None)
            return removed

    def _close_scope_in_locked_scope(self, scope_id: str) -> None:
        """调用方持有 scope lock 时移除并关闭全部 lease。"""

        with self._lock:
            keys = tuple(key for key in self._leases if key[0] == scope_id)
            leases = tuple(self._leases.pop(key) for key in keys)
            self._scope_last_used_monotonic.pop(scope_id, None)
        self._close_leases_best_effort(leases)

    @classmethod
    def _close_leases_best_effort(
        cls,
        leases: tuple[WorkflowModelSessionLease, ...],
    ) -> None:
        """逐个释放 lease；单个 Provider 失败不能阻止其余资源回收。"""

        first_error: Exception | None = None
        for lease in leases:
            try:
                cls._close_lease(lease)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                else:
                    first_error.add_note(
                        "其他模型 lease 释放失败："
                        f"loader_node_id={lease.reference.loader_node_id}, "
                        f"{type(exc).__name__}: {exc}"
                    )
        if first_error is not None:
            raise first_error

    @staticmethod
    def _close_lease(lease: WorkflowModelSessionLease) -> None:
        with lease._execution_lock:
            lease.provider.close(lease.load_result.session)


def _normalize_scope_id(scope_id: object) -> str:
    """规范化并校验 scope id。"""

    normalized_scope_id = str(scope_id or "").strip()
    if not normalized_scope_id:
        raise ServiceConfigurationError("Workflow model session scope_id 不能为空")
    return normalized_scope_id


def _build_configuration_fingerprint(
    *,
    loader_node: object,
    consumer_node_type_ids: tuple[str, ...],
) -> str:
    """构造 loader 参数和直接消费者共同决定的稳定摘要。"""

    payload = {
        "loader_node_type_id": getattr(loader_node, "node_type_id"),
        "parameters": getattr(loader_node, "parameters"),
        "consumer_node_type_ids": list(consumer_node_type_ids),
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return sha256(encoded).hexdigest()
