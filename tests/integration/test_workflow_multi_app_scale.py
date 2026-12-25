"""工控机多应用并发规模（1 -> 4 -> 8 -> 16 正式发布实例）资源、千次调用分位延迟与并发恢复限幅基线测试。"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from time import perf_counter, sleep
from types import SimpleNamespace

import psutil
import pytest
from starlette.requests import Request

from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.workflows.worker.manager import (
    WorkflowRuntimeWorkerManager,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
    BackendServiceWorkflowRuntimeConfig,
)
from tests.api_test_support import build_test_headers
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_runtime_invoke_api import _create_runtime_api_client
from tests.test_workflow_startup_baseline_and_cropping import _build_multi_group_app


def _parse_tiers() -> list[int]:
    """解析待验证的实例并发梯度（默认 1,4,8,16）。"""

    raw = os.getenv("AMVAR_SCALE_TIERS", "1,4,8,16")
    return [int(part.strip()) for part in raw.split(",") if part.strip()]


def _percentile(sorted_values: list[float], p: float) -> float:
    """按最近秩算法计算已排序样本的百分位（毫秒）。"""

    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, round(p * (len(sorted_values) - 1))))
    return round(sorted_values[idx], 2)


def _private_bytes(proc: psutil.Process) -> int:
    """读取 Windows 进程私有工作集字节数，避免多进程共享内存重复累加。"""

    mi = proc.memory_info()
    return int(getattr(mi, "private", mi.rss))


def _collect_process_tree_metrics(manager, active_rids: list[str]) -> dict[str, object]:
    """汇总父进程、全部活跃 Worker 进程与项目设备宿主进程的私有内存、RSS、线程和句柄。"""

    worker_handles = []
    for rid in active_rids:
        if rid in manager._groups:
            worker_handles.extend(manager._groups[rid].members.values())
        elif rid in manager._handles:
            worker_handles.append(manager._handles[rid])

    worker_pids = {h.process.pid for h in worker_handles if h.process is not None}
    host_pids = {
        h.process.pid
        for h in getattr(manager.project_runtime, "_hosts", {}).values()
        if getattr(h, "process", None) is not None
    }
    parent_pid = os.getpid()

    worker_procs = [psutil.Process(pid) for pid in sorted(worker_pids)]
    tree_pids = sorted(worker_pids | host_pids | {parent_pid})
    tree_procs = [psutil.Process(pid) for pid in tree_pids]

    workers_private_mib = round(
        sum(_private_bytes(p) for p in worker_procs) / (1024**2), 2
    )
    workers_rss_mib = round(
        sum(p.memory_info().rss for p in worker_procs) / (1024**2), 2
    )
    tree_private_mib = round(
        sum(_private_bytes(p) for p in tree_procs) / (1024**2), 2
    )
    tree_rss_mib = round(sum(p.memory_info().rss for p in tree_procs) / (1024**2), 2)
    tree_threads = sum(p.num_threads() for p in tree_procs)
    tree_handles = sum(int(getattr(p, "num_handles", lambda: 0)()) for p in tree_procs)

    worker_count = max(1, len(worker_procs))
    return {
        "worker_processes": len(worker_procs),
        "device_host_processes": len(host_pids),
        "tree_processes": len(tree_procs),
        "workers_private_mib": workers_private_mib,
        "workers_rss_mib": workers_rss_mib,
        "avg_worker_private_mib": round(workers_private_mib / worker_count, 2),
        "avg_worker_rss_mib": round(workers_rss_mib / worker_count, 2),
        "tree_private_mib": tree_private_mib,
        "tree_rss_mib": tree_rss_mib,
        "tree_threads": tree_threads,
        "tree_handles": tree_handles,
        "host_avail_gib": round(psutil.virtual_memory().available / (1024**3), 2),
    }


def test_workflow_multi_app_workstation_scale_profile(tmp_path: Path) -> None:
    """按工控机梯度（1/4/8/16 正式发布实例）核对全部实例 /status、1000 次正式调用分位延迟与整树双内存。"""

    tiers = _parse_tiers()
    calls_per_tier = int(os.getenv("AMVAR_SCALE_CALLS_PER_TIER", "1000"))
    client, factory, storage = _create_runtime_api_client(
        tmp_path,
        database_name="scale-profile.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    results: list[dict[str, object]] = []
    try:
        with client:
            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            manager = service.worker_manager
            max_apps = max(tiers)

            # 预先保存并正式发布应用版本（偶数 1 执行组、奇数 2 执行组，模拟混合产线工位）
            published_versions: list[tuple[str, str]] = []
            for idx in range(max_apps):
                group_count = 2 if (idx % 2 == 1) else 1
                tpl, app = _build_multi_group_app(
                    group_count=group_count,
                    with_custom_hello_in_default=(idx % 3 == 0),
                )
                tpl_id = f"scale-tpl-{idx}"
                app_id = f"scale-app-{idx}"
                tpl = tpl.model_copy(update={"template_id": tpl_id})
                app = app.model_copy(
                    update={
                        "application_id": app_id,
                        "template_ref": app.template_ref.model_copy(
                            update={"template_id": tpl_id}
                        ),
                    }
                )
                files.save_template(project_id="project-1", template=tpl)
                files.save_application(project_id="project-1", application=app)
                version_id = _publish_current_draft(
                    client=client,
                    headers=headers,
                    application_id=app_id,
                    release_notes=f"scale-v1-{idx}",
                )
                published_versions.append((app_id, version_id))

            active_rids: list[str] = []
            for tier in tiers:
                avail_gib = psutil.virtual_memory().available / (1024**3)
                if avail_gib < 4.0 and tier > len(active_rids):
                    results.append(
                        {
                            "tier_apps": tier,
                            "skipped_low_memory_avail_gib": round(avail_gib, 2),
                        }
                    )
                    break

                batch_start = perf_counter()
                to_start = published_versions[len(active_rids) : tier]
                for app_id, version_id in to_start:
                    created = client.post(
                        "/api/v1/workflows/app-runtimes",
                        json={
                            "project_id": "project-1",
                            "workflow_app_version_id": version_id,
                            "display_name": app_id,
                        },
                        headers=headers,
                    )
                    assert created.status_code == 201, created.text
                    rid = created.json()["workflow_runtime_id"]
                    started = client.post(
                        f"/api/v1/workflows/app-runtimes/{rid}/start",
                        headers=headers,
                    )
                    assert started.status_code == 200, started.text
                    active_rids.append(rid)
                delta_start_s = round(perf_counter() - batch_start, 3)

                # 1) 不做手动 monitor.refresh()，逐一核对全部 N 个活跃实例 /status 全部 200 ready=True
                status_latencies: list[float] = []
                for rid in active_rids:
                    t_st = perf_counter()
                    st = client.get(
                        f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                        headers=headers,
                    )
                    status_latencies.append((perf_counter() - t_st) * 1000.0)
                    assert st.status_code == 200, f"{rid} status={st.status_code}: {st.text}"
                    assert st.json()["ready"] is True, st.json()

                # 2) 预热调用（每个活跃实例 2 次，不计入正式延迟分位）
                for rid in active_rids:
                    for _ in range(2):
                        warm = client.post(
                            f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                            json={},
                            headers=headers,
                        )
                        assert warm.status_code == 200, warm.text

                # 3) 正式统计：每档至少 1000 次业务调用，按实例分片并行调度（同一实例组内严格串行、跨实例并行），避免测试端自造组内忙碰撞
                outcomes = {
                    "succeeded": 0,
                    "rejected": 0,
                    "failed": 0,
                    "timed_out": 0,
                }
                outcomes_lock = Lock()
                base_per_inst, remainder = divmod(calls_per_tier, len(active_rids))
                per_instance_plan = [
                    (rid, base_per_inst + (1 if idx < remainder else 0))
                    for idx, rid in enumerate(active_rids)
                ]

                def run_instance_batch(
                    item: tuple[str, int],
                    *,
                    _outcomes: dict[str, int] = outcomes,
                    _lock: Lock = outcomes_lock,
                ) -> list[float]:
                    rid, count = item
                    local_latencies: list[float] = []
                    for _ in range(count):
                        t0 = perf_counter()
                        try:
                            r = client.post(
                                f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                                json={},
                                headers=headers,
                            )
                        except TimeoutError:
                            with _lock:
                                _outcomes["timed_out"] += 1
                            continue
                        elapsed_ms = (perf_counter() - t0) * 1000.0
                        with _lock:
                            if r.status_code == 200:
                                _outcomes["succeeded"] += 1
                                local_latencies.append(elapsed_ms)
                            elif r.status_code in {409, 429, 503}:
                                _outcomes["rejected"] += 1
                            elif r.status_code == 504:
                                _outcomes["timed_out"] += 1
                            else:
                                _outcomes["failed"] += 1
                    return local_latencies

                pool_size = min(8, len(active_rids))
                with ThreadPoolExecutor(max_workers=pool_size) as pool:
                    batch_lists = list(pool.map(run_instance_batch, per_instance_plan))

                latencies = sorted(v for sublist in batch_lists for v in sublist)
                assert outcomes["succeeded"] == calls_per_tier, outcomes
                assert outcomes["rejected"] == 0, outcomes
                assert outcomes["failed"] == 0, outcomes
                assert outcomes["timed_out"] == 0, outcomes

                tree_metrics = _collect_process_tree_metrics(manager, active_rids)
                results.append(
                    {
                        "tier_apps": len(active_rids),
                        "incremental_start_s": delta_start_s,
                        "all_instances_status_checked": len(active_rids),
                        "status_p99_ms": _percentile(sorted(status_latencies), 0.99),
                        "formal_calls": calls_per_tier,
                        "outcomes": outcomes,
                        "invoke_p50_ms": _percentile(latencies, 0.50),
                        "invoke_p95_ms": _percentile(latencies, 0.95),
                        "invoke_p99_ms": _percentile(latencies, 0.99),
                        "invoke_max_ms": round(latencies[-1], 2),
                        **tree_metrics,
                    }
                )

            # 批量停止并验证 0 残留 Worker 与设备宿主进程
            stop_started = perf_counter()
            for rid in active_rids:
                resp = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/stop",
                    headers=headers,
                )
                assert resp.status_code == 200, resp.text
            batch_stop_s = round(perf_counter() - stop_started, 3)
            assert not manager._groups and not manager._handles
            assert not getattr(manager.project_runtime, "_hosts", {})

            print("\n=== MULTI-APP WORKSTATION SCALE PROFILE (1000 CALLS/TIER) ===")
            print(
                json.dumps(
                    {"tiers": results, "batch_stop_s": batch_stop_s},
                    ensure_ascii=False,
                    indent=2,
                ),
                flush=True,
            )
    finally:
        factory.engine.dispose()


def test_simultaneous_multi_instance_recovery_respects_three_concurrency_limits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 6 个双组实例（12 个 Worker）同时恢复时，严格遵守 runtime=2 / group=2 / worker_spawn=3 三重并发上限。"""

    import psutil as psutil_mod

    monkeypatch.setattr(psutil_mod, "cpu_count", lambda: 16)
    monkeypatch.setattr(
        psutil_mod,
        "virtual_memory",
        lambda: SimpleNamespace(available=16 * 1024**3),
    )

    client, factory, storage = _create_runtime_api_client(
        tmp_path,
        database_name="simultaneous-recovery.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    rids: list[str] = []
    try:
        # 阶段 1：创建并启动 6 个正式发布双组实例（落库 desired_state='running'），然后模拟服务退出
        with client:
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            for idx in range(6):
                tpl, app = _build_multi_group_app(
                    group_count=2, with_custom_hello_in_default=(idx % 2 == 0)
                )
                tpl_id = f"rec-tpl-{idx}"
                app_id = f"rec-app-{idx}"
                tpl = tpl.model_copy(update={"template_id": tpl_id})
                app = app.model_copy(
                    update={
                        "application_id": app_id,
                        "template_ref": app.template_ref.model_copy(
                            update={"template_id": tpl_id}
                        ),
                    }
                )
                files.save_template(project_id="project-1", template=tpl)
                files.save_application(project_id="project-1", application=app)
                ver_id = _publish_current_draft(
                    client=client,
                    headers=headers,
                    application_id=app_id,
                    release_notes=f"rec-v1-{idx}",
                )
                created = client.post(
                    "/api/v1/workflows/app-runtimes",
                    json={
                        "project_id": "project-1",
                        "workflow_app_version_id": ver_id,
                        "display_name": app_id,
                    },
                    headers=headers,
                )
                assert created.status_code == 201, created.text
                rid = created.json()["workflow_runtime_id"]
                assert (
                    client.post(
                        f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers
                    ).status_code
                    == 200
                )
                rids.append(rid)

        # 确认数据库中 6 个实例仍保持 desired_state='running'
        uow = SqlAlchemyUnitOfWork(factory.create_session())
        try:
            for rid in rids:
                row = uow.workflow_runtime.get_workflow_app_runtime(rid)
                assert row is not None and row.desired_state == "running"
        finally:
            uow.close()

        # 阶段 2：用全新管理器以 (runtime=2, group=2, worker_spawn=3) 并发恢复，实测峰值并发
        custom_root = Path(__file__).resolve().parents[2] / "custom_nodes"
        recovery_settings = BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(tmp_path / "queue")),
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(custom_root)),
            workflow_runtime=BackendServiceWorkflowRuntimeConfig(
                runtime_startup_parallelism=2,
                group_startup_parallelism=2,
                worker_spawn_parallelism=3,
            ),
        )
        fresh_manager = WorkflowRuntimeWorkerManager(
            settings=recovery_settings,
            session_factory=factory,
            dataset_storage=storage,
        )
        assert fresh_manager._spawn_limit == 2
        assert fresh_manager._group_spawn_limit == 2
        assert fresh_manager._worker_spawn_limit == 3

        counter_lock = Lock()
        active_runtimes = 0
        peak_runtimes = 0
        active_spawns = 0
        peak_spawns = 0

        orig_recover = fresh_manager._recover_desired_runtime
        orig_spawn = fresh_manager._spawn_worker

        def tracked_recover(*args, **kwargs):
            nonlocal active_runtimes, peak_runtimes
            with counter_lock:
                active_runtimes += 1
                peak_runtimes = max(peak_runtimes, active_runtimes)
            try:
                sleep(0.05)
                return orig_recover(*args, **kwargs)
            finally:
                with counter_lock:
                    active_runtimes -= 1

        def tracked_spawn(*args, **kwargs):
            nonlocal active_spawns, peak_spawns
            with counter_lock:
                active_spawns += 1
                peak_spawns = max(peak_spawns, active_spawns)
            try:
                sleep(0.05)
                return orig_spawn(*args, **kwargs)
            finally:
                with counter_lock:
                    active_spawns -= 1

        fresh_manager._recover_desired_runtime = tracked_recover
        fresh_manager._spawn_worker = tracked_spawn

        t0 = perf_counter()
        fresh_manager.start()
        recovery_wall_s = round(perf_counter() - t0, 3)
        try:
            assert peak_runtimes == 2, f"peak_runtimes={peak_runtimes}, expected 2"
            assert 2 <= peak_spawns <= 3, f"peak_spawns={peak_spawns}, expected 2..3"
            assert len(fresh_manager._groups) == 6
            total_workers = sum(
                len(g.members) for g in fresh_manager._groups.values()
            )
            assert total_workers == 12
            for rid in rids:
                assert fresh_manager.is_runtime_available(rid)

            print("\n=== SIMULTANEOUS MULTI-INSTANCE RECOVERY PROFILE ===")
            print(
                json.dumps(
                    {
                        "recovered_instances": len(rids),
                        "recovered_workers": total_workers,
                        "limits": {"runtime": 2, "group": 2, "worker_spawn": 3},
                        "peak_concurrent_runtimes": peak_runtimes,
                        "peak_concurrent_spawns": peak_spawns,
                        "recovery_wall_s": recovery_wall_s,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                flush=True,
            )
        finally:
            fresh_manager.stop()
            assert not fresh_manager._groups and not fresh_manager._handles
    finally:
        factory.engine.dispose()
