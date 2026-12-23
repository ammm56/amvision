"""TriggerSource 协议 adapter 生命周期监督器。"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event, RLock
from time import monotonic
from uuid import uuid4

from backend.contracts.workflows import TriggerResultContract
from backend.service.application.errors import InvalidRequestError, ServiceError
from backend.service.application.public_errors import build_error_contract
from backend.service.application.runtime.support.safe_counter import (
    SafeCounterState,
    increment_safe_counter,
    snapshot_safe_counter,
)
from backend.service.application.workflows.trigger_sources.protocol_adapter import (
    WorkflowTriggerDispatchResult,
    WorkflowTriggerEventHandler,
    WorkflowTriggerProtocolAdapter,
)
from backend.service.application.workflows.trigger_sources.trigger_event_normalizer import (
    RawTriggerEvent,
    TriggerEventNormalizer,
)
from backend.service.application.workflows.trigger_sources.workflow_submitter import (
    WorkflowSubmitter,
    WorkflowTriggerSubmitRequest,
)
from backend.service.domain.workflows.workflow_trigger_source_records import (
    WorkflowTriggerSource,
)


@dataclass(frozen=True)
class _Listener:
    """一轮监听持有一个不可替换的代次，旧适配器无法投递给重新启用的入口。"""

    supervisor: TriggerSourceSupervisor
    listener_id: str

    def handle_trigger_event(self, *, trigger_source, raw_event):
        return self.supervisor.handle_trigger_event(
            trigger_source=trigger_source, raw_event=raw_event, listener_id=self.listener_id,
        )


@dataclass
class _ManagedTriggerSourceState:
    """描述一个已交给 supervisor 管理的 TriggerSource 运行状态。

    字段：
    - trigger_source：当前管理的 TriggerSource 配置快照。
    - adapter_kind：承载该触发源的 adapter 类型。
    - adapter：承载该触发源的 adapter 实例。
    - request_count：已处理事件数量。
    - success_count：返回 accepted 或 succeeded 的事件数量。
    - error_count：失败事件数量。
    - timeout_count：超时事件数量。
    - last_triggered_at：最近一次事件发生时间。
    - last_error：最近错误消息。
    """

    trigger_source: WorkflowTriggerSource
    adapter_kind: str
    adapter: WorkflowTriggerProtocolAdapter
    listener_id: str | None = None
    request_count: SafeCounterState = field(default_factory=SafeCounterState)
    success_count: SafeCounterState = field(default_factory=SafeCounterState)
    error_count: SafeCounterState = field(default_factory=SafeCounterState)
    timeout_count: SafeCounterState = field(default_factory=SafeCounterState)
    last_triggered_at: str | None = None
    last_error: str | None = None
    last_submitted_monotonic: float | None = None


@dataclass
class _IdempotencyEntry:
    """保存一条 TriggerSource 幂等请求的 single-flight 结果。"""

    created_monotonic: float
    cache_key: tuple[str, str]
    completion_event: Event = field(default_factory=Event)
    result: WorkflowTriggerDispatchResult | None = None


class TriggerSourceSupervisor(WorkflowTriggerEventHandler):
    """管理 TriggerSource adapter 生命周期和事件提交流程。"""

    def __init__(
        self,
        *,
        adapters: dict[str, WorkflowTriggerProtocolAdapter],
        workflow_submitter: WorkflowSubmitter,
        event_normalizer: TriggerEventNormalizer | None = None,
    ) -> None:
        """初始化 TriggerSourceSupervisor。

        参数：
        - adapters：按 trigger_kind 或 adapter_kind 索引的 adapter 映射。
        - workflow_submitter：协议中立 workflow 提交器。
        - event_normalizer：可选的 TriggerEvent 标准化器。
        """

        self.adapters = dict(adapters)
        self.workflow_submitter = workflow_submitter
        self.event_normalizer = event_normalizer or TriggerEventNormalizer()
        self._states: dict[str, _ManagedTriggerSourceState] = {}
        self._idempotency_entries: dict[tuple[str, str], _IdempotencyEntry] = {}
        self._idempotency_ttl_seconds = 600.0
        self._idempotency_max_items = 4096
        self._lock = RLock()

    def start_trigger_source(self, trigger_source: WorkflowTriggerSource) -> None:
        """启动一条 TriggerSource 对应的 adapter 监听。

        参数：
        - trigger_source：要启动的 TriggerSource 配置快照。
        """

        adapter = self._resolve_adapter(trigger_source)
        with self._lock:
            if trigger_source.trigger_source_id in self._states:
                raise InvalidRequestError(
                    "TriggerSource 已由 supervisor 管理",
                    details={"trigger_source_id": trigger_source.trigger_source_id},
                )
            listener_id = uuid4().hex
            state = _ManagedTriggerSourceState(
                trigger_source=trigger_source,
                adapter_kind=adapter.adapter_kind,
                adapter=adapter,
                listener_id=listener_id,
            )
            self._states[trigger_source.trigger_source_id] = state
        try:
            adapter.start(trigger_source=trigger_source, event_handler=_Listener(self, listener_id))
        except Exception:
            with self._lock:
                if self._states.get(trigger_source.trigger_source_id) is state:
                    self._states.pop(trigger_source.trigger_source_id, None)
            raise

    def listener_identity(self, source_id: str) -> str | None:
        """只读当前监听代次。停用前立即撤销，重新启用不能继承旧就绪。"""
        with self._lock:
            state = self._states.get(source_id)
            return state.listener_id if state else None

    def stop_trigger_source(self, trigger_source_id: str) -> None:
        """停止一条 TriggerSource 对应的 adapter 监听。

        参数：
        - trigger_source_id：要停止的 TriggerSource id。
        """

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        with self._lock:
            state = self._states.get(normalized_trigger_source_id)
            if state is not None:
                state.listener_id = None
        if state is None:
            return
        state.adapter.stop(trigger_source_id=normalized_trigger_source_id)
        with self._lock:
            if self._states.get(normalized_trigger_source_id) is state:
                self._states.pop(normalized_trigger_source_id, None)

    def stop_all(self) -> None:
        """停止当前 supervisor 管理的全部 TriggerSource。"""

        with self._lock:
            trigger_source_ids = tuple(self._states.keys())
        first_error: Exception | None = None
        for trigger_source_id in trigger_source_ids:
            try:
                self.stop_trigger_source(trigger_source_id)
            except Exception as error:  # noqa: BLE001 - 必须继续清理其他 Trigger
                first_error = first_error or error
        if first_error is not None:
            raise first_error

    def supports_trigger_source(self, trigger_source: WorkflowTriggerSource) -> bool:
        """判断当前 supervisor 是否支持指定 TriggerSource 类型。

        参数：
        - trigger_source：待判断的 TriggerSource 配置快照。

        返回：
        - bool：已注册对应 adapter 时返回 True。
        """

        return trigger_source.trigger_kind in self.adapters

    def is_trigger_source_managed(self, trigger_source_id: str) -> bool:
        """判断指定 TriggerSource 是否已由 supervisor 管理。

        参数：
        - trigger_source_id：目标 TriggerSource id。

        返回：
        - bool：当前内存运行态存在时返回 True。
        """

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        with self._lock:
            return normalized_trigger_source_id in self._states

    def handle_trigger_event(
        self,
        *,
        trigger_source: WorkflowTriggerSource,
        raw_event: RawTriggerEvent,
        listener_id: str | None = None,
    ) -> WorkflowTriggerDispatchResult:
        """处理协议 adapter 送入的原始事件。

        参数：
        - trigger_source：事件所属 TriggerSource。
        - raw_event：协议 adapter 传入的原始事件。

        返回：
        - TriggerResultContract：协议中立的处理结果。
        """

        trigger_event = self.event_normalizer.normalize(trigger_source, raw_event)
        with self._lock:
            if listener_id is not None and self.listener_identity(trigger_source.trigger_source_id) != listener_id:
                raise InvalidRequestError("触发监听已经停止或更换，拒绝迟到的事件")
            state = self._get_or_create_state(trigger_source)
        increment_safe_counter(state.request_count)
        with self._lock:
            state.last_triggered_at = trigger_event.occurred_at
        idempotency_entry, is_idempotency_owner = self._begin_idempotent_request(
            trigger_source=trigger_source,
            idempotency_key=trigger_event.idempotency_key,
        )
        if idempotency_entry is not None and not is_idempotency_owner:
            return self._wait_for_idempotent_result(
                trigger_source=trigger_source,
                trigger_event_id=trigger_event.event_id,
                entry=idempotency_entry,
            )
        dispatch_result: WorkflowTriggerDispatchResult | None = None
        try:
            if self._should_debounce(trigger_source=trigger_source, state=state):
                dispatch_result = WorkflowTriggerDispatchResult(
                    trigger_result=TriggerResultContract(
                        trigger_source_id=trigger_source.trigger_source_id,
                        event_id=trigger_event.event_id,
                        state="accepted",
                        metadata={
                            "debounced": True,
                            "debounce_window_ms": trigger_source.debounce_window_ms,
                        },
                    )
                )
            else:
                dispatch_result = self.workflow_submitter.submit_event(
                    WorkflowTriggerSubmitRequest(
                        trigger_source=trigger_source,
                        trigger_event=trigger_event,
                        created_by=trigger_source.created_by,
                    )
                )
        except ServiceError as error:
            increment_safe_counter(state.error_count)
            with self._lock:
                state.last_error = error.message
            raise
        finally:
            if idempotency_entry is not None and is_idempotency_owner:
                self._complete_idempotent_request(
                    entry=idempotency_entry,
                    result=dispatch_result,
                )

        assert dispatch_result is not None
        self._record_result(state, dispatch_result.trigger_result)
        return dispatch_result

    def _begin_idempotent_request(
        self,
        *,
        trigger_source: WorkflowTriggerSource,
        idempotency_key: str | None,
    ) -> tuple[_IdempotencyEntry | None, bool]:
        """登记或复用一条幂等请求；返回 entry 和当前调用是否为 owner。"""

        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            return None, False
        cache_key = (trigger_source.trigger_source_id, idempotency_key.strip())
        now = monotonic()
        with self._lock:
            self._prune_idempotency_entries_locked(now)
            entry = self._idempotency_entries.get(cache_key)
            if entry is not None:
                return entry, False
            entry = _IdempotencyEntry(created_monotonic=now, cache_key=cache_key)
            self._idempotency_entries[cache_key] = entry
            return entry, True

    def _complete_idempotent_request(
        self,
        *,
        entry: _IdempotencyEntry,
        result: WorkflowTriggerDispatchResult | None,
    ) -> None:
        """发布幂等 owner 的结果，唤醒并发重复请求。"""

        if result is None:
            with self._lock:
                if self._idempotency_entries.get(entry.cache_key) is entry:
                    self._idempotency_entries.pop(entry.cache_key, None)
            # 先从缓存移除失败 owner，再唤醒已经拿到旧 entry 的等待者，避免新的
            # 同键请求错误复用一个没有结果的已完成 entry。
            entry.completion_event.set()
            return
        entry.result = result
        entry.completion_event.set()

    def _wait_for_idempotent_result(
        self,
        *,
        trigger_source: WorkflowTriggerSource,
        trigger_event_id: str,
        entry: _IdempotencyEntry,
    ) -> WorkflowTriggerDispatchResult:
        """等待同一幂等键的首个请求完成并返回缓存结果。"""

        timeout_seconds = float(trigger_source.reply_timeout_seconds or 30)
        if (
            not entry.completion_event.wait(timeout=timeout_seconds)
            or entry.result is None
        ):
            return WorkflowTriggerDispatchResult(
                trigger_result=TriggerResultContract(
                    trigger_source_id=trigger_source.trigger_source_id,
                    event_id=trigger_event_id,
                    state="timed_out",
                    error=build_error_contract(
                        code="operation_timeout",
                        message="等待相同 idempotency_key 的请求结果超时",
                    ),
                    metadata={"idempotent_replay": True},
                )
            )
        if (
            entry.result.prepared_trigger_result is not None
            and entry.result.prepared_trigger_result.attachments
        ):
            return WorkflowTriggerDispatchResult(
                trigger_result=TriggerResultContract(
                    trigger_source_id=trigger_source.trigger_source_id,
                    event_id=trigger_event_id,
                    state="failed",
                    workflow_run_id=entry.result.workflow_run_id,
                    error=build_error_contract(
                        code="ephemeral_attachment_replay_forbidden",
                        message="临时图片附件不能通过幂等缓存重放",
                    ),
                    metadata={"idempotent_replay": True},
                )
            )
        return WorkflowTriggerDispatchResult(
            trigger_result=entry.result.trigger_result.model_copy(
                update={
                    "event_id": trigger_event_id,
                    "metadata": {
                        **dict(entry.result.metadata),
                        "idempotent_replay": True,
                    },
                }
            ),
            prepared_trigger_result=entry.result.prepared_trigger_result,
        )

    def _should_debounce(
        self,
        *,
        trigger_source: WorkflowTriggerSource,
        state: _ManagedTriggerSourceState,
    ) -> bool:
        """按 TriggerSource 的窗口抑制紧邻重复触发。"""

        window_ms = trigger_source.debounce_window_ms
        if window_ms is None or window_ms <= 0:
            return False
        now = monotonic()
        with self._lock:
            previous = state.last_submitted_monotonic
            if previous is not None and (now - previous) * 1000.0 < float(window_ms):
                return True
            state.last_submitted_monotonic = now
            return False

    def _prune_idempotency_entries_locked(self, now: float) -> None:
        """清理过期或超出容量的幂等缓存。"""

        expired_keys = [
            key
            for key, entry in self._idempotency_entries.items()
            if entry.completion_event.is_set()
            and now - entry.created_monotonic >= self._idempotency_ttl_seconds
        ]
        for key in expired_keys:
            self._idempotency_entries.pop(key, None)
        overflow = len(self._idempotency_entries) - self._idempotency_max_items
        if overflow <= 0:
            return
        completed_items = sorted(
            (
                (key, entry)
                for key, entry in self._idempotency_entries.items()
                if entry.completion_event.is_set()
            ),
            key=lambda item: item[1].created_monotonic,
        )
        for key, _ in completed_items[:overflow]:
            self._idempotency_entries.pop(key, None)

    def get_health(self, trigger_source_id: str) -> dict[str, object]:
        """读取一条 TriggerSource 的 supervisor 运行状态。

        参数：
        - trigger_source_id：目标 TriggerSource id。

        返回：
        - dict[str, object]：运行状态和 adapter health 摘要。
        """

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        with self._lock:
            state = self._states.get(normalized_trigger_source_id)
        if state is None:
            return {
                "managed": False,
                "trigger_source_id": normalized_trigger_source_id,
            }
        adapter_health = state.adapter.get_health(
            trigger_source_id=normalized_trigger_source_id
        )
        if adapter_health.get("stop_completed") is True:
            with self._lock:
                if self._states.get(normalized_trigger_source_id) is state:
                    state.adapter.stop(trigger_source_id=normalized_trigger_source_id)
                    self._states.pop(normalized_trigger_source_id, None)
            return {"managed": False, "trigger_source_id": normalized_trigger_source_id}
        return {
            "managed": True,
            "trigger_source_id": normalized_trigger_source_id,
            "adapter_kind": state.adapter_kind,
            "last_triggered_at": state.last_triggered_at,
            "last_error": state.last_error,
            "adapter_health": adapter_health,
            **_counter_fields("request_count", state.request_count),
            **_counter_fields("success_count", state.success_count),
            **_counter_fields("error_count", state.error_count),
            **_counter_fields("timeout_count", state.timeout_count),
        }

    def _resolve_adapter(
        self, trigger_source: WorkflowTriggerSource
    ) -> WorkflowTriggerProtocolAdapter:
        """按 TriggerSource 类型选择 adapter。"""

        adapter = self.adapters.get(trigger_source.trigger_kind)
        if adapter is None:
            raise InvalidRequestError(
                "当前 TriggerSource 类型没有可用 adapter",
                details={"trigger_kind": trigger_source.trigger_kind},
            )
        return adapter

    def _get_or_create_state(
        self, trigger_source: WorkflowTriggerSource
    ) -> _ManagedTriggerSourceState:
        """读取或创建内存运行状态。"""

        with self._lock:
            state = self._states.get(trigger_source.trigger_source_id)
            if state is None:
                adapter = self._resolve_adapter(trigger_source)
                state = _ManagedTriggerSourceState(
                    trigger_source=trigger_source,
                    adapter_kind=adapter.adapter_kind,
                    adapter=adapter,
                )
                self._states[trigger_source.trigger_source_id] = state
            return state

    def _record_result(
        self, state: _ManagedTriggerSourceState, trigger_result: TriggerResultContract
    ) -> None:
        """把 TriggerResult 状态记入计数器。"""

        if trigger_result.state == "timed_out":
            increment_safe_counter(state.timeout_count)
            state.last_error = (
                trigger_result.error.message
                if trigger_result.error is not None
                else None
            )
            return
        if trigger_result.state == "failed":
            increment_safe_counter(state.error_count)
            state.last_error = (
                trigger_result.error.message
                if trigger_result.error is not None
                else None
            )
            return
        increment_safe_counter(state.success_count)
        state.last_error = None


def _counter_fields(prefix: str, counter: SafeCounterState) -> dict[str, int]:
    """把 SafeCounterState 转换为统一 health 字段。"""

    snapshot = snapshot_safe_counter(counter)
    return {
        prefix: snapshot["value"],
        f"{prefix}_rollover_count": snapshot["rollover_count"],
    }


def _require_stripped_text(value: str, field_name: str) -> str:
    """校验字符串字段非空。"""

    normalized_value = value.strip() if isinstance(value, str) else ""
    if not normalized_value:
        raise InvalidRequestError(f"{field_name} 不能为空")
    return normalized_value
