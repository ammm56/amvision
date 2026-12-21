"""异常停机只认进程组回收结果或上次开机的运行证据，不补造 worker 回执。"""

import logging
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import psutil

from backend.nodes.node_pack_leases import pack_usage
from backend.service.application.errors import ResourceConflictError, ServiceError
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

from ..runtime_app_events import (
    append_workflow_app_runtime_event,
    read_workflow_app_runtime_events,
)
from .metadata import now_isoformat

logger = logging.getLogger(__name__)


def require_shutdown_resolved(manager, runtime, get_runtime):
    """启动或换版前重查未确认的停机，避免覆盖尚未释放的资源记录。"""
    if "shutdown" not in runtime.health_summary:
        return runtime
    shutdown = runtime.health_summary["shutdown"]
    if isinstance(shutdown, dict) and shutdown.get("confirmed") is True:
        return runtime
    rid = runtime.workflow_runtime_id
    reconcile_stops(manager, rid)
    current = get_runtime(rid)
    if "shutdown" in current.health_summary:
        raise ResourceConflictError(
            "上次停止尚未确认资源释放，请检查运行事件和触发入口",
            details={"workflow_runtime_id": rid},
        )
    return current


def _exit_evidence(manager, runtime, revision, shutdown):
    """按版本核对真实回收结果，或从连续运行事件证明进程属于上次开机。"""
    if shutdown.get("reason") == "already_exited":
        if (
            shutdown.get("group_reaped") is True
            and shutdown.get("generation") == runtime.revision_generation
            and shutdown.get("revision_id") == runtime.active_revision_id
        ):
            return "process_group_reaped"
        return None
    if shutdown.get("reason") != "missing_receipt":
        return None
    events = read_workflow_app_runtime_events(
        manager.dataset_storage, runtime.workflow_runtime_id
    )
    if (
        not events
        or events[-1].event_type != "runtime.stopped"
        or events[-1].created_at != runtime.last_stopped_at
    ):
        return None
    expected = events[-1].sequence
    for event in reversed(events):
        if event.sequence != expected:
            return None
        expected -= 1
        if event.event_type == "runtime.stopped":
            continue
        if event.event_type == "runtime.recovery_failed":
            recovery = event.payload["health_summary"]["recovery"]
            if (
                recovery["revision_id"] != runtime.active_revision_id
                or recovery["generation"] != runtime.revision_generation
                or recovery["error"]["details"].get("requires_republish") is not True
            ):
                return None
            continue
        if event.event_type not in {"runtime.started", "runtime.recovered"}:
            return None
        pid = event.payload.get("worker_process_id")
        resources = event.payload["health_summary"]["worker_resources"]
        when = datetime.fromisoformat(event.created_at)
        if (
            type(pid) is not int
            or pid <= 0
            or when.tzinfo is None
            or when < datetime.fromisoformat(revision.created_at)
            or event.payload.get("loaded_snapshot_fingerprint")
            != revision.expected_snapshot_fingerprint
            or resources.get("active_count") != 0
            or resources.get("expired_operation") is not None
        ):
            return None
        boot = psutil.boot_time()
        if when.timestamp() >= boot:
            return None
        try:
            if psutil.Process(pid).create_time() <= boot:
                return None
        except psutil.NoSuchProcess:
            pass
        return {"previous_boot": boot, "worker_pid": pid, "sequence": event.sequence}
    return None


def _idle(manager, unit, rid):
    """持有实例控制锁时检查本机句柄、异步任务、持久化运行和触发监听。"""
    with manager._lock:
        if (
            rid in manager._handles
            or rid in manager._recovery_threads
            or any(
                h.workflow_runtime_id == rid
                for h in manager._retained_resource_handles.values()
            )
        ):
            return False
    if (
        manager.list_execution_token_run_ids(rid)
        or manager.list_async_run_ids(rid)
        or unit.workflow_runtime.list_active_workflow_runs_for_runtime(rid)
    ):
        return False
    ports = set()
    for source in unit.workflow_trigger_sources.list_trigger_sources_by_runtime(rid):
        if (
            source.enabled
            or source.desired_state != "stopped"
            or source.observed_state != "stopped"
            or not manager.trigger_health
            or manager.trigger_health(source.trigger_source_id).get("managed")
            is not False
        ):
            return False
        endpoint = source.transport_config.get("bind_endpoint")
        if endpoint:
            parsed = urlsplit(endpoint)
            if parsed.scheme != "tcp" or not parsed.port:
                return False
            ports.add(parsed.port)
    return not ports or not any(
        c.status == psutil.CONN_LISTEN and c.laddr.port in ports
        for c in psutil.net_connections(kind="tcp")
    )


def _reconcile(manager, rid, affected):
    """在节点包排他租约内按停止状态、版本和更新时间进行条件更新。"""
    unit = SqlAlchemyUnitOfWork(manager.session_factory.create_session())
    try:
        repo = unit.workflow_runtime
        runtime = repo.get_workflow_app_runtime(rid)
        if (
            not runtime
            or runtime.desired_state != "stopped"
            or runtime.observed_state != "stopped"
            or runtime.worker_process_id is not None
            or runtime.worker_instance_id is not None
            or not runtime.active_revision_id
            or runtime.desired_revision_id != runtime.active_revision_id
        ):
            return
        shutdown = runtime.health_summary.get("shutdown")
        if not isinstance(shutdown, dict) or shutdown.get("confirmed") is not False:
            return
        revision = repo.get_workflow_runtime_revision(runtime.active_revision_id)
        if (
            not revision
            or revision.workflow_runtime_id != rid
            or revision.generation != runtime.revision_generation
        ):
            return
        version = repo.get_workflow_app_version(revision.workflow_app_version_id)
        if (
            not version
            or version.project_id != runtime.project_id
            or version.application_id != runtime.application_id
        ):
            return
        deps = manager.dataset_storage.read_json(version.dependency_manifest_object_key)
        packs = {item["node_pack_id"] for item in deps["node_packs"]}
        packs.update((deps.get("execution_lock") or {}).get("packages", {}))
        if affected is not None and not packs.intersection(affected):
            return
        proof = _exit_evidence(manager, runtime, revision, shutdown)
        if not proof:
            return
        with pack_usage(
            Path(manager.settings.custom_nodes.installation_root), packs, exclusive=True
        ):
            if not _idle(manager, unit, rid):
                return
            summary = dict(runtime.health_summary)
            summary["shutdown_recovery"] = {
                "original": summary.pop("shutdown"),
                "evidence": proof,
            }
            stopped = replace(
                runtime, health_summary=summary, updated_at=now_isoformat()
            )
            if not repo.update_workflow_app_runtime_state_if_current(
                stopped,
                expected_generation=runtime.revision_generation,
                expected_revision_id=runtime.desired_revision_id,
                expected_worker_instance_id=None,
                expected_desired_state="stopped",
                expected_observed_state="stopped",
                expected_updated_at=runtime.updated_at,
            ):
                return
            unit.commit()
    finally:
        unit.close()
    append_workflow_app_runtime_event(
        dataset_storage=manager.dataset_storage,
        service_event_bus=manager.service_event_bus,
        session_factory=manager.session_factory,
        workflow_app_runtime=stopped,
        event_type="runtime.shutdown_recovered",
        message="异常停机后已核实原进程退出，任务和资源均已释放",
    )


def reconcile_stops(manager, runtime_id=None, *, affected=None):
    """只复核异常停止实例。证据不全、状态变化或查询失败时保持原有保护。"""
    if runtime_id is None:
        unit = SqlAlchemyUnitOfWork(manager.session_factory.create_session())
        try:
            ids = [
                r.workflow_runtime_id
                for r in unit.workflow_runtime.list_all_workflow_app_runtimes()
                if r.observed_state == "stopped"
                and isinstance(r.health_summary.get("shutdown"), dict)
                and r.health_summary["shutdown"].get("confirmed") is False
            ]
        finally:
            unit.close()
    else:
        ids = [runtime_id]
    for rid in ids:
        try:
            with manager.runtime_lifecycle_guard(rid, acquisition_mode="reject"):
                _reconcile(manager, rid, affected)
        except (
            ServiceError,
            OSError,
            psutil.Error,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ) as error:
            logger.warning("无法核实运行实例停机状态 %s: %s", rid, type(error).__name__)
