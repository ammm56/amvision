"""WorkflowTriggerSource 控制面服务。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from pydantic import ValidationError

from backend.contracts.workflows import (
    DirectoryWatchTransportConfigContract,
    HIGH_PERFORMANCE_TRIGGER_INPUT_PAYLOAD_TYPE_IDS,
    ResultMappingContract,
    WORKFLOW_TRIGGER_KINDS,
    build_workflow_trigger_source_storage_dir,
    workflow_trigger_supports_input_payload_type,
)

from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceConfigurationError,
    ServiceError,
)
from backend.service.application.workflows.input_contracts import (
    contract_for_entry,
    WORKFLOW_APP_CONTRACT_FORMAT,
)
from backend.service.application.workflows.application_lifecycle import (
    WorkflowApplicationLifecycleService,
)
from backend.service.application.workflows.resource_deletion_staging import (
    finalize_staged_workflow_resource_storage,
    restore_staged_workflow_resource_storage,
    stage_workflow_resource_storage,
)
from backend.service.application.workflows.lifecycle_resource_keys import (
    build_workflow_lifecycle_resource_key,
)
from backend.service.application.workflows.trigger_sources.contract_mapping import (
    find_unknown_result_bindings,
)
from backend.service.application.workflows.trigger_sources.output_delivery import (
    TRIGGER_RESPONSE_PLAN_METADATA_KEY,
    build_trigger_response_plan,
)
from backend.service.domain.workflows.workflow_trigger_source_records import (
    WorkflowTriggerSource,
)
from backend.service.domain.workflows.workflow_runtime_records import (
    WorkflowAppRuntime,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.integrations.directory._directory_trigger_support import (
    DIRECTORY_POLL_PROGRESS_KEY,
    DirectoryPollTriggerConfig,
    parse_directory_poll_trigger_config,
)
from backend.service.infrastructure.integrations.directory.directory_poll_progress import (
    batch_namespace,
    progress_metadata,
    read_checkpoint,
    read_scan_summary,
    save_checkpoint,
    save_scan_summary,
    scan_rules,
)

if TYPE_CHECKING:
    from backend.service.application.workflows.trigger_sources.trigger_source_supervisor import (
        TriggerSourceSupervisor,
    )
    from backend.service.application.workflows.worker.manager import (
        WorkflowRuntimeWorkerManager,
    )
    from backend.service.infrastructure.object_store.local_dataset_storage import (
        LocalDatasetStorage,
    )


_TRIGGER_KINDS = set(WORKFLOW_TRIGGER_KINDS)
_SUBMIT_MODES = {"sync", "async"}
_ACK_POLICIES = {
    "ack-after-run-created",
    "ack-after-run-finished",
}
_RESULT_MODES = {"sync-reply", "accepted-then-query", "event-only"}
_ZEROMQ_TRIGGER_KIND = "zeromq-topic"
_DIRECTORY_WATCH_TRIGGER_KIND = "directory-watch"
_DIRECTORY_POLL_TRIGGER_KIND = "directory-poll"
_CONFIGURATION_OPERATION_KEY = "configuration_operation_id"
_ZEROMQ_BIND_ENDPOINT_KEY = "bind_endpoint"
_ZEROMQ_PROCESS_CONFIG_KEYS = frozenset(
    {
        "buffer_ttl_seconds",
        "receive_hwm",
        "send_hwm",
        "max_message_size_bytes",
    }
)


@dataclass(frozen=True)
class _ValidatedRuntimeContract:
    """记录本次 Trigger 映射校验固定的 Runtime version token。"""

    workflow_runtime_revision_id: str
    workflow_app_version_id: str
    revision_generation: int
    expected_snapshot_fingerprint: str
    contract_fingerprint: str
    output_payload_types: tuple[tuple[str, str], ...]
    input_payload_types: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class WorkflowTriggerSourceCreateRequest:
    """描述创建 WorkflowTriggerSource 的请求。

    字段：
    - trigger_source_id：触发源 id。
    - project_id：所属 Project id。
    - display_name：展示名称。
    - trigger_kind：触发类型。
    - workflow_runtime_id：绑定的 WorkflowAppRuntime id。
    - expected_runtime_revision_id：提交前已核对的 Runtime revision id。
    - submit_mode：提交模式，sync 或 async。
    - enabled：创建后是否标记为启用。
    - transport_config：协议连接配置。
    - match_rule：触发匹配、过滤或去抖规则。
    - input_binding_mapping：事件到 input binding 的映射。
    - result_mapping：workflow 输出到协议回执的映射。
    - default_execution_metadata：默认执行元数据。
    - ack_policy：接收确认策略。
    - result_mode：结果回执模式。
    - reply_timeout_seconds：同步回执超时秒数。
    - debounce_window_ms：去抖窗口毫秒数。
    - idempotency_key_path：幂等键来源路径。
    - metadata：附加元数据。
    """

    trigger_source_id: str
    project_id: str
    display_name: str
    trigger_kind: str
    workflow_runtime_id: str
    submit_mode: str = "sync"
    enabled: bool = False
    transport_config: dict[str, object] | None = None
    match_rule: dict[str, object] | None = None
    input_binding_mapping: dict[str, object] | None = None
    result_mapping: dict[str, object] | None = None
    default_execution_metadata: dict[str, object] | None = None
    ack_policy: str | None = None
    result_mode: str | None = None
    reply_timeout_seconds: int | None = None
    debounce_window_ms: int | None = None
    idempotency_key_path: str | None = None
    metadata: dict[str, object] | None = None
    expected_runtime_revision_id: str | None = None
    entry_id: str | None = None


class WorkflowTriggerSourceService:
    """封装 WorkflowTriggerSource 的创建、查询和启停控制。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        trigger_source_supervisor: "TriggerSourceSupervisor | None" = None,
        dataset_storage: "LocalDatasetStorage | None" = None,
        node_catalog_registry=None,
        workflow_runtime_worker_manager: "WorkflowRuntimeWorkerManager | None" = None,
        local_shared_default_reply_timeout_seconds: int = 30,
        local_shared_response_ack_timeout_seconds: float = 30.0,
    ) -> None:
        """初始化 WorkflowTriggerSourceService。

        参数：
        - session_factory：数据库 SessionFactory。
        - trigger_source_supervisor：可选的 TriggerSource 运行期 supervisor。
        - dataset_storage：版本化 Runtime contract snapshot 存储。
        - workflow_runtime_worker_manager：与 Runtime 选版共享的生命周期锁管理器。
        """

        self.session_factory = session_factory
        self.trigger_source_supervisor = trigger_source_supervisor
        self.dataset_storage = dataset_storage
        self.node_catalog_registry = node_catalog_registry
        self.workflow_runtime_worker_manager = workflow_runtime_worker_manager
        if local_shared_default_reply_timeout_seconds <= 0:
            raise ValueError("local_shared_default_reply_timeout_seconds 必须大于 0")
        self.local_shared_default_reply_timeout_seconds = (
            local_shared_default_reply_timeout_seconds
        )
        if local_shared_response_ack_timeout_seconds <= 0:
            raise ValueError("local_shared_response_ack_timeout_seconds 必须大于 0")
        self.local_shared_response_ack_timeout_seconds = (
            local_shared_response_ack_timeout_seconds
        )
        self.application_lifecycle = (
            WorkflowApplicationLifecycleService(
                session_factory=session_factory,
                dataset_storage=dataset_storage,
            )
            if dataset_storage is not None
            else None
        )

    def create_trigger_source(
        self,
        request: WorkflowTriggerSourceCreateRequest,
        *,
        created_by: str | None,
    ) -> WorkflowTriggerSource:
        """创建一条 WorkflowTriggerSource。"""

        normalized_request = self._normalize_create_request(request)
        with self._project_control_mutation(
            project_id=normalized_request.project_id,
            trigger_source_id=normalized_request.trigger_source_id,
        ):
            attempt_id = (
                normalized_request.metadata.get("creation_request_id")
                if normalized_request.metadata
                else None
            )
            if isinstance(attempt_id, str) and _is_creation_attempt_id(attempt_id):
                if (
                    self._read_creation_receipt(
                        normalized_request.project_id,
                        normalized_request.trigger_source_id,
                        attempt_id,
                        created_by,
                    )
                    is not None
                ):
                    raise ResourceConflictError(
                        "原创建请求已确认结束，请重新保存。",
                        details={"reason": "trigger_creation_attempt_closed"},
                    )
            with self._runtime_lifecycle_guard(normalized_request.workflow_runtime_id):
                return self._create_trigger_source_locked(
                    normalized_request,
                    created_by=created_by,
                )

    def resolve_creation_attempt(
        self, *, project_id: str, source_id: str, attempt_id: str, principal_id: str
    ) -> tuple[str, str, WorkflowTriggerSource | None]:
        """在创建锁内确认原请求结果，缺少记录时阻止同一迟到请求写入。"""

        project_id = _require_stripped_text(project_id, "project_id")
        source_id = _require_stripped_text(source_id, "trigger_source_id")
        if not _is_creation_attempt_id(attempt_id):
            raise InvalidRequestError("创建请求标识无效")
        with self._project_control_mutation(
            project_id=project_id, trigger_source_id=source_id
        ):
            with self._open_unit_of_work() as unit_of_work:
                source = unit_of_work.workflow_trigger_sources.get_trigger_source(
                    source_id
                )
            checked_at = _now_isoformat()
            if (
                source is not None
                and source.project_id == project_id
                and source.created_by == principal_id
                and source.metadata.get("creation_request_id") == attempt_id
            ):
                return "created", checked_at, source
            receipt = self._read_creation_receipt(
                project_id, source_id, attempt_id, principal_id
            )
            if receipt is None:
                storage = self.dataset_storage
                if storage is None:
                    raise ServiceConfigurationError("创建结果核对缺少本地对象存储")
                storage.write_json(
                    _closed_creation_attempt_path(
                        project_id, source_id, attempt_id, principal_id
                    ),
                    {"state": "not_created", "closed_at": checked_at},
                )
            return receipt or "not_created", checked_at, None

    def _read_creation_receipt(
        self, project_id: str, source_id: str, attempt_id: str, principal_id: str | None
    ) -> str | None:
        """读取原创建请求已结束的记录。"""

        storage = self.dataset_storage
        if storage is None:
            raise ServiceConfigurationError("创建结果核对缺少本地对象存储")
        try:
            receipt = storage.read_json(
                _closed_creation_attempt_path(
                    project_id, source_id, attempt_id, principal_id
                )
            )
        except FileNotFoundError:
            return None
        if not isinstance(receipt, dict) or receipt.get("state") not in (
            "not_created",
            "removed",
        ):
            raise ServiceConfigurationError("无法读取原创建请求的确认记录")
        return receipt["state"]

    def list_available_trigger_kinds(self) -> list[str]:
        """返回当前服务已注册且可创建的触发协议。"""

        return _list_available_adapter_keys(self.trigger_source_supervisor)

    def update_trigger_configuration(
        self,
        trigger_source_id: str,
        *,
        expected_updated_at: str,
        expected_runtime_revision_id: str,
        operation_id: str,
        display_name: str,
        transport_config: dict[str, object],
        input_binding_mapping: dict[str, object],
        result_mapping: dict[str, object],
        default_execution_metadata: dict[str, object],
        result_mode: str,
        reply_timeout_seconds: int | None,
        rescan_confirmed: bool,
        updated_by: str,
        match_rule: dict[str, object] | None = None,
        workflow_runtime_id: str | None = None,
        entry_id: str | None = None,
    ) -> WorkflowTriggerSource:
        """保存已确认停用的入口配置，使用入口更新时间和实例版本防止覆盖。"""

        current = self.get_trigger_source(trigger_source_id)
        target_runtime_id = workflow_runtime_id or current.workflow_runtime_id
        with (
            self._project_control_mutation(
                project_id=current.project_id, trigger_source_id=trigger_source_id
            ),
            self._runtime_lifecycle_guard(target_runtime_id),
            self._open_unit_of_work() as unit_of_work,
        ):
            source = self._check_configuration_update(
                unit_of_work, trigger_source_id, expected_updated_at, operation_id
            )
            if source.metadata.get(_CONFIGURATION_OPERATION_KEY) == operation_id:
                return source
            if match_rule is not None and source.trigger_kind != "plc-register":
                raise InvalidRequestError("仅 PLC 触发入口支持编辑匹配条件")
            if target_runtime_id != source.workflow_runtime_id and (
                workflow_runtime_id is None
                or unit_of_work.workflow_runtime.get_workflow_app_runtime(
                    source.workflow_runtime_id
                )
                is not None
            ):
                raise ResourceConflictError(
                    "原运行实例仍存在，不能修改入口关联。",
                    details={"reason": "trigger_runtime_rebind_not_allowed"},
                )
            runtime = unit_of_work.workflow_runtime.get_visible_workflow_app_runtime(
                target_runtime_id, visible_project_ids=(source.project_id,)
            )
            if (
                runtime is None
                or runtime.revision_generation <= 0
                or (runtime.desired_revision_id or runtime.active_revision_id)
                != expected_runtime_revision_id
            ):
                raise ResourceConflictError(
                    "运行实例的版本已变化，请刷新输入输出定义后再保存。",
                    details={"reason": "trigger_runtime_revision_changed"},
                )
            configuration = self._normalize_create_request(
                WorkflowTriggerSourceCreateRequest(
                    trigger_source_id=source.trigger_source_id,
                    project_id=source.project_id,
                    workflow_runtime_id=target_runtime_id,
                    entry_id=entry_id,
                    trigger_kind=source.trigger_kind,
                    display_name=display_name,
                    submit_mode=source.submit_mode,
                    transport_config=transport_config,
                    match_rule=source.match_rule if match_rule is None else match_rule,
                    input_binding_mapping=input_binding_mapping,
                    result_mapping=result_mapping,
                    default_execution_metadata=default_execution_metadata,
                    ack_policy=source.ack_policy,
                    result_mode=result_mode,
                    reply_timeout_seconds=reply_timeout_seconds,
                    debounce_window_ms=source.debounce_window_ms,
                    idempotency_key_path=source.idempotency_key_path,
                )
            )
            mappings = dict(configuration.input_binding_mapping or {})
            results = dict(configuration.result_mapping or {})
            validated = self._validate_runtime_version_contract(
                unit_of_work=unit_of_work,
                workflow_runtime=runtime,
                entry_id=configuration.entry_id,
                trigger_kind=source.trigger_kind,
                input_binding_mapping=mappings,
                result_mapping=results,
                result_mode=configuration.result_mode,
                require_active=False,
            )
            self._validate_trigger_source_resource_binding(
                unit_of_work=unit_of_work,
                version_id=validated.workflow_app_version_id,
                request=configuration,
                existing_trigger_source_id=source.trigger_source_id,
            )
            updated = replace(
                source,
                workflow_runtime_id=target_runtime_id,
                display_name=configuration.display_name,
                entry_id=configuration.entry_id,
                transport_config=dict(configuration.transport_config or {}),
                match_rule=dict(configuration.match_rule or {}),
                input_binding_mapping=mappings,
                result_mapping=results,
                default_execution_metadata=dict(
                    configuration.default_execution_metadata or {}
                ),
                result_mode=configuration.result_mode,
                reply_timeout_seconds=configuration.reply_timeout_seconds,
            )
            metadata = _with_validated_trigger_configuration(
                {
                    **source.metadata,
                    "application_id": runtime.application_id,
                    "runtime_display_name": runtime.display_name,
                },
                validated,
                trigger_source_id=source.trigger_source_id,
                trigger_kind=source.trigger_kind,
                workflow_runtime_id=target_runtime_id,
                submit_mode=source.submit_mode,
                result_mode=configuration.result_mode,
                ack_policy=source.ack_policy,
                reply_timeout_seconds=configuration.reply_timeout_seconds,
                response_ack_timeout_seconds=(
                    self.local_shared_response_ack_timeout_seconds
                    if source.trigger_kind == "local-shared-memory"
                    else None
                ),
                result_mapping=results,
            )
            if source.trigger_kind == _DIRECTORY_POLL_TRIGGER_KIND:
                old_config = self._directory_poll_config(source)
                new_config = self._directory_poll_config(updated)
                before, after = scan_rules(old_config), scan_rules(new_config)
                changes = {
                    key: {"before": value, "after": after[key]}
                    for key, value in before.items()
                    if value != after[key]
                }
                if changes:
                    if not rescan_confirmed:
                        progress = self.get_directory_poll_progress(source)
                        raise ResourceConflictError(
                            "扫描规则已变更，请确认进度处理方式。",
                            details={
                                "reason": "directory_poll_rules_changed",
                                "changes": changes,
                                "recorded_count": progress["recorded_count"],
                            },
                        )
                    metadata[DIRECTORY_POLL_PROGRESS_KEY] = {
                        "epoch": uuid4().hex,
                        "action": "rescan",
                        "operation_id": operation_id,
                    }
            metadata[_CONFIGURATION_OPERATION_KEY] = operation_id
            updated = replace(
                updated,
                updated_at=_now_isoformat(),
                metadata=_with_resource_updated_by(metadata, updated_by),
            )
            unit_of_work.workflow_trigger_sources.save_trigger_source(updated)
            unit_of_work.commit()
            return updated

    def _check_configuration_update(
        self,
        unit_of_work: SqlAlchemyUnitOfWork,
        source_id: str,
        expected_updated_at: str,
        operation_id: str,
    ) -> WorkflowTriggerSource:
        """在写入锁内复核版本与停用状态。"""

        source = unit_of_work.workflow_trigger_sources.get_trigger_source(source_id)
        if source is None:
            raise ResourceNotFoundError("请求的 WorkflowTriggerSource 不存在")
        self._require_confirmed_stopped(source)
        if (
            source.updated_at != expected_updated_at
            and source.metadata.get(_CONFIGURATION_OPERATION_KEY) != operation_id
        ):
            raise ResourceConflictError(
                "触发入口配置已变化，请先查看最新配置。",
                details={"reason": "trigger_configuration_changed"},
            )
        return source

    def _directory_poll_config(
        self, source: WorkflowTriggerSource
    ) -> DirectoryPollTriggerConfig:
        """读取入口的轮询配置，允许诊断已无法访问的源目录。"""

        if source.trigger_kind != _DIRECTORY_POLL_TRIGGER_KIND:
            raise InvalidRequestError("仅目录轮询入口支持扫描进度")
        if self.dataset_storage is None:
            raise ServiceConfigurationError("目录轮询进度缺少本地对象存储")
        return parse_directory_poll_trigger_config(
            trigger_source=source,
            dataset_storage_root_dir=self.dataset_storage.root_dir,
            require_directory=False,
        )

    def get_directory_poll_progress(
        self, source: WorkflowTriggerSource
    ) -> dict[str, object]:
        """读取轮询状态、最近完成的扫描和可恢复进度。"""

        config = self._directory_poll_config(source)
        source_id = source.trigger_source_id
        supervisor = self.trigger_source_supervisor
        health = supervisor.get_health(source_id) if supervisor else {"managed": False}
        adapter = health.get("adapter_health")
        live = adapter if isinstance(adapter, dict) else {}
        summary = live.get("last_scan") or read_scan_summary(config)
        state, checkpoint = "disabled", {}
        backup_state, backup = "missing", {}
        progress = progress_metadata(source.metadata)
        if config.persist_checkpoint:
            state, checkpoint = read_checkpoint(config, source_id, allow_legacy=True)
            if state != "ready":
                backup_state, backup = read_checkpoint(config, source_id, backup=True)
            if (
                state == "missing"
                and not summary
                and backup_state == "missing"
                and progress.get("initialized") is not True
            ):
                state = "initial"
        recorded = checkpoint or backup
        return {
            "state": state,
            "updated_at": source.updated_at,
            "enabled": source.enabled,
            "confirmed_stopped": self._is_confirmed_stopped(source, health),
            "scanning": live.get("scanning") is True,
            "last_scan": summary or None,
            "last_error": live.get("last_error"),
            "checkpoint_path": str(config.checkpoint_path) if config.persist_checkpoint else None,
            "checkpoint_sequence": recorded.get("sequence_id"),
            "checkpoint_from_backup": not checkpoint and bool(backup),
            "recorded_count": len(recorded["seen_identity_keys"]) if recorded else None,
            "checkpoint_updated_at": recorded.get("updated_at"),
            "restore_available": state in {"missing", "invalid", "incompatible"}
            and backup_state == "ready",
            "operation": progress if "operation_id" in progress else None,
        }

    def change_directory_poll_progress(
        self,
        source_id: str,
        *,
        expected_updated_at: str,
        operation_id: str,
        action: str,
        updated_by: str,
    ) -> dict[str, object]:
        """恢复同入口同规则的备份，或清空进度以便下次启用时重新扫描。"""

        current = self.get_trigger_source(source_id)
        with (
            self._project_control_mutation(
                project_id=current.project_id, trigger_source_id=source_id
            ),
            self._runtime_lifecycle_guard(current.workflow_runtime_id),
            self._open_unit_of_work() as unit_of_work,
        ):
            source = self._check_configuration_update(
                unit_of_work, source_id, expected_updated_at, operation_id
            )
            if source.metadata.get(_CONFIGURATION_OPERATION_KEY) == operation_id:
                return self.get_directory_poll_progress(source)
            config = self._directory_poll_config(source)
            if not config.persist_checkpoint:
                raise ResourceConflictError("当前入口未启用扫描进度保存。")
            progress = {"epoch": uuid4().hex, "action": action, "operation_id": operation_id}
            if action == "restore":
                progress.update(
                    batch_namespace=batch_namespace(progress_metadata(source.metadata)),
                    initialized=True,
                )
            updated = replace(
                source,
                updated_at=_now_isoformat(),
                metadata=_with_resource_updated_by(
                    {
                        **source.metadata,
                        _CONFIGURATION_OPERATION_KEY: operation_id,
                        DIRECTORY_POLL_PROGRESS_KEY: progress,
                    },
                    updated_by,
                ),
            )
            if action == "restore":
                state, _ = read_checkpoint(config, source_id, allow_legacy=True)
                backup_state, payload = read_checkpoint(config, source_id, backup=True)
                if state == "ready" or backup_state != "ready":
                    raise ResourceConflictError("没有可用于当前规则的扫描进度备份。")
                target = self._directory_poll_config(updated)
                save_checkpoint(
                    target,
                    source_id,
                    payload["sequence_id"],
                    set(payload["seen_identity_keys"]),
                )
                summary = read_scan_summary(config)
                if summary:
                    save_scan_summary(target, summary)
            unit_of_work.workflow_trigger_sources.save_trigger_source(updated)
            unit_of_work.commit()
            return self.get_directory_poll_progress(updated)

    def _create_trigger_source_locked(
        self,
        request: WorkflowTriggerSourceCreateRequest,
        *,
        created_by: str | None,
    ) -> WorkflowTriggerSource:
        """在 Runtime 生命周期锁内创建 TriggerSource。"""

        with self._open_unit_of_work() as unit_of_work:
            existing_trigger_source = (
                unit_of_work.workflow_trigger_sources.get_trigger_source(
                    request.trigger_source_id
                )
            )
            if existing_trigger_source is not None:
                raise InvalidRequestError(
                    "trigger_source_id 已存在",
                    details={"trigger_source_id": request.trigger_source_id},
                )
            workflow_runtime = (
                unit_of_work.workflow_runtime.get_visible_workflow_app_runtime(
                    request.workflow_runtime_id,
                    visible_project_ids=(request.project_id,),
                )
            )
            if workflow_runtime is None:
                raise ResourceNotFoundError(
                    "绑定的 WorkflowAppRuntime 不存在",
                    details={"workflow_runtime_id": request.workflow_runtime_id},
                )
            if request.expected_runtime_revision_id is not None:
                current_revision_id = (
                    workflow_runtime.active_revision_id
                    if request.enabled
                    else (
                        workflow_runtime.desired_revision_id
                        or workflow_runtime.active_revision_id
                    )
                )
                if (
                    current_revision_id != request.expected_runtime_revision_id
                    or workflow_runtime.revision_generation <= 0
                ):
                    raise ResourceConflictError(
                        "运行实例的版本已变化，请刷新输入输出定义后再保存。",
                        details={"reason": "trigger_runtime_revision_changed"},
                    )
                if request.trigger_kind not in self.list_available_trigger_kinds():
                    raise ResourceConflictError(
                        "当前服务未提供该触发协议。",
                        details={"reason": "trigger_protocol_unavailable"},
                    )
            if request.enabled and workflow_runtime.observed_state != "running":
                raise InvalidRequestError(
                    "启用 TriggerSource 前必须先启动绑定的 WorkflowAppRuntime",
                    details={
                        "trigger_source_id": request.trigger_source_id,
                        "workflow_runtime_id": workflow_runtime.workflow_runtime_id,
                        "observed_state": workflow_runtime.observed_state,
                    },
                )
            input_binding_mapping = dict(request.input_binding_mapping or {})
            validated_contract = self._validate_runtime_version_contract(
                unit_of_work=unit_of_work,
                workflow_runtime=workflow_runtime,
                entry_id=request.entry_id,
                trigger_kind=request.trigger_kind,
                input_binding_mapping=input_binding_mapping,
                result_mapping=request.result_mapping or {},
                result_mode=request.result_mode,
                require_active=request.enabled,
            )
            self._validate_trigger_source_resource_binding(
                unit_of_work=unit_of_work,
                version_id=validated_contract.workflow_app_version_id,
                request=request,
                existing_trigger_source_id=None,
            )

            now = _now_isoformat()
            desired_state = "running" if request.enabled else "stopped"
            trigger_source = WorkflowTriggerSource(
                trigger_source_id=request.trigger_source_id,
                project_id=request.project_id,
                display_name=request.display_name,
                entry_id=request.entry_id,
                trigger_kind=request.trigger_kind,
                workflow_runtime_id=request.workflow_runtime_id,
                submit_mode=request.submit_mode,
                enabled=request.enabled,
                desired_state=desired_state,
                observed_state="stopped",
                transport_config=dict(request.transport_config or {}),
                match_rule=dict(request.match_rule or {}),
                input_binding_mapping=input_binding_mapping,
                result_mapping=dict(request.result_mapping or {}),
                default_execution_metadata=dict(
                    request.default_execution_metadata or {}
                ),
                ack_policy=request.ack_policy,
                result_mode=request.result_mode,
                reply_timeout_seconds=request.reply_timeout_seconds,
                debounce_window_ms=request.debounce_window_ms,
                idempotency_key_path=request.idempotency_key_path,
                health_summary=_build_adapter_pending_health_summary(),
                metadata=_with_resource_updated_by(
                    _with_validated_trigger_configuration(
                        {
                            key: value for key, value in (request.metadata or {}).items()
                            if key not in {DIRECTORY_POLL_PROGRESS_KEY, _CONFIGURATION_OPERATION_KEY}
                        },
                        validated_contract,
                        trigger_source_id=request.trigger_source_id,
                        trigger_kind=request.trigger_kind,
                        workflow_runtime_id=request.workflow_runtime_id,
                        submit_mode=request.submit_mode,
                        result_mode=request.result_mode,
                        ack_policy=request.ack_policy,
                        reply_timeout_seconds=request.reply_timeout_seconds,
                        response_ack_timeout_seconds=(
                            self.local_shared_response_ack_timeout_seconds
                            if request.trigger_kind == "local-shared-memory"
                            else None
                        ),
                        result_mapping=dict(request.result_mapping or {}),
                    ),
                    created_by,
                ),
                created_at=now,
                updated_at=now,
                created_by=_normalize_optional_str(created_by),
            )
            unit_of_work.workflow_trigger_sources.save_trigger_source(trigger_source)
            unit_of_work.commit()
        if request.enabled:
            return self._start_trigger_source_if_supported(
                trigger_source,
                raise_on_error=True,
            )
        return trigger_source

    def list_trigger_sources(
        self,
        *,
        project_id: str,
        workflow_runtime_id: str | None = None,
    ) -> tuple[WorkflowTriggerSource, ...]:
        """按 Project id 和可选 Runtime id 列出 WorkflowTriggerSource。"""

        normalized_project_id = _require_stripped_text(project_id, "project_id")
        with self._open_unit_of_work() as unit_of_work:
            if workflow_runtime_id is not None:
                normalized_runtime_id = _require_stripped_text(
                    workflow_runtime_id,
                    "workflow_runtime_id",
                )
                return tuple(
                    item
                    for item in unit_of_work.workflow_trigger_sources.list_trigger_sources_by_runtime(
                        normalized_runtime_id
                    )
                    if item.project_id == normalized_project_id
                )
            return unit_of_work.workflow_trigger_sources.list_trigger_sources(
                normalized_project_id
            )

    def get_trigger_source(self, trigger_source_id: str) -> WorkflowTriggerSource:
        """按 id 读取一条 WorkflowTriggerSource。"""

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        with self._open_unit_of_work() as unit_of_work:
            trigger_source = unit_of_work.workflow_trigger_sources.get_trigger_source(
                normalized_trigger_source_id
            )
        if trigger_source is None:
            raise ResourceNotFoundError(
                "请求的 WorkflowTriggerSource 不存在",
                details={"trigger_source_id": normalized_trigger_source_id},
            )
        return trigger_source

    def get_visible_trigger_source(
        self,
        trigger_source_id: str,
        *,
        visible_project_ids: tuple[str, ...],
    ) -> WorkflowTriggerSource:
        """按公开调用方的 Project 可见范围读取 TriggerSource。"""

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        with self._open_unit_of_work() as unit_of_work:
            trigger_source = (
                unit_of_work.workflow_trigger_sources.get_visible_trigger_source(
                    normalized_trigger_source_id,
                    visible_project_ids=visible_project_ids,
                )
            )
        if trigger_source is None:
            raise ResourceNotFoundError(
                "请求的 WorkflowTriggerSource 不存在",
                details={"trigger_source_id": normalized_trigger_source_id},
            )
        return trigger_source

    def enable_trigger_source(
        self,
        trigger_source_id: str,
        *,
        updated_by: str | None = None,
    ) -> WorkflowTriggerSource:
        """启用一条 WorkflowTriggerSource。"""

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        trigger_source = self.get_trigger_source(normalized_trigger_source_id)
        with self._project_control_mutation(
            project_id=trigger_source.project_id,
            trigger_source_id=trigger_source.trigger_source_id,
        ):
            with self._runtime_lifecycle_guard(trigger_source.workflow_runtime_id):
                return self._enable_trigger_source_locked(
                    normalized_trigger_source_id,
                    updated_by=updated_by,
                )

    def _enable_trigger_source_locked(
        self,
        trigger_source_id: str,
        *,
        updated_by: str | None,
    ) -> WorkflowTriggerSource:
        """在 Runtime 生命周期锁内重新读取并启用 TriggerSource。"""

        with self._open_unit_of_work() as unit_of_work:
            trigger_source = unit_of_work.workflow_trigger_sources.get_trigger_source(
                trigger_source_id
            )
            if trigger_source is None:
                raise ResourceNotFoundError(
                    "请求的 WorkflowTriggerSource 不存在",
                    details={"trigger_source_id": trigger_source_id},
                )
            if not trigger_source.enabled:
                self._require_confirmed_stopped(trigger_source)
            workflow_runtime = unit_of_work.workflow_runtime.get_workflow_app_runtime(
                trigger_source.workflow_runtime_id
            )
            if workflow_runtime is None:
                raise ResourceNotFoundError(
                    "绑定的 WorkflowAppRuntime 不存在",
                    details={"workflow_runtime_id": trigger_source.workflow_runtime_id},
                )
            if workflow_runtime.observed_state != "running":
                raise InvalidRequestError(
                    "启用 TriggerSource 前必须先启动绑定的 WorkflowAppRuntime",
                    details={
                        "trigger_source_id": trigger_source_id,
                        "workflow_runtime_id": workflow_runtime.workflow_runtime_id,
                        "observed_state": workflow_runtime.observed_state,
                    },
                )
            validated_contract = self._validate_runtime_version_contract(
                unit_of_work=unit_of_work,
                workflow_runtime=workflow_runtime,
                entry_id=trigger_source.entry_id,
                trigger_kind=trigger_source.trigger_kind,
                input_binding_mapping=dict(trigger_source.input_binding_mapping),
                result_mapping=trigger_source.result_mapping,
                result_mode=trigger_source.result_mode,
                require_active=True,
            )
            self._validate_trigger_source_resource_binding(
                unit_of_work=unit_of_work,
                version_id=validated_contract.workflow_app_version_id,
                request=WorkflowTriggerSourceCreateRequest(
                    trigger_source_id=trigger_source.trigger_source_id,
                    project_id=trigger_source.project_id,
                    display_name=trigger_source.display_name,
                    entry_id=trigger_source.entry_id,
                    trigger_kind=trigger_source.trigger_kind,
                    workflow_runtime_id=trigger_source.workflow_runtime_id,
                    submit_mode=trigger_source.submit_mode,
                    enabled=True,
                    transport_config=dict(trigger_source.transport_config),
                    match_rule=dict(trigger_source.match_rule),
                    input_binding_mapping=dict(trigger_source.input_binding_mapping),
                    result_mapping=dict(trigger_source.result_mapping),
                    default_execution_metadata=dict(
                        trigger_source.default_execution_metadata
                    ),
                    ack_policy=trigger_source.ack_policy,
                    result_mode=trigger_source.result_mode,
                    reply_timeout_seconds=trigger_source.reply_timeout_seconds,
                    debounce_window_ms=trigger_source.debounce_window_ms,
                    idempotency_key_path=trigger_source.idempotency_key_path,
                    metadata=dict(trigger_source.metadata),
                ),
                existing_trigger_source_id=trigger_source.trigger_source_id,
            )
            updated_source = replace(
                trigger_source,
                enabled=True,
                desired_state="running",
                observed_state="stopped",
                last_error=None,
                health_summary=_build_adapter_pending_health_summary(),
                updated_at=_now_isoformat(),
                metadata=_with_resource_updated_by(
                    _with_validated_trigger_configuration(
                        dict(trigger_source.metadata),
                        validated_contract,
                        trigger_source_id=trigger_source.trigger_source_id,
                        trigger_kind=trigger_source.trigger_kind,
                        workflow_runtime_id=trigger_source.workflow_runtime_id,
                        submit_mode=trigger_source.submit_mode,
                        result_mode=trigger_source.result_mode,
                        ack_policy=trigger_source.ack_policy,
                        reply_timeout_seconds=trigger_source.reply_timeout_seconds,
                        response_ack_timeout_seconds=(
                            self.local_shared_response_ack_timeout_seconds
                            if trigger_source.trigger_kind == "local-shared-memory"
                            else None
                        ),
                        result_mapping=dict(trigger_source.result_mapping),
                    ),
                    updated_by,
                ),
            )
            unit_of_work.workflow_trigger_sources.save_trigger_source(updated_source)
            unit_of_work.commit()
        return self._start_trigger_source_if_supported(
            updated_source,
            raise_on_error=True,
        )

    def disable_trigger_source(
        self,
        trigger_source_id: str,
        *,
        updated_by: str | None = None,
    ) -> WorkflowTriggerSource:
        """停用一条 WorkflowTriggerSource。"""

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        trigger_source = self.get_trigger_source(normalized_trigger_source_id)
        with self._project_control_mutation(
            project_id=trigger_source.project_id,
            trigger_source_id=trigger_source.trigger_source_id,
        ):
            with self._runtime_lifecycle_guard(trigger_source.workflow_runtime_id):
                return self._disable_trigger_source_locked(
                    normalized_trigger_source_id,
                    updated_by=updated_by,
                )

    def _disable_trigger_source_locked(
        self,
        trigger_source_id: str,
        *,
        updated_by: str | None,
    ) -> WorkflowTriggerSource:
        """在 Runtime 生命周期锁内停用 TriggerSource 及 adapter。"""

        with self._open_unit_of_work() as unit_of_work:
            trigger_source = unit_of_work.workflow_trigger_sources.get_trigger_source(
                trigger_source_id
            )
            if trigger_source is None:
                raise ResourceNotFoundError(
                    "请求的 WorkflowTriggerSource 不存在",
                    details={"trigger_source_id": trigger_source_id},
                )
            updated_source = replace(
                trigger_source,
                enabled=False,
                desired_state="stopped",
                observed_state="stopped",
                health_summary=_build_adapter_pending_health_summary(),
                updated_at=_now_isoformat(),
                metadata=_with_resource_updated_by(
                    dict(trigger_source.metadata),
                    updated_by,
                ),
            )
            unit_of_work.workflow_trigger_sources.save_trigger_source(updated_source)
            unit_of_work.commit()
        return self._stop_trigger_source_if_supported(updated_source)

    def delete_trigger_source(
        self, trigger_source_id: str, *, require_stopped: bool = False
    ) -> None:
        """删除一条 WorkflowTriggerSource。

        参数：
        - trigger_source_id：目标 TriggerSource id。
        - require_stopped：删除前确认入口已停用，且适配器已经停止。
        """

        normalized_trigger_source_id = _require_stripped_text(
            trigger_source_id, "trigger_source_id"
        )
        trigger_source = self.get_trigger_source(normalized_trigger_source_id)
        with self._project_control_mutation(
            project_id=trigger_source.project_id,
            trigger_source_id=trigger_source.trigger_source_id,
        ):
            with self._runtime_lifecycle_guard(trigger_source.workflow_runtime_id):
                self._delete_trigger_source_locked(
                    normalized_trigger_source_id, require_stopped=require_stopped
                )

    def _delete_trigger_source_locked(
        self, trigger_source_id: str, *, require_stopped: bool
    ) -> None:
        """在 Runtime 生命周期锁内检查或停止 adapter，再删除 TriggerSource。"""

        if self.dataset_storage is None:
            raise ServiceConfigurationError(
                "删除 WorkflowTriggerSource 缺少本地对象存储"
            )
        with self._open_unit_of_work() as unit_of_work:
            trigger_source = unit_of_work.workflow_trigger_sources.get_trigger_source(
                trigger_source_id
            )
            if trigger_source is None:
                raise ResourceNotFoundError(
                    "请求的 WorkflowTriggerSource 不存在",
                    details={"trigger_source_id": trigger_source_id},
                )
        if require_stopped:
            self._require_confirmed_stopped(trigger_source)
        attempt_id = trigger_source.metadata.get("creation_request_id")
        if isinstance(attempt_id, str) and _is_creation_attempt_id(attempt_id):
            self.dataset_storage.write_json(
                _closed_creation_attempt_path(
                    trigger_source.project_id, trigger_source_id, attempt_id, trigger_source.created_by,
                ),
                {"state": "removed", "closed_at": _now_isoformat()},
            )
        if not require_stopped:
            # adapter 停止可能等待传输线程退出，不能在此期间占用数据库事务。
            self._stop_trigger_source_runtime_if_supported(trigger_source)
        staging = stage_workflow_resource_storage(
            dataset_storage=self.dataset_storage,
            operation_id=f"workflow-trigger-delete-{uuid4().hex}",
            resource_kind="workflow-trigger",
            resource_id=trigger_source_id,
            source_paths=(
                build_workflow_trigger_source_storage_dir(trigger_source_id),
            ),
            metadata={
                "project_id": trigger_source.project_id,
                "workflow_runtime_id": trigger_source.workflow_runtime_id,
            },
        )
        try:
            with self._open_unit_of_work() as unit_of_work:
                deleted = unit_of_work.workflow_trigger_sources.delete_trigger_source(
                    trigger_source_id
                )
                if not deleted:
                    raise ResourceNotFoundError(
                        "请求的 WorkflowTriggerSource 不存在",
                        details={"trigger_source_id": trigger_source_id},
                    )
                unit_of_work.commit()
        except Exception:
            restore_staged_workflow_resource_storage(
                dataset_storage=self.dataset_storage,
                staging=staging,
            )
            if trigger_source.enabled:
                self._start_trigger_source_if_supported(
                    trigger_source,
                    raise_on_error=False,
                )
            raise
        finalize_staged_workflow_resource_storage(
            dataset_storage=self.dataset_storage,
            staging=staging,
        )

    def _is_confirmed_stopped(
        self, trigger_source: WorkflowTriggerSource, health: dict[str, object]
    ) -> bool:
        """确认入口已停用，且没有仍由 supervisor 管理的监听。"""

        return (
            not trigger_source.enabled
            and trigger_source.desired_state == "stopped"
            and trigger_source.observed_state == "stopped"
            and health.get("managed") is False
        )

    def _require_confirmed_stopped(
        self, trigger_source: WorkflowTriggerSource
    ) -> None:
        """操作前复核持久化状态和适配器运行状态。"""

        supervisor = self.trigger_source_supervisor
        health = supervisor.get_health(trigger_source.trigger_source_id) if supervisor else {"managed": False}
        if self._is_confirmed_stopped(trigger_source, health):
            return
        raise ResourceConflictError(
            "触发入口仍在运行或状态待确认，请先停用并确认状态。",
            details={
                "trigger_source_id": trigger_source.trigger_source_id,
                "reason": "trigger_source_not_confirmed_stopped",
            },
        )

    def get_trigger_source_health(self, trigger_source_id: str) -> dict[str, object]:
        """读取 TriggerSource 的健康摘要。"""

        return self.build_trigger_source_health(
            self.get_trigger_source(trigger_source_id)
        )

    def build_trigger_source_health(
        self, trigger_source: WorkflowTriggerSource
    ) -> dict[str, object]:
        """根据已读取的入口记录查询实时状态，避免再次读取数据库。"""

        live_health_summary = self._build_live_health_summary(trigger_source)
        health_summary = live_health_summary or dict(trigger_source.health_summary)
        if trigger_source.last_error and health_summary.get("recent_error") is None:
            health_summary["recent_error"] = trigger_source.health_summary.get("recent_error")
        observed_state = trigger_source.observed_state
        if (
            live_health_summary is not None
            and live_health_summary["adapter_running"] is True
        ):
            observed_state = "running" if trigger_source.enabled else "stopping"
        elif not trigger_source.enabled and live_health_summary is not None:
            supervisor_health = live_health_summary["supervisor"]
            if isinstance(supervisor_health, dict) and supervisor_health.get("managed") is True:
                observed_state = "stopping"
        return {
            "trigger_source_id": trigger_source.trigger_source_id,
            "enabled": trigger_source.enabled,
            "desired_state": trigger_source.desired_state,
            "observed_state": observed_state,
            "last_triggered_at": (
                live_health_summary.get("last_triggered_at")
                if live_health_summary is not None
                and live_health_summary.get("last_triggered_at")
                else trigger_source.last_triggered_at
            ),
            "last_error": trigger_source.last_error,
            "health_summary": health_summary,
        }

    def start_enabled_trigger_sources(self) -> dict[str, object]:
        """启动当前数据库中 enabled 的 TriggerSource。

        返回：
        - dict[str, object]：启动恢复摘要。
        """

        with self._open_unit_of_work() as unit_of_work:
            trigger_sources = (
                unit_of_work.workflow_trigger_sources.list_enabled_trigger_sources()
            )
        started_count = 0
        skipped_count = 0
        failed_count = 0
        for trigger_source in trigger_sources:
            if self.trigger_source_supervisor is None:
                skipped_count += 1
                continue
            updated_source = self._restore_enabled_trigger_source(trigger_source)
            if updated_source.observed_state == "running":
                started_count += 1
            elif updated_source.observed_state == "failed":
                failed_count += 1
            else:
                skipped_count += 1
        return {
            "supervisor_configured": self.trigger_source_supervisor is not None,
            "total_enabled": len(trigger_sources),
            "started_count": started_count,
            "skipped_count": skipped_count,
            "failed_count": failed_count,
        }

    def restore_planned_source(
        self, source: WorkflowTriggerSource, snapshot_key: str, problem: str | None,
    ) -> WorkflowTriggerSource:
        """只恢复启动计划中核对过的版本，避免把旧结果用于新配置。"""
        return self._restore_enabled_trigger_source(source, snapshot_key=snapshot_key, dependency_error=problem)

    def _restore_enabled_trigger_source(
        self,
        trigger_source: WorkflowTriggerSource,
        *,
        snapshot_key: str | None = None,
        dependency_error: str | None = None,
    ) -> WorkflowTriggerSource:
        """在恢复 adapter 前重新固定 active Runtime revision 并校验映射。"""

        try:
            with self._runtime_lifecycle_guard(trigger_source.workflow_runtime_id):
                with self._open_unit_of_work() as unit_of_work:
                    current = unit_of_work.workflow_trigger_sources.get_trigger_source(
                        trigger_source.trigger_source_id
                    )
                    if current is None or not current.enabled:
                        return trigger_source
                    workflow_runtime = (
                        unit_of_work.workflow_runtime.get_workflow_app_runtime(
                            current.workflow_runtime_id
                        )
                    )
                    if workflow_runtime is None:
                        raise ResourceNotFoundError(
                            "绑定的 WorkflowAppRuntime 不存在",
                            details={
                                "workflow_runtime_id": current.workflow_runtime_id
                            },
                        )
                    if (
                        workflow_runtime.desired_state == "stopped"
                        and workflow_runtime.health_summary.get("device_unavailable") == "cuda"
                    ):
                        # 启动恢复尚未打开适配器，保留配置，避免目录扫描或连接现场设备。
                        stopped = replace(
                            current, enabled=False, desired_state="stopped", observed_state="stopped",
                            last_error=workflow_runtime.last_error,
                            health_summary=_build_adapter_pending_health_summary(),
                            updated_at=_now_isoformat(),
                        )
                        unit_of_work.workflow_trigger_sources.save_trigger_source(stopped)
                        unit_of_work.commit()
                        return stopped
                    if snapshot_key is not None:
                        if (workflow_runtime.template_snapshot_object_key != snapshot_key
                                or current.workflow_runtime_id != trigger_source.workflow_runtime_id
                                or current.updated_at != trigger_source.updated_at):
                            return current
                        trigger_source = current
                        if dependency_error:
                            raise ResourceConflictError(dependency_error)
                    if workflow_runtime.desired_state != "running":
                        raise ResourceConflictError(
                            "恢复 TriggerSource 前绑定的 WorkflowAppRuntime 必须处于期望运行状态",
                            details={
                                "trigger_source_id": current.trigger_source_id,
                                "workflow_runtime_id": (
                                    workflow_runtime.workflow_runtime_id
                                ),
                                "desired_state": workflow_runtime.desired_state,
                                "observed_state": workflow_runtime.observed_state,
                            },
                        )
                    manager = self.workflow_runtime_worker_manager
                    managed = getattr(getattr(getattr(manager, "settings", None), "custom_nodes", None),
                                      "installation_root", None)
                    if workflow_runtime.observed_state == "failed" or (
                        managed and (workflow_runtime.observed_state != "running"
                                     or not manager.is_runtime_available(workflow_runtime.workflow_runtime_id))
                    ):
                        raise ResourceConflictError(
                            "恢复 TriggerSource 前绑定的 WorkflowAppRuntime 必须已就绪",
                            details={
                                "trigger_source_id": current.trigger_source_id,
                                "workflow_runtime_id": (
                                    workflow_runtime.workflow_runtime_id
                                ),
                                "desired_state": workflow_runtime.desired_state,
                                "observed_state": workflow_runtime.observed_state,
                            },
                        )
                    require_active = workflow_runtime.observed_state == "running"
                    validated_contract = self._validate_runtime_version_contract(
                        unit_of_work=unit_of_work,
                        workflow_runtime=workflow_runtime,
                        entry_id=current.entry_id,
                        trigger_kind=current.trigger_kind,
                        input_binding_mapping=dict(current.input_binding_mapping),
                        result_mapping=current.result_mapping,
                        result_mode=current.result_mode,
                        require_active=require_active,
                    )
                    current = replace(
                        current,
                        metadata=_with_validated_trigger_configuration(
                            dict(current.metadata),
                            validated_contract,
                            trigger_source_id=current.trigger_source_id,
                            trigger_kind=current.trigger_kind,
                            workflow_runtime_id=current.workflow_runtime_id,
                            submit_mode=current.submit_mode,
                            result_mode=current.result_mode,
                            ack_policy=current.ack_policy,
                            reply_timeout_seconds=current.reply_timeout_seconds,
                            response_ack_timeout_seconds=(
                                self.local_shared_response_ack_timeout_seconds
                                if current.trigger_kind == "local-shared-memory"
                                else None
                            ),
                            result_mapping=dict(current.result_mapping),
                        ),
                        updated_at=_now_isoformat(),
                    )
                return self._start_trigger_source_if_supported(
                    current,
                    raise_on_error=False,
                )
        except ServiceError as error:
            return self._mark_trigger_source_failed(
                trigger_source,
                error_message=error.message,
                error_details={"error_code": error.code, **dict(error.details)},
            )
        except Exception as error:
            return self._mark_trigger_source_failed(
                trigger_source,
                error_message=error.__class__.__name__,
                error_details={"error_type": error.__class__.__name__},
            )

    def _normalize_create_request(
        self,
        request: WorkflowTriggerSourceCreateRequest,
    ) -> WorkflowTriggerSourceCreateRequest:
        """规范化创建请求并校验基础字段。"""

        trigger_source_id = _require_stripped_text(
            request.trigger_source_id, "trigger_source_id"
        )
        project_id = _require_stripped_text(request.project_id, "project_id")
        display_name = _require_stripped_text(request.display_name, "display_name")
        trigger_kind = _require_choice(
            request.trigger_kind, "trigger_kind", _TRIGGER_KINDS
        )
        workflow_runtime_id = _require_stripped_text(
            request.workflow_runtime_id, "workflow_runtime_id"
        )
        submit_mode = _require_choice(request.submit_mode, "submit_mode", _SUBMIT_MODES)
        default_ack_policy = (
            "ack-after-run-finished"
            if submit_mode == "sync"
            else "ack-after-run-created"
        )
        default_result_mode = (
            "sync-reply"
            if submit_mode == "sync"
            else (
                "event-only"
                if trigger_kind == _DIRECTORY_WATCH_TRIGGER_KIND
                else "accepted-then-query"
            )
        )
        ack_policy = _require_choice(
            request.ack_policy or default_ack_policy,
            "ack_policy",
            _ACK_POLICIES,
        )
        result_mode = _require_choice(
            request.result_mode or default_result_mode,
            "result_mode",
            _RESULT_MODES,
        )
        _validate_delivery_semantics(
            submit_mode=submit_mode,
            ack_policy=ack_policy,
            result_mode=result_mode,
        )
        if (
            request.reply_timeout_seconds is not None
            and request.reply_timeout_seconds <= 0
        ):
            raise InvalidRequestError("reply_timeout_seconds 必须大于 0")
        reply_timeout_seconds = request.reply_timeout_seconds
        if trigger_kind == "local-shared-memory" and submit_mode == "sync":
            reply_timeout_seconds = (
                reply_timeout_seconds or self.local_shared_default_reply_timeout_seconds
            )
        if request.debounce_window_ms is not None and request.debounce_window_ms < 0:
            raise InvalidRequestError("debounce_window_ms 不能小于 0")
        debounce_window_ms = request.debounce_window_ms
        if trigger_kind == _DIRECTORY_WATCH_TRIGGER_KIND:
            if submit_mode != "async":
                raise InvalidRequestError("directory-watch 只支持 async submit_mode")
            if ack_policy != "ack-after-run-created":
                raise InvalidRequestError(
                    "directory-watch 必须使用 ack-after-run-created"
                )
            if result_mode != "event-only":
                raise InvalidRequestError(
                    "directory-watch 必须使用 event-only result_mode"
                )
            if reply_timeout_seconds is not None:
                raise InvalidRequestError(
                    "directory-watch 不使用 reply_timeout_seconds"
                )
            if debounce_window_ms not in {None, 0}:
                raise InvalidRequestError(
                    "directory-watch 不使用 debounce_window_ms，"
                    "请配置 transport_config.min_trigger_interval_seconds"
                )
            debounce_window_ms = None
        idempotency_key_path = _normalize_optional_str(request.idempotency_key_path)
        if not isinstance(request.transport_config or {}, dict):
            raise InvalidRequestError("transport_config 必须是对象")
        transport_config = _normalize_transport_config_for_kind(
            trigger_kind,
            dict(request.transport_config or {}),
        )
        if not isinstance(request.match_rule or {}, dict):
            raise InvalidRequestError("match_rule 必须是对象")
        if not isinstance(request.input_binding_mapping or {}, dict):
            raise InvalidRequestError("input_binding_mapping 必须是对象")
        if not isinstance(request.result_mapping or {}, dict):
            raise InvalidRequestError("result_mapping 必须是对象")
        try:
            normalized_result_mapping = ResultMappingContract.model_validate(
                request.result_mapping or {}
            ).model_dump(mode="json")
        except ValidationError as exc:
            raise InvalidRequestError(
                "result_mapping 格式无效",
                details={"errors": exc.errors(include_url=False)},
            ) from exc
        if result_mode == "event-only" and normalized_result_mapping["result_bindings"]:
            raise InvalidRequestError(
                "event-only TriggerSource 不能配置 result_bindings"
            )
        if not isinstance(request.default_execution_metadata or {}, dict):
            raise InvalidRequestError("default_execution_metadata 必须是对象")
        if not isinstance(request.metadata or {}, dict):
            raise InvalidRequestError("metadata 必须是对象")
        return WorkflowTriggerSourceCreateRequest(
            trigger_source_id=trigger_source_id,
            project_id=project_id,
            display_name=display_name,
            entry_id=request.entry_id,
            trigger_kind=trigger_kind,
            workflow_runtime_id=workflow_runtime_id,
            submit_mode=submit_mode,
            expected_runtime_revision_id=(
                _require_stripped_text(
                    request.expected_runtime_revision_id, "expected_runtime_revision_id"
                )
                if request.expected_runtime_revision_id is not None
                else None
            ),
            enabled=bool(request.enabled),
            transport_config=transport_config,
            match_rule=dict(request.match_rule or {}),
            input_binding_mapping=dict(request.input_binding_mapping or {}),
            result_mapping=normalized_result_mapping,
            default_execution_metadata=dict(request.default_execution_metadata or {}),
            ack_policy=ack_policy,
            result_mode=result_mode,
            reply_timeout_seconds=reply_timeout_seconds,
            debounce_window_ms=debounce_window_ms,
            idempotency_key_path=idempotency_key_path,
            metadata=dict(request.metadata or {}),
        )

    def _start_trigger_source_if_supported(
        self,
        trigger_source: WorkflowTriggerSource,
        *,
        raise_on_error: bool,
    ) -> WorkflowTriggerSource:
        """在已配置 adapter 时启动 TriggerSource。"""

        supervisor = self.trigger_source_supervisor
        if supervisor is None:
            return trigger_source
        if not supervisor.supports_trigger_source(trigger_source):
            error = InvalidRequestError(
                "当前 TriggerSource 类型尚未接入可用 adapter，无法启用",
                details={
                    "trigger_source_id": trigger_source.trigger_source_id,
                    "trigger_kind": trigger_source.trigger_kind,
                    "available_adapters": _list_available_adapter_keys(supervisor),
                },
            )
            failed_source = self._mark_trigger_source_failed(
                trigger_source,
                error_message=error.message,
                error_details={
                    "error_code": error.code,
                    "trigger_kind": trigger_source.trigger_kind,
                    "available_adapters": _list_available_adapter_keys(supervisor),
                },
                adapter_configured=False,
            )
            if raise_on_error:
                raise error
            return failed_source
        try:
            if not supervisor.is_trigger_source_managed(
                trigger_source.trigger_source_id
            ):
                supervisor.start_trigger_source(trigger_source)
            supervisor_health = supervisor.get_health(trigger_source.trigger_source_id)
            health_summary = _build_supervisor_health_summary(
                supervisor_health=supervisor_health,
                adapter_configured=True,
            )
            metadata = dict(trigger_source.metadata)
            adapter_health = supervisor_health.get("adapter_health")
            if (
                trigger_source.trigger_kind == _DIRECTORY_POLL_TRIGGER_KIND
                and isinstance(adapter_health, dict)
                and adapter_health.get("persist_checkpoint") is True
            ):
                metadata[DIRECTORY_POLL_PROGRESS_KEY] = {
                    **progress_metadata(metadata), "initialized": True,
                }
            updated_source = replace(
                trigger_source,
                observed_state="running",
                last_error=None,
                health_summary=health_summary,
                metadata=metadata,
                updated_at=_now_isoformat(),
            )
            self._save_trigger_source(updated_source)
            return updated_source
        except ServiceError as error:
            failed_source = self._mark_trigger_source_failed(
                trigger_source,
                error_message=error.message,
                error_details={"error_code": error.code, **dict(error.details)},
            )
            if raise_on_error:
                raise
            return failed_source
        except Exception as error:
            failed_source = self._mark_trigger_source_failed(
                trigger_source,
                error_message=error.__class__.__name__,
                error_details={"error_type": error.__class__.__name__},
            )
            if raise_on_error:
                raise ServiceConfigurationError(
                    "启动 TriggerSource adapter 失败",
                    details={
                        "trigger_source_id": trigger_source.trigger_source_id,
                        "error_type": error.__class__.__name__,
                    },
                ) from error
            return failed_source

    def _stop_trigger_source_if_supported(
        self,
        trigger_source: WorkflowTriggerSource,
    ) -> WorkflowTriggerSource:
        """在已配置 adapter 时停止 TriggerSource。"""

        supervisor = self.trigger_source_supervisor
        if supervisor is None or not supervisor.supports_trigger_source(trigger_source):
            return trigger_source
        supervisor.stop_trigger_source(trigger_source.trigger_source_id)
        health_summary = _build_supervisor_health_summary(
            supervisor_health=supervisor.get_health(trigger_source.trigger_source_id),
            adapter_configured=True,
        )
        updated_source = replace(
            trigger_source,
            observed_state="stopped",
            health_summary=health_summary,
            updated_at=_now_isoformat(),
        )
        self._save_trigger_source(updated_source)
        return updated_source

    def _stop_trigger_source_runtime_if_supported(
        self,
        trigger_source: WorkflowTriggerSource,
    ) -> None:
        """在删除前停止已配置 adapter 的内存监听。

        参数：
        - trigger_source：准备删除的 TriggerSource 配置快照。
        """

        supervisor = self.trigger_source_supervisor
        if supervisor is None or not supervisor.supports_trigger_source(trigger_source):
            return
        supervisor.stop_trigger_source(trigger_source.trigger_source_id)

    def _build_live_health_summary(
        self,
        trigger_source: WorkflowTriggerSource,
    ) -> dict[str, object] | None:
        """读取 supervisor 中的 TriggerSource live health。"""

        supervisor = self.trigger_source_supervisor
        if supervisor is None or not supervisor.supports_trigger_source(trigger_source):
            return None
        return _build_supervisor_health_summary(
            supervisor_health=supervisor.get_health(trigger_source.trigger_source_id),
            adapter_configured=True,
        )

    def _is_adapter_supported(self, trigger_source: WorkflowTriggerSource) -> bool:
        """判断当前进程是否支持指定 TriggerSource 的 adapter。"""

        supervisor = self.trigger_source_supervisor
        return supervisor is not None and supervisor.supports_trigger_source(
            trigger_source
        )

    def _mark_trigger_source_failed(
        self,
        trigger_source: WorkflowTriggerSource,
        *,
        error_message: str,
        error_details: dict[str, object],
        adapter_configured: bool = True,
    ) -> WorkflowTriggerSource:
        """把 TriggerSource 标记为 adapter 启动失败。"""

        updated_source = replace(
            trigger_source,
            observed_state="failed",
            last_error=error_message,
            health_summary=_build_adapter_failed_health_summary(
                error_details,
                adapter_configured=adapter_configured,
            ),
            updated_at=_now_isoformat(),
        )
        self._save_trigger_source(updated_source)
        return updated_source

    def _save_trigger_source(self, trigger_source: WorkflowTriggerSource) -> None:
        """保存一条 TriggerSource 最新状态。"""

        with self._open_unit_of_work() as unit_of_work:
            unit_of_work.workflow_trigger_sources.save_trigger_source(trigger_source)
            unit_of_work.commit()

    @contextmanager
    def _open_unit_of_work(self) -> Iterator[SqlAlchemyUnitOfWork]:
        """创建当前服务使用的 UnitOfWork。"""

        unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        try:
            yield unit_of_work
        except Exception:
            unit_of_work.rollback()
            raise
        finally:
            unit_of_work.close()

    @contextmanager
    def _project_control_mutation(
        self,
        *,
        project_id: str,
        trigger_source_id: str,
    ) -> Iterator[None]:
        """用持久 reserved claim 保护 Trigger 控制写。"""

        lifecycle = self.application_lifecycle
        if lifecycle is None:
            raise ServiceConfigurationError(
                "TriggerSource 控制写需要配置 dataset_storage"
            )
        resource_key = build_workflow_lifecycle_resource_key(
            "trigger",
            trigger_source_id,
        )
        with lifecycle.operation(
            project_id=project_id,
            application_id=resource_key,
            operation="saving",
            allow_deleted=True,
            deleted_on_success=None,
        ):
            yield

    @contextmanager
    def _runtime_lifecycle_guard(self, workflow_runtime_id: str) -> Iterator[None]:
        """与 Runtime 选版、启停共享同一把进程内生命周期锁。"""

        worker_manager = self.workflow_runtime_worker_manager
        if worker_manager is None:
            yield
            return
        with worker_manager.runtime_lifecycle_guard(workflow_runtime_id):
            yield

    def _validate_runtime_version_contract(
        self,
        *,
        unit_of_work: SqlAlchemyUnitOfWork,
        workflow_runtime: WorkflowAppRuntime,
        entry_id: str | None,
        trigger_kind: str,
        input_binding_mapping: dict[str, object],
        result_mapping: dict[str, object],
        result_mode: str,
        require_active: bool,
    ) -> _ValidatedRuntimeContract | None:
        """校验 Trigger 映射与固定 Runtime revision 的公开契约兼容。"""

        generation = workflow_runtime.revision_generation
        if generation <= 0:
            # 旧 Runtime 会由启动迁移补齐版本来源；保留对迁移前测试和恢复期的兼容。
            return None
        dataset_storage = self.dataset_storage
        if dataset_storage is None:
            raise ServiceConfigurationError(
                "版本化 TriggerSource 校验缺少 dataset_storage 装配"
            )
        active_revision_id = workflow_runtime.active_revision_id
        desired_revision_id = workflow_runtime.desired_revision_id
        revision_id = (
            active_revision_id
            if require_active
            else (desired_revision_id or active_revision_id)
        )
        if not isinstance(revision_id, str) or not revision_id:
            raise ResourceConflictError(
                "WorkflowAppRuntime 尚未选择可供 Trigger 使用的版本",
                details={
                    "workflow_runtime_id": workflow_runtime.workflow_runtime_id,
                    "revision_generation": generation,
                },
            )
        if require_active and desired_revision_id != active_revision_id:
            raise ResourceConflictError(
                "WorkflowAppRuntime 当前 active 与 desired revision 不一致",
                details={
                    "workflow_runtime_id": workflow_runtime.workflow_runtime_id,
                    "active_revision_id": active_revision_id,
                    "desired_revision_id": desired_revision_id,
                    "revision_generation": generation,
                },
            )
        revision = unit_of_work.workflow_runtime.get_workflow_runtime_revision(
            revision_id
        )
        expected_states = {"active"} if require_active else {"staged", "active"}
        if (
            revision is None
            or revision.workflow_runtime_id != workflow_runtime.workflow_runtime_id
            or revision.generation != generation
            or revision.state not in expected_states
        ):
            raise ResourceConflictError(
                "WorkflowAppRuntime revision 与当前代次不一致",
                details={
                    "workflow_runtime_id": workflow_runtime.workflow_runtime_id,
                    "workflow_runtime_revision_id": revision_id,
                    "revision_generation": generation,
                    "stored_generation": revision.generation if revision else None,
                    "revision_state": revision.state if revision else None,
                },
            )
        if require_active and (
            workflow_runtime.loaded_snapshot_fingerprint
            != revision.expected_snapshot_fingerprint
        ):
            raise ResourceConflictError(
                "WorkflowAppRuntime worker 尚未加载当前 active revision",
                details={
                    "workflow_runtime_id": workflow_runtime.workflow_runtime_id,
                    "workflow_runtime_revision_id": revision_id,
                    "expected_snapshot_fingerprint": (
                        revision.expected_snapshot_fingerprint
                    ),
                    "loaded_snapshot_fingerprint": (
                        workflow_runtime.loaded_snapshot_fingerprint
                    ),
                },
            )
        version = unit_of_work.workflow_runtime.get_workflow_app_version(
            revision.workflow_app_version_id
        )
        if (
            version is None
            or version.state not in {"published", "archived"}
            or version.project_id != workflow_runtime.project_id
            or version.application_id != workflow_runtime.application_id
        ):
            raise ResourceConflictError(
                "WorkflowAppRuntime revision 引用的 Workflow App 版本无效",
                details={
                    "workflow_runtime_revision_id": revision_id,
                    "workflow_app_version_id": revision.workflow_app_version_id,
                    "version_state": version.state if version else None,
                },
            )
        if require_active:
            settings = getattr(self.workflow_runtime_worker_manager, "settings", None)
            root = getattr(getattr(settings, "custom_nodes", None), "installation_root", None)
            if root is not None:
                from pathlib import Path

                from backend.service.application.workflows.node_pack_execution import (
                    locked_digests,
                    require_selected,
                )

                dependencies = dataset_storage.read_json(version.dependency_manifest_object_key)
                require_selected(Path(root), locked_digests(dependencies))
                if not self.workflow_runtime_worker_manager.is_runtime_available(workflow_runtime.workflow_runtime_id):
                    raise ResourceConflictError("WorkflowAppRuntime 工作进程尚未就绪")
        contract = dataset_storage.read_json(version.contract_snapshot_object_key)
        if (
            not isinstance(contract, dict)
            or contract.get("format_id") != WORKFLOW_APP_CONTRACT_FORMAT
            or contract.get("application_id") != version.application_id
        ):
            raise ResourceConflictError(
                "Workflow App 版本的公开契约快照无效",
                details={
                    "workflow_app_version_id": version.workflow_app_version_id,
                    "contract_snapshot_object_key": (
                        version.contract_snapshot_object_key
                    ),
                },
            )
        contract = contract_for_entry(contract, entry_id, trigger_kind)
        _apply_directory_watch_default_mapping(
            contract=contract,
            trigger_kind=trigger_kind,
            input_binding_mapping=input_binding_mapping,
        )
        mapping_issues = _find_trigger_contract_mapping_issues(
            contract=contract,
            trigger_kind=trigger_kind,
            input_binding_mapping=input_binding_mapping,
            result_mapping=result_mapping,
            result_mode=result_mode,
        )
        if mapping_issues:
            raise InvalidRequestError(
                "TriggerSource 映射与 Workflow App 版本契约不兼容",
                details={
                    "workflow_runtime_id": workflow_runtime.workflow_runtime_id,
                    "workflow_runtime_revision_id": revision_id,
                    "workflow_app_version_id": version.workflow_app_version_id,
                    "revision_generation": generation,
                    "mapping_issues": mapping_issues,
                },
            )
        output_contracts = _index_contract_bindings(contract.get("outputs"))
        return _ValidatedRuntimeContract(
            workflow_runtime_revision_id=revision_id,
            workflow_app_version_id=version.workflow_app_version_id,
            revision_generation=generation,
            expected_snapshot_fingerprint=revision.expected_snapshot_fingerprint,
            contract_fingerprint=version.contract_fingerprint,
            output_payload_types=tuple(
                (binding_id, str(item.get("payload_type_id") or "value.v1"))
                for binding_id, item in output_contracts.items()
            ),
            input_payload_types=tuple(
                (binding_id, str(item["payload_type_id"]))
                for binding_id, item in _index_contract_bindings(
                    contract.get("inputs")
                ).items()
            ),
        )

    def _validate_trigger_source_resource_binding(
        self,
        *,
        unit_of_work: SqlAlchemyUnitOfWork,
        request: WorkflowTriggerSourceCreateRequest,
        version_id: str,
        existing_trigger_source_id: str | None,
    ) -> None:
        """校验 TriggerSource 协议监听资源是否可安全占用。"""

        if request.trigger_kind == "plc-register":
            from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
            from backend.service.application.workflows.project_runtime.catalog import validate_bindings
            from backend.service.infrastructure.integrations.modbus.plc_register_trigger_adapter import (
                validate_plc_trigger,
            )

            routes = {}
            if "read_node_id" in request.transport_config:
                version = unit_of_work.workflow_runtime.get_workflow_app_version(version_id)
                if not version or not self.node_catalog_registry or not self.dataset_storage:
                    raise ResourceConflictError("无法核对发布版本的设备绑定")
                template = WorkflowGraphTemplate.model_validate(
                    self.dataset_storage.read_json(version.template_snapshot_object_key)
                )
                routes = validate_bindings(self, request.project_id, version.application_id, template)
            validate_plc_trigger(request, routes)
            return

        if request.trigger_kind == _ZEROMQ_TRIGGER_KIND:
            self.validate_zeromq_binding(
                unit_of_work=unit_of_work, request=request, existing_trigger_source_id=existing_trigger_source_id,
            )

    @staticmethod
    def validate_zeromq_binding(
        *,
        unit_of_work: SqlAlchemyUnitOfWork,
        request: WorkflowTriggerSourceCreateRequest,
        existing_trigger_source_id: str | None,
    ) -> None:
        """导入预检时尚未创建目标版本，地址冲突仅按已登记入口检查。"""
        bind_endpoint = _read_zeromq_bind_endpoint(request.transport_config)
        for (
            trigger_source
        ) in unit_of_work.workflow_trigger_sources.list_trigger_sources_by_kind(
            _ZEROMQ_TRIGGER_KIND
        ):
            if trigger_source.trigger_source_id == existing_trigger_source_id:
                continue
            existing_bind_endpoint = _read_zeromq_bind_endpoint(
                trigger_source.transport_config
            )
            if not _zeromq_bind_endpoints_conflict(
                existing_bind_endpoint,
                bind_endpoint,
            ):
                continue
            raise InvalidRequestError(
                "ZeroMQ bind_endpoint 已被其他 TriggerSource 使用",
                details={
                    "bind_endpoint": bind_endpoint,
                    "trigger_source_id": request.trigger_source_id,
                    "conflict_trigger_source_id": trigger_source.trigger_source_id,
                    "conflict_workflow_runtime_id": trigger_source.workflow_runtime_id,
                    "conflict_enabled": trigger_source.enabled,
                    "conflict_observed_state": trigger_source.observed_state,
                },
            )


def _find_trigger_contract_mapping_issues(
    *,
    contract: dict[str, object],
    trigger_kind: str,
    input_binding_mapping: dict[str, object],
    result_mapping: dict[str, object],
    result_mode: str,
) -> list[dict[str, object]]:
    """返回 Trigger 映射相对公开契约的稳定问题列表。"""

    input_contracts = _index_contract_bindings(contract.get("inputs"))
    output_contracts = _index_contract_bindings(contract.get("outputs"))
    issues: list[dict[str, object]] = []
    for binding_id in sorted(set(input_binding_mapping) - set(input_contracts)):
        issues.append({"kind": "unknown_input_binding", "binding_id": binding_id})
    for binding_id in sorted(input_contracts):
        input_contract = input_contracts[binding_id]
        mapping_present = binding_id in input_binding_mapping
        mapping_rule = input_binding_mapping.get(binding_id)
        if bool(input_contract.get("required", True)) and not mapping_present:
            issues.append({"kind": "missing_required_input", "binding_id": binding_id})
            continue
        expected_payload_type = str(input_contract.get("payload_type_id") or "value.v1")
        if (
            expected_payload_type
            in {"point-cloud-ref.v1", "calibrated-raster.v1", "calibrated-profiles.v1"}
            and mapping_present
        ):
            source = (
                mapping_rule.get("source") if isinstance(mapping_rule, dict) else None
            )
            if (
                not isinstance(source, str)
                or not source.startswith("payload.")
                or source.count(".") != 1
            ):
                issues.append(
                    {
                        "kind": "cloud_input_requires_prepared_payload",
                        "binding_id": binding_id,
                    }
                )
        if not isinstance(mapping_rule, dict) and expected_payload_type not in {
            "point-cloud-ref.v1",
            "calibrated-raster.v1",
            "calibrated-profiles.v1",
        }:
            continue
        if not workflow_trigger_supports_input_payload_type(
            trigger_kind,
            expected_payload_type,
        ):
            issues.append(
                {
                    "kind": "unsupported_trigger_input_payload_type",
                    "binding_id": binding_id,
                    "trigger_kind": trigger_kind,
                    "payload_type_id": expected_payload_type,
                    "supported_payload_type_ids": sorted(
                        HIGH_PERFORMANCE_TRIGGER_INPUT_PAYLOAD_TYPE_IDS
                        | (
                            {
                                "point-cloud-ref.v1",
                                "calibrated-raster.v1",
                                "calibrated-profiles.v1",
                            }
                            if trigger_kind == "local-shared-memory"
                            else set()
                        )
                    ),
                }
            )
        if not isinstance(mapping_rule, dict):
            continue
        source_value = mapping_rule.get("source")
        if (
            isinstance(source_value, str)
            and source_value.strip()
            and mapping_rule.get("value") is not None
        ):
            issues.append(
                {
                    "kind": "ambiguous_input_mapping",
                    "binding_id": binding_id,
                }
            )
        if (
            bool(input_contract.get("required", True))
            and mapping_rule.get("required") is False
        ):
            issues.append(
                {
                    "kind": "required_input_mapped_as_optional",
                    "binding_id": binding_id,
                }
            )
        declared_payload_type = mapping_rule.get("payload_type_id")
        if (
            isinstance(declared_payload_type, str)
            and declared_payload_type.strip()
            and declared_payload_type != expected_payload_type
        ):
            issues.append(
                {
                    "kind": "input_payload_type_mismatch",
                    "binding_id": binding_id,
                    "expected_payload_type_id": expected_payload_type,
                    "actual_payload_type_id": declared_payload_type,
                }
            )
    unknown_result_bindings = find_unknown_result_bindings(
        output_binding_ids=output_contracts,
        result_mapping=result_mapping,
        result_mode=result_mode,
    )
    for binding_id in unknown_result_bindings:
        issues.append({"kind": "unknown_output_binding", "binding_id": binding_id})
    return issues


def _index_contract_bindings(value: object) -> dict[str, dict[str, object]]:
    """按 binding_id 索引公开契约中的输入或输出项。"""

    if not isinstance(value, list):
        return {}
    return {
        binding_id: dict(item)
        for item in value
        if isinstance(item, dict)
        and isinstance((binding_id := item.get("binding_id")), str)
        and binding_id
    }


def _with_validated_runtime_contract(
    metadata: dict[str, object],
    validated_contract: _ValidatedRuntimeContract | None,
) -> dict[str, object]:
    """把最近一次成功校验的 Runtime version token 写入 Trigger 元数据。"""

    payload = dict(metadata)
    if validated_contract is None:
        return payload
    payload.update(
        {
            "validated_workflow_runtime_revision_id": (
                validated_contract.workflow_runtime_revision_id
            ),
            "validated_workflow_app_version_id": (
                validated_contract.workflow_app_version_id
            ),
            "validated_workflow_runtime_generation": (
                validated_contract.revision_generation
            ),
            "validated_workflow_contract_fingerprint": (
                validated_contract.contract_fingerprint
            ),
            "validated_workflow_input_payload_types": dict(
                validated_contract.input_payload_types
            ),
        }
    )
    return payload


def _with_validated_trigger_configuration(
    metadata: dict[str, object],
    validated_contract: _ValidatedRuntimeContract | None,
    *,
    trigger_source_id: str,
    trigger_kind: str,
    workflow_runtime_id: str,
    submit_mode: str,
    result_mode: str,
    ack_policy: str,
    reply_timeout_seconds: int | None,
    response_ack_timeout_seconds: float | None,
    result_mapping: dict[str, object],
) -> dict[str, object]:
    """同时固定 Runtime contract token 和不可变 TriggerResponsePlan。"""

    payload = _with_validated_runtime_contract(metadata, validated_contract)
    if validated_contract is None:
        payload.pop(TRIGGER_RESPONSE_PLAN_METADATA_KEY, None)
        return payload
    raw_bindings = result_mapping.get("result_bindings")
    result_bindings = tuple(
        item.strip()
        for item in (raw_bindings if isinstance(raw_bindings, list | tuple) else ())
        if isinstance(item, str) and item.strip()
    )
    output_payload_types = dict(validated_contract.output_payload_types)
    selected_output_payload_types = {
        binding_id: output_payload_types[binding_id] for binding_id in result_bindings
    }
    response_plan = build_trigger_response_plan(
        trigger_source_id=trigger_source_id,
        trigger_kind=trigger_kind,
        workflow_runtime_id=workflow_runtime_id,
        workflow_runtime_revision_id=(validated_contract.workflow_runtime_revision_id),
        workflow_app_version_id=validated_contract.workflow_app_version_id,
        workflow_runtime_generation=validated_contract.revision_generation,
        expected_snapshot_fingerprint=(
            validated_contract.expected_snapshot_fingerprint
        ),
        contract_fingerprint=validated_contract.contract_fingerprint,
        submit_mode=submit_mode,
        result_mode=result_mode,
        ack_policy=ack_policy,
        reply_timeout_seconds=reply_timeout_seconds,
        response_ack_timeout_seconds=response_ack_timeout_seconds,
        selected_output_payload_types=selected_output_payload_types,
        previous_plan=payload.get(TRIGGER_RESPONSE_PLAN_METADATA_KEY),
    )
    payload[TRIGGER_RESPONSE_PLAN_METADATA_KEY] = response_plan.model_dump(mode="json")
    return payload


def _build_adapter_pending_health_summary() -> dict[str, object]:
    """构造 adapter 尚未接入时的健康摘要。"""

    return {
        "adapter_configured": False,
        "adapter_running": False,
        "request_count": 0,
        "request_count_rollover_count": 0,
        "success_count": 0,
        "success_count_rollover_count": 0,
        "error_count": 0,
        "error_count_rollover_count": 0,
        "timeout_count": 0,
        "timeout_count_rollover_count": 0,
        "recent_error": None,
    }


def _build_supervisor_health_summary(
    *,
    supervisor_health: dict[str, object],
    adapter_configured: bool,
) -> dict[str, object]:
    """把 supervisor live health 转换为持久化 health_summary。"""

    adapter_health = supervisor_health.get("adapter_health")
    if not isinstance(adapter_health, dict):
        adapter_health = {}
    source_scoped = bool(adapter_health.get("source_scoped"))

    def _select_count(name: str) -> int:
        """source-scoped adapter 不能与通用 supervisor 计数取 max。"""

        if source_scoped:
            return _as_int(adapter_health.get(name))
        return max(
            _as_int(supervisor_health.get(name)),
            _as_int(adapter_health.get(name)),
        )

    return {
        "adapter_configured": adapter_configured,
        "adapter_running": bool(adapter_health.get("running")),
        "last_triggered_at": supervisor_health.get("last_triggered_at")
        or adapter_health.get("last_triggered_at"),
        "request_count": _select_count("request_count"),
        "request_count_rollover_count": _as_int(
            supervisor_health.get("request_count_rollover_count")
        ),
        "success_count": _select_count("success_count"),
        "success_count_rollover_count": _as_int(
            supervisor_health.get("success_count_rollover_count")
        ),
        "error_count": _select_count("error_count"),
        "error_count_rollover_count": _as_int(
            supervisor_health.get("error_count_rollover_count")
        ),
        "timeout_count": _select_count("timeout_count"),
        "timeout_count_rollover_count": _as_int(
            supervisor_health.get("timeout_count_rollover_count")
        ),
        "recent_error": supervisor_health.get("last_error")
        or adapter_health.get("last_error")
        or adapter_health.get("recent_error")
        or adapter_health.get("recent_request_error")
        or adapter_health.get("recent_poller_error"),
        "supervisor": dict(supervisor_health),
        "busy_count": _as_int(adapter_health.get("busy_count")),
        "capacity_reject_count": _as_int(adapter_health.get("capacity_reject_count")),
        "request_timeout_count": _as_int(adapter_health.get("request_timeout_count")),
        "response_ack_timeout_count": _as_int(
            adapter_health.get("response_ack_timeout_count")
        ),
        "cancel_count": _as_int(adapter_health.get("cancel_count")),
    }


def _build_adapter_failed_health_summary(
    error_details: dict[str, object],
    *,
    adapter_configured: bool,
) -> dict[str, object]:
    """构造 adapter 启动失败时的 health_summary。"""

    return {
        "adapter_configured": adapter_configured,
        "adapter_running": False,
        "request_count": 0,
        "request_count_rollover_count": 0,
        "success_count": 0,
        "success_count_rollover_count": 0,
        "error_count": 1,
        "error_count_rollover_count": 0,
        "timeout_count": 0,
        "timeout_count_rollover_count": 0,
        "recent_error": dict(error_details),
    }


def _list_available_adapter_keys(supervisor: object) -> list[str]:
    """读取当前 supervisor 已注册的 adapter key 列表。"""

    adapters = getattr(supervisor, "adapters", {})
    if not isinstance(adapters, dict):
        return []
    return sorted(str(key) for key in adapters.keys())


def _as_int(value: object) -> int:
    """把 health 中的计数值转换为非负整数。"""

    try:
        normalized_value = int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0
    return max(0, normalized_value)


def _require_stripped_text(value: str, field_name: str) -> str:
    """校验字符串字段非空。"""

    normalized_value = value.strip() if isinstance(value, str) else ""
    if not normalized_value:
        raise InvalidRequestError(f"{field_name} 不能为空")
    return normalized_value


def _require_choice(value: str, field_name: str, allowed_values: set[str]) -> str:
    """校验字符串字段属于允许集合。"""

    normalized_value = _require_stripped_text(value, field_name)
    if normalized_value not in allowed_values:
        raise InvalidRequestError(
            f"{field_name} 不支持当前取值",
            details={
                field_name: normalized_value,
                "allowed_values": sorted(allowed_values),
            },
        )
    return normalized_value


def _normalize_optional_str(value: str | None) -> str | None:
    """规范化可选字符串。"""

    if value is None:
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _validate_delivery_semantics(
    *,
    submit_mode: str,
    ack_policy: str,
    result_mode: str,
) -> None:
    """拒绝控制面声明与实际提交/回执行为不一致的组合。"""

    if submit_mode == "sync":
        if ack_policy != "ack-after-run-finished" or result_mode != "sync-reply":
            raise InvalidRequestError(
                "sync TriggerSource 必须使用 ack-after-run-finished 和 sync-reply",
                details={
                    "submit_mode": submit_mode,
                    "ack_policy": ack_policy,
                    "result_mode": result_mode,
                },
            )
        return
    if ack_policy != "ack-after-run-created":
        raise InvalidRequestError(
            "async TriggerSource 必须使用 ack-after-run-created",
            details={"submit_mode": submit_mode, "ack_policy": ack_policy},
        )
    if result_mode not in {"accepted-then-query", "event-only"}:
        raise InvalidRequestError(
            "async TriggerSource 只支持 accepted-then-query 或 event-only",
            details={"submit_mode": submit_mode, "result_mode": result_mode},
        )


def _normalize_transport_config_for_kind(
    trigger_kind: str,
    transport_config: dict[str, object],
) -> dict[str, object]:
    """按 TriggerSource 类型规范化协议配置。"""

    normalized_config = dict(transport_config)
    if trigger_kind == _DIRECTORY_WATCH_TRIGGER_KIND:
        try:
            return DirectoryWatchTransportConfigContract.model_validate(
                normalized_config
            ).model_dump(mode="json")
        except ValidationError as error:
            raise InvalidRequestError(
                "directory-watch transport_config 格式无效",
                details={"errors": error.errors(include_url=False)},
            ) from error
    if trigger_kind != _ZEROMQ_TRIGGER_KIND:
        return normalized_config
    normalized_config[_ZEROMQ_BIND_ENDPOINT_KEY] = _read_zeromq_bind_endpoint(
        normalized_config
    )
    # ZeroMQ socket、消息上限和输入 lease TTL 是 backend-service 进程级
    # 资源约束，统一由 config/backend-service.json 管理。创建 TriggerSource
    # 时主动移除旧调用方携带的同名字段，避免持久化快照覆盖最新全局配置。
    for key in _ZEROMQ_PROCESS_CONFIG_KEYS:
        normalized_config.pop(key, None)
    return normalized_config


def _apply_directory_watch_default_mapping(
    *,
    contract: dict[str, object],
    trigger_kind: str,
    input_binding_mapping: dict[str, object],
) -> None:
    """为可选 request_json 增加目录事件默认映射且不覆盖手动规则。"""

    if (
        trigger_kind != _DIRECTORY_WATCH_TRIGGER_KIND
        or "request_json" in input_binding_mapping
    ):
        return
    request_json_contract = _index_contract_bindings(contract.get("inputs")).get(
        "request_json"
    )
    if (
        request_json_contract is None
        or bool(request_json_contract.get("required", True))
        or str(request_json_contract.get("payload_type_id") or "value.v1") != "value.v1"
    ):
        return
    input_binding_mapping["request_json"] = {
        "source": "payload.directory_event_value",
        "required": False,
        "payload_type_id": "value.v1",
        "metadata": {"inferred": True, "source": "directory-watch"},
    }


def _read_zeromq_bind_endpoint(transport_config: dict[str, object] | None) -> str:
    """读取并校验 ZeroMQ bind endpoint。"""

    if not isinstance(transport_config, dict):
        raise InvalidRequestError(
            "ZeroMQ transport_config 必须是对象",
            details={"field": "transport_config"},
        )
    endpoint = transport_config.get(_ZEROMQ_BIND_ENDPOINT_KEY)
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise InvalidRequestError(
            "ZeroMQ bind_endpoint 不能为空",
            details={"field": f"transport_config.{_ZEROMQ_BIND_ENDPOINT_KEY}"},
        )
    normalized_endpoint = endpoint.strip()
    if "://" not in normalized_endpoint:
        raise InvalidRequestError(
            "ZeroMQ bind_endpoint 必须包含协议前缀",
            details={"bind_endpoint": normalized_endpoint},
        )
    _validate_zeromq_bind_endpoint(normalized_endpoint)
    return normalized_endpoint


def _validate_zeromq_bind_endpoint(endpoint: str) -> None:
    """校验 ZeroMQ bind endpoint 的基本格式。"""

    scheme = endpoint.split("://", 1)[0].lower()
    if scheme != "tcp":
        return
    parsed_endpoint = _parse_zeromq_tcp_bind_endpoint(endpoint)
    if parsed_endpoint is None:
        raise InvalidRequestError(
            "ZeroMQ tcp bind_endpoint 格式必须是 tcp://host:port",
            details={"bind_endpoint": endpoint},
        )


def _zeromq_bind_endpoints_conflict(left_endpoint: str, right_endpoint: str) -> bool:
    """判断两个 ZeroMQ bind endpoint 是否会占用同一监听资源。"""

    left_tcp = _parse_zeromq_tcp_bind_endpoint(left_endpoint)
    right_tcp = _parse_zeromq_tcp_bind_endpoint(right_endpoint)
    if left_tcp is None or right_tcp is None:
        return left_endpoint == right_endpoint
    left_host, left_port = left_tcp
    right_host, right_port = right_tcp
    if left_port != right_port:
        return False
    return (
        left_host == right_host
        or _is_zeromq_tcp_wildcard_host(left_host)
        or _is_zeromq_tcp_wildcard_host(right_host)
    )


def _parse_zeromq_tcp_bind_endpoint(endpoint: str) -> tuple[str, int] | None:
    """解析 tcp://host:port 形式的 ZeroMQ endpoint。"""

    if not endpoint.lower().startswith("tcp://"):
        return None
    address = endpoint[6:]
    if not address:
        return None
    if address.startswith("["):
        closing_index = address.find("]")
        if closing_index <= 1:
            return None
        host = address[1:closing_index].strip().lower()
        port_text = address[closing_index + 1 :]
        if not port_text.startswith(":"):
            return None
        port_text = port_text[1:]
    else:
        if ":" not in address:
            return None
        host, port_text = address.rsplit(":", 1)
        host = host.strip().lower()
    if not host or not port_text:
        return None
    try:
        port = int(port_text)
    except ValueError:
        return None
    if port <= 0 or port > 65535:
        return None
    return host, port


def _is_zeromq_tcp_wildcard_host(host: str) -> bool:
    """判断 ZeroMQ tcp bind host 是否是通配监听。"""

    return host in {"*", "0.0.0.0", "::"}


def _with_resource_updated_by(
    metadata: dict[str, object],
    updated_by: str | None,
) -> dict[str, object]:
    """把 TriggerSource 资源最近修改主体写入 metadata。"""

    payload = dict(metadata)
    normalized_updated_by = _normalize_optional_str(updated_by)
    if normalized_updated_by is not None:
        payload["updated_by"] = normalized_updated_by
    return payload


def _is_creation_attempt_id(value: str) -> bool:
    """校验网页向导使用的小写 UUID 创建请求标识。"""

    try:
        return str(UUID(value, version=4)) == value
    except ValueError:
        return False


def _closed_creation_attempt_path(
    project_id: str, source_id: str, attempt_id: str, principal_id: str | None
) -> str:
    """按项目、入口、创建请求和提交主体隔离确认记录。"""

    key = sha256("\0".join((source_id, attempt_id, principal_id or "")).encode()).hexdigest()
    return f"projects/{project_id}/workflows/trigger-creation-results/{key}.json"


def _now_isoformat() -> str:
    """返回当前 UTC 时间字符串。"""

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
