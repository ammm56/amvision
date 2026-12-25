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

from backend.contracts.workflows.workflow_graph import (
    FlowApplicationBinding,
    WorkflowGraphInput,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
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


def _build_echo_scale_app(idx: int, *, group_count: int):
    """构造可逐次携带唯一请求令牌并原样回显业务结果的正式发布应用，防止串结果或静默失败。"""

    tpl, app = _build_multi_group_app(
        group_count=group_count,
        with_custom_hello_in_default=True,
        greeting=f"Inst{idx}",
    )
    tpl_id = f"scale-tpl-{idx}"
    app_id = f"scale-app-{idx}"
    tpl = tpl.model_copy(
        update={
            "template_id": tpl_id,
            "template_inputs": (
                WorkflowGraphInput(
                    input_id="req_name",
                    display_name="请求令牌",
                    payload_type_id="value.v1",
                    target_node_id="hello_default",
                    target_port="name",
                ),
            ),
        }
    )
    app = app.model_copy(
        update={
            "application_id": app_id,
            "template_ref": app.template_ref.model_copy(
                update={"template_id": tpl_id}
            ),
            "bindings": (
                FlowApplicationBinding(
                    binding_id="req_name",
                    direction="input",
                    template_port_id="req_name",
                    binding_kind="api-request",
                ),
                *app.bindings,
            ),
        }
    )
    return tpl, app


def test_workflow_multi_app_workstation_scale_profile(tmp_path: Path) -> None:
    """按工控机梯度（1/4/8/16 正式发布实例与同等 1/4/8/16 真实并发客户端）核对 1000 次业务结果一一对应与 1000 次 /status 分位。"""

    tiers = _parse_tiers()
    calls_per_tier = int(os.getenv("AMVAR_SCALE_CALLS_PER_TIER", "1000"))
    status_samples_per_tier = int(os.getenv("AMVAR_SCALE_STATUS_SAMPLES", "1000"))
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

            # 预先保存并正式发布应用版本（偶数 1 执行组、奇数 2 执行组，每个实例带独立问候前缀与令牌回显）
            published_versions: list[tuple[int, str, str]] = []
            for idx in range(max_apps):
                group_count = 2 if (idx % 2 == 1) else 1
                tpl, app = _build_echo_scale_app(idx, group_count=group_count)
                files.save_template(project_id="project-1", template=tpl)
                files.save_application(project_id="project-1", application=app)
                version_id = _publish_current_draft(
                    client=client,
                    headers=headers,
                    application_id=app.application_id,
                    release_notes=f"scale-v1-{idx}",
                )
                published_versions.append((idx, app.application_id, version_id))

            active_rids: list[str] = []
            rid_to_idx: dict[str, int] = {}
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
                for idx, app_id, version_id in to_start:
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
                    rid_to_idx[rid] = idx
                delta_start_s = round(perf_counter() - batch_start, 3)

                # 1) 无需手动 monitor.refresh()，先核对全部 N 个实例 /status 均即时 200 ready=True
                for rid in active_rids:
                    st = client.get(
                        f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                        headers=headers,
                    )
                    assert st.status_code == 200, f"{rid} status={st.status_code}: {st.text}"
                    assert st.json()["ready"] is True, st.json()

                # 2) 预热调用（每个活跃实例 2 次，核对业务回显，不计入正式延迟分位）
                for rid in active_rids:
                    inst_idx = rid_to_idx[rid]
                    for w_seq in range(2):
                        tok = f"warm-{inst_idx}-{w_seq}"
                        warm = client.post(
                            f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                            json={"input_bindings": {"req_name": {"value": tok}}},
                            headers=headers,
                        )
                        assert warm.status_code == 200, warm.text
                        wbody = warm.json()
                        assert wbody["state"] == "succeeded", wbody
                        assert (
                            wbody["outputs"]["out_default"]["value"]
                            == f"Inst{inst_idx}, {tok}!"
                        )

                # 3) 正式统计：每档 1000 次业务调用 + 1000 次并发 /status 采样，客户端并发数与实例档位一致（1/4/8/16）
                outcomes = {
                    "succeeded": 0,
                    "output_mismatch": 0,
                    "rejected_409_busy": 0,
                    "failed": 0,
                    "timed_out": 0,
                }
                status_stats = {"ok": 0, "not_ready": 0, "timed_out": 0}
                outcomes_lock = Lock()
                base_per_inst, remainder = divmod(calls_per_tier, len(active_rids))
                per_instance_plan = [
                    (rid, rid_to_idx[rid], base_per_inst + (1 if pos < remainder else 0))
                    for pos, rid in enumerate(active_rids)
                ]

                def run_instance_batch(
                    item: tuple[str, int, int],
                    *,
                    _outcomes: dict[str, int] = outcomes,
                    _lock: Lock = outcomes_lock,
                    _tier: int = tier,
                ) -> list[float]:
                    rid, inst_idx, count = item
                    local_latencies: list[float] = []
                    for seq in range(count):
                        token = f"t{_tier}-i{inst_idx}-s{seq}"
                        expected_out = f"Inst{inst_idx}, {token}!"
                        t0 = perf_counter()
                        try:
                            r = client.post(
                                f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                                json={"input_bindings": {"req_name": {"value": token}}},
                                headers=headers,
                            )
                        except TimeoutError:
                            with _lock:
                                _outcomes["timed_out"] += 1
                            continue
                        elapsed_ms = (perf_counter() - t0) * 1000.0
                        with _lock:
                            if r.status_code == 200:
                                body = r.json()
                                actual = (
                                    body.get("outputs", {})
                                    .get("out_default", {})
                                    .get("value")
                                )
                                if body.get("state") == "succeeded" and actual == expected_out:
                                    _outcomes["succeeded"] += 1
                                    local_latencies.append(elapsed_ms)
                                else:
                                    _outcomes["output_mismatch"] += 1
                            elif (
                                r.status_code == 409
                                and r.json().get("error", {}).get("code")
                                == "workflow_runtime_busy"
                            ):
                                _outcomes["rejected_409_busy"] += 1
                            elif r.status_code == 504:
                                _outcomes["timed_out"] += 1
                            else:
                                _outcomes["failed"] += 1
                    return local_latencies

                def sample_status_batch(
                    sample_count: int,
                    *,
                    _rids: tuple[str, ...] = tuple(active_rids),
                    _stats: dict[str, int] = status_stats,
                    _lock: Lock = outcomes_lock,
                ) -> list[float]:
                    local_st: list[float] = []
                    n_rids = len(_rids)
                    for i in range(sample_count):
                        rid = _rids[i % n_rids]
                        t0 = perf_counter()
                        try:
                            st_resp = client.get(
                                f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                                headers=headers,
                            )
                        except TimeoutError:
                            with _lock:
                                _stats["timed_out"] += 1
                            continue
                        local_st.append((perf_counter() - t0) * 1000.0)
                        with _lock:
                            if st_resp.status_code == 200 and st_resp.json().get("ready") is True:
                                _stats["ok"] += 1
                            else:
                                _stats["not_ready"] += 1
                    return local_st

                # 真实并发度：1/4/8/16 个业务客户端线程 + 4 个并发 /status 采样线程同时施压
                status_workers = 4
                st_base, st_rem = divmod(status_samples_per_tier, status_workers)
                status_chunks = [
                    st_base + (1 if idx < st_rem else 0) for idx in range(status_workers)
                ]
                with ThreadPoolExecutor(
                    max_workers=len(active_rids) + status_workers
                ) as pool:
                    biz_futures = [
                        pool.submit(run_instance_batch, item) for item in per_instance_plan
                    ]
                    st_futures = [
                        pool.submit(sample_status_batch, chunk) for chunk in status_chunks
                    ]
                    batch_lists = [f.result() for f in biz_futures]
                    st_lists = [f.result() for f in st_futures]

                latencies = sorted(v for sublist in batch_lists for v in sublist)
                status_latencies = sorted(v for sublist in st_lists for v in sublist)
                assert outcomes["succeeded"] == calls_per_tier, outcomes
                assert outcomes["output_mismatch"] == 0, outcomes
                assert outcomes["rejected_409_busy"] == 0, outcomes
                assert outcomes["failed"] == 0, outcomes
                assert outcomes["timed_out"] == 0, outcomes
                assert status_stats["ok"] == status_samples_per_tier, status_stats
                assert status_stats["not_ready"] == 0, status_stats
                assert status_stats["timed_out"] == 0, status_stats

                tree_metrics = _collect_process_tree_metrics(manager, active_rids)
                results.append(
                    {
                        "tier_apps": len(active_rids),
                        "concurrent_clients": len(active_rids),
                        "incremental_start_s": delta_start_s,
                        "status_samples": status_samples_per_tier,
                        "status_p50_ms": _percentile(status_latencies, 0.50),
                        "status_p95_ms": _percentile(status_latencies, 0.95),
                        "status_p99_ms": _percentile(status_latencies, 0.99),
                        "status_max_ms": round(status_latencies[-1], 2),
                        "status_timeouts": status_stats["timed_out"],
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

            print("\n=== MULTI-APP WORKSTATION SCALE PROFILE (1000 CALLS + 1000 STATUS/TIER) ===")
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


def test_overload_exact_409_busy_no_ghost_execution_and_recovery(
    tmp_path: Path,
) -> None:
    """验证过载精确返回 HTTP 409 + workflow_runtime_busy、被拒请求零执行、释放后立即恢复计数 1..5。"""

    from backend.contracts.workflows.workflow_graph import (
        WorkflowGraphNode,
        WorkflowGraphOutput,
        WorkflowGraphTemplate,
        FlowApplication,
        FlowTemplateReference,
    )

    client, factory, storage = _create_runtime_api_client(
        tmp_path,
        database_name="overload-409-busy.db",
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with client:
            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl = WorkflowGraphTemplate(
                template_id="tpl-overload-counter",
                template_version="1.0.0",
                display_name="过载防幽灵执行计数应用",
                nodes=(
                    WorkflowGraphNode(
                        node_id="get_node",
                        node_type_id="core.logic.project.get",
                        parameters={"name": "overload_exec_count", "default": 0},
                    ),
                    WorkflowGraphNode(
                        node_id="inc_node",
                        node_type_id="core.logic.project.increment",
                        parameters={"name": "overload_exec_count"},
                    ),
                ),
                edges=(),
                template_inputs=(),
                template_outputs=(
                    WorkflowGraphOutput(
                        output_id="before_count",
                        display_name="调用前累计次数",
                        payload_type_id="value.v1",
                        source_node_id="get_node",
                        source_port="value",
                    ),
                    WorkflowGraphOutput(
                        output_id="delta",
                        display_name="本次增量",
                        payload_type_id="value.v1",
                        source_node_id="inc_node",
                        source_port="value",
                    ),
                ),
            )
            app = FlowApplication(
                application_id="app-overload-counter",
                display_name="过载防幽灵执行计数应用",
                template_ref=FlowTemplateReference(
                    template_id="tpl-overload-counter",
                    template_version="1.0.0",
                    source_uri="templates/tpl-overload-counter/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="before_count",
                        direction="output",
                        template_port_id="before_count",
                        binding_kind="http-response",
                    ),
                    FlowApplicationBinding(
                        binding_id="delta",
                        direction="output",
                        template_port_id="delta",
                        binding_kind="http-response",
                    ),
                ),
                metadata={"project_id": "project-1"},
            )
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=app)
            version_id = _publish_current_draft(
                client=client,
                headers=headers,
                application_id=app.application_id,
                release_notes="overload-v1",
            )
            created = client.post(
                "/api/v1/workflows/app-runtimes",
                json={
                    "project_id": "project-1",
                    "workflow_app_version_id": version_id,
                    "display_name": "过载测试实例",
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

            # 1) 通过正式准入锁住唯一执行权，模拟工位正忙
            admitted = service.admit_sync_workflow_run(
                rid,
                WorkflowRuntimeInvokeRequest(input_bindings={}),
                created_by="overload-holder",
            )
            try:
                def fire_busy(_: int) -> tuple[int, str | None]:
                    r = client.post(
                        f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                        json={},
                        headers=headers,
                    )
                    code = (
                        r.json().get("error", {}).get("code")
                        if r.headers.get("content-type", "").startswith("application/json")
                        else None
                    )
                    return r.status_code, code

                with ThreadPoolExecutor(max_workers=12) as pool:
                    busy_results = list(pool.map(fire_busy, range(12)))
                assert all(
                    status == 409 and code == "workflow_runtime_busy"
                    for status, code in busy_results
                ), busy_results
            finally:
                held_result = service.invoke_admitted_sync_workflow_run(admitted)
            assert held_result.raw_outputs["before_count"]["value"] == 0, held_result.raw_outputs
            assert held_result.raw_outputs["delta"]["value"] == 1, held_result.raw_outputs

            # 2) 释放执行权后，负载下降恢复：前 5 次真实业务调用读取的调用前累计次数严格为 1, 2, 3, 4, 5（证明被拒的 12 次 0 幽灵执行）
            observed_counts: list[int] = []
            for _ in range(5):
                r = client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/invoke?response_mode=run",
                    json={},
                    headers=headers,
                )
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["state"] == "succeeded", body
                observed_counts.append(body["outputs"]["before_count"]["value"])
            assert observed_counts == [1, 2, 3, 4, 5], observed_counts

            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers
                ).status_code
                == 200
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
