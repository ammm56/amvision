"""工作流状态刷新严格代次（==）、同源发布、异常隔离、有界回收与触发源索引查询计划专项测试。"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from backend.nodes.node_pack_loader import NodeCatalogSnapshot
from backend.service.application.errors import ResourceNotFoundError
from backend.service.application.service_status import ServiceStatusMonitor
from backend.service.application.service_status_collector import ServiceStatusCollector
from backend.service.application.workflows.readiness import (
    RuntimeScope,
    WorkflowReadiness,
)
from backend.service.domain.workflows.workflow_trigger_source_records import (
    WorkflowTriggerSource,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.api_test_support import build_test_headers, create_test_runtime
from tests.test_workflow_runtime_invoke_api import _create_runtime_api_client


def _routes(entry_id: str = "call") -> dict[str, dict[str, object]]:
    """构造最小有效入口路由契约。"""

    return {
        "invoke": {
            "entry_id": entry_id,
            "kind": "invoke",
            "group_id": "default",
            "allow_when_degraded": True,
            "required": True,
            "channels": (),
        }
    }


class _StubManager:
    """最小内存工作流管理器桩，用于严格控制代次与并发时序。"""

    def __init__(self, obs: dict[str, dict[str, object]]) -> None:
        self.obs = obs
        self.readiness = WorkflowReadiness(self)
        self.model_modes: dict[str, str] = {}
        self.listener_identity = None

    def observe_runtime(self, runtime_id: str) -> dict[str, object]:
        return dict(self.obs.get(runtime_id, {}))

    def service_status_snapshot(self) -> dict[str, dict[str, object]]:
        return {k: dict(v) for k, v in self.obs.items()}


def test_strict_epoch_prevents_local_reorder_delete_resurrection_and_stale_invalidation() -> None:
    """用线程屏障确定性验证：旧局部晚写丢弃、删除及 GC 后旧写不复活、旧异常不撤新就绪、新异常立撤旧就绪。"""

    mgr = _StubManager(
        {
            "rt-1": {
                "ready": True,
                "revision_id": "rev-1",
                "generation": 1,
                "fingerprint": "fp-1",
            }
        }
    )
    readiness = mgr.readiness
    s1 = RuntimeScope("project-1", "rt-1", "v1", "rev-1", 1, "fp-1", _routes())
    s2 = RuntimeScope("project-1", "rt-1", "v2", "rev-2", 2, "fp-2", _routes())
    readiness.publish(monotonic(), {"rt-1": s1}, {})

    # 1) 场景 1：局部刷新 A 早于 B 启动，B 先写入 v2（停止/切版），A 晚返回 v1 -> 严格 == 校验必须丢弃 A
    a_started = threading.Event()
    b_done = threading.Event()
    results: dict[str, bool] = {}

    def thread_a() -> None:
        seq_a = readiness.begin_runtime_refresh("rt-1")
        try:
            a_started.set()
            assert b_done.wait(timeout=5)
            results["a_upsert"] = readiness.upsert_runtime_scope(
                "rt-1", s1, mutation_seq=seq_a
            )
            # 场景 5：旧刷新 A 随后抛出异常试图失效，绝不能撤销 B 已发布的就绪状态！
            results["a_invalidate"] = readiness.invalidate_runtime_scope(
                "rt-1", "status_collection_failed", mutation_seq=seq_a
            )
        finally:
            readiness.end_runtime_refresh("rt-1")

    def thread_b() -> None:
        assert a_started.wait(timeout=5)
        seq_b = readiness.begin_runtime_refresh("rt-1")
        try:
            mgr.obs["rt-1"] = {
                "ready": True,
                "revision_id": "rev-2",
                "generation": 2,
                "fingerprint": "fp-2",
            }
            results["b_upsert"] = readiness.upsert_runtime_scope(
                "rt-1", s2, mutation_seq=seq_b
            )
        finally:
            readiness.end_runtime_refresh("rt-1")
            b_done.set()

    ta = threading.Thread(target=thread_a)
    tb = threading.Thread(target=thread_b)
    ta.start()
    tb.start()
    ta.join(timeout=5)
    tb.join(timeout=5)
    assert results == {"b_upsert": True, "a_upsert": False, "a_invalidate": False}
    q = readiness.query("project-1", "rt-1")
    assert q["ready"] is True and q["workflow_app_version_id"] == "v2", q

    # 2) 场景 6：最新刷新 C 发生异常 -> 立即撤销已发布的 v2 就绪态为 status_collection_failed
    seq_c = readiness.begin_runtime_refresh("rt-1")
    try:
        assert (
            readiness.invalidate_runtime_scope(
                "rt-1", "status_collection_failed", mutation_seq=seq_c
            )
            is True
        )
    finally:
        readiness.end_runtime_refresh("rt-1")
    q_err = readiness.query("project-1", "rt-1")
    assert q_err["ready"] is False and q_err["reason"] == "status_collection_failed"

    # 3) 场景 3 & 4：线程 D 持有旧 seq，线程 E 删除 rt-1；即使全量采集随后完成并回收墓碑与 _runtime_seq，D 晚到仍不得复活！
    seq_d = readiness.begin_runtime_refresh("rt-1")
    seq_e = readiness.begin_runtime_refresh("rt-1")
    try:
        assert readiness.remove_runtime_scope("rt-1", mutation_seq=seq_e) is True
    finally:
        readiness.end_runtime_refresh("rt-1")

    # D 仍在途时全量采集不应提前删掉 _runtime_seq，D 结束前写回被拒
    readiness.publish(monotonic(), {}, {}, collected_at_seq=seq_e)
    assert readiness.upsert_runtime_scope("rt-1", s1, mutation_seq=seq_d) is False
    readiness.end_runtime_refresh("rt-1")

    # D 退出后再跑一次全量采集，墓碑与 _runtime_seq 彻底回收；即便残留极晚的旧 seq_d 再次调用，None != seq_d 依然拒绝复活！
    readiness.publish(monotonic(), {}, {}, collected_at_seq=readiness.current_mutation_seq())
    assert "rt-1" not in readiness._runtime_seq
    assert "rt-1" not in readiness._deleted_seqs
    assert readiness.upsert_runtime_scope("rt-1", s1, mutation_seq=seq_d) is False
    with pytest.raises(ResourceNotFoundError):
        readiness.query("project-1", "rt-1")


def test_unified_system_and_workflow_status_preserve_unbound_triggers_and_isolate_rest_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 /system/status 与 /app-runtimes/{id}/status 同源一致、保留未绑定/坏触发清单、且局部刷新抛错不破坏 REST 成功响应。"""

    # 1) 验证全量采集在合并局部变更后派生系统摘要，同时完整保留未绑定/指向不存在实例的触发器
    mgr = _StubManager(
        {
            "rt-live": {
                "ready": True,
                "revision_id": "rev-2",
                "generation": 2,
                "fingerprint": "fp-2",
            }
        }
    )
    stale_scope = RuntimeScope(
        "project-1", "rt-live", "v1", "rev-1", 1, "fp-1", _routes()
    )
    fresh_scope = RuntimeScope(
        "project-1", "rt-live", "v2", "rev-2", 2, "fp-2", _routes()
    )
    bound_trigger = SimpleNamespace(
        trigger_source_id="trig-bound", workflow_runtime_id="rt-live",
        entry_id="signal", trigger_kind="http",
    )
    fresh_scope.routes["trigger:signal"] = dict(_routes("signal")["invoke"], kind="trigger")
    fresh_scope.bindings["signal"] = [("trig-bound", "http", None, True)]
    mgr.readiness.publish(monotonic(), {"rt-live": stale_scope}, {})

    # 模拟并发：全量采集在 seq=0 开始查库，随后局部刷新把 rt-live 推进到 v2，再由全量采集合入发布
    orphan_trigger = SimpleNamespace(
        trigger_source_id="trig-orphan",
        workflow_runtime_id="rt-missing",
        entry_id="missing_entry",
        trigger_kind="http",
    )
    unbound_trigger = SimpleNamespace(
        trigger_source_id="trig-unbound",
        workflow_runtime_id="rt-live",
        entry_id="nonexistent_entry",
        trigger_kind="http",
    )
    fake_wf = SimpleNamespace(
        project_id="project-1",
        workflow_runtime_id="rt-live",
        desired_state="running",
        active_revision_id="rev-1",
        desired_revision_id="rev-1",
        revision_generation=1,
        template_snapshot_object_key="tpl-key",
    )
    fake_rev = SimpleNamespace(
        state="active",
        generation=1,
        workflow_app_version_id="v1",
        expected_snapshot_fingerprint="fp-1",
    )

    class _FakeCatalog:
        def __init__(self) -> None:
            self.rev = "cat-rev-1"
            self.calls = 0

        def get_versioned_catalog_snapshot(self):
            self.calls += 1
            return self.rev, NodeCatalogSnapshot()

    fake_catalog = _FakeCatalog()
    fake_runtime = SimpleNamespace(
        workflow_runtime_worker_manager=mgr,
        node_catalog_registry=fake_catalog,
        session_factory=SimpleNamespace(create_session=lambda: None),
        dataset_storage=SimpleNamespace(read_json=lambda _: {}),
        local_buffer_broker_supervisor=SimpleNamespace(
            get_health_summary=lambda: {"enabled": False}
        ),
        settings=SimpleNamespace(
            inference_daemon=SimpleNamespace(runtime_owner="embedded")
        ),
        deployment_runtime_reconciler=SimpleNamespace(bindings_by_task_type={}),
        trigger_source_supervisor=SimpleNamespace(
            get_health=lambda tid: {"adapter_health": {"running": tid != "trig-bound", "stopping": False}}
        ),
    )

    collector = ServiceStatusCollector(fake_runtime)
    collector._model_dependencies = lambda wf: _routes()

    def fake_uow(_session):
        # 在全量采集查库期间注入一次并发局部更新（rt-live -> v2），模拟真实竞态
        seq = mgr.readiness.begin_runtime_refresh("rt-live")
        try:
            mgr.readiness.upsert_runtime_scope(
                "rt-live",
                fresh_scope,
                mutation_seq=seq,
                runtime_triggers=(unbound_trigger, bound_trigger),
            )
        finally:
            mgr.readiness.end_runtime_refresh("rt-live")
        return SimpleNamespace(
            deployment_runtime_states=SimpleNamespace(
                list_deployment_runtime_states=lambda **_: []
            ),
            workflow_runtime=SimpleNamespace(
                list_workflow_app_runtimes_by_desired_state=lambda _: [fake_wf],
                get_workflow_runtime_revisions=lambda ids: {"rev-1": fake_rev},
            ),
            workflow_trigger_sources=SimpleNamespace(
                list_enabled_trigger_sources=lambda: (orphan_trigger, unbound_trigger, bound_trigger)
            ),
            deployments=SimpleNamespace(get_deployment_instance_counts=lambda _: {}),
            close=lambda: None,
        )

    with monkeypatch.context() as mp:
        mp.setattr(
            "backend.service.application.service_status_collector.SqlAlchemyUnitOfWork",
            fake_uow,
        )
        monitor = ServiceStatusMonitor(collector, "inst-unified", interval=60.0)
        monitor.refresh()

    # 两类接口均已同步看到 rt-live=v2 (ready=True)，且未绑定触发器 trig-unbound 与孤立触发器 trig-orphan 均保留在系统资源清单中报不可用
    wf_status = mgr.readiness.query("project-1", "rt-live")
    assert wf_status["ready"] is True and wf_status["workflow_app_version_id"] == "v2"
    code, body_bytes = monitor.response(details=True)
    assert code == 503  # 存在两个未绑定/孤立触发器
    body = json.loads(body_bytes.decode("utf-8"))
    by_kind_id = {(r["kind"], r["id"]): r for r in body["resources"]}
    assert by_kind_id[("runtimes", "rt-live")]["ready"] is True
    assert by_kind_id[("triggers", "trig-bound")]["ready"] is True
    assert by_kind_id[("triggers", "trig-orphan")]["ready"] is False
    assert by_kind_id[("triggers", "trig-unbound")]["ready"] is False

    # 2) 验证目录版本不变时复用缓存，节点包目录切换后通过 get_versioned_catalog_snapshot() 立即刷新
    fake_catalog.rev = "cat-rev-1"
    collector._refresh_model_modes()
    prev_modes = collector._model_modes
    fake_catalog.rev = "cat-rev-2"
    collector._refresh_model_modes()
    assert collector._model_modes_revision == "cat-rev-2"
    assert prev_modes is not None

    # 3) 验证真实 REST 路由在局部状态刷新抛出异常时：已提交 REST 操作仍返回 200，同时旧就绪状态被立即撤销
    client, factory, storage = _create_runtime_api_client(
        tmp_path, database_name="rest-error-isolation.db", enable_local_buffer_broker=False
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with client:
            from backend.service.application.workflows.workflow_service import (
                LocalWorkflowJsonService,
            )
            from tests.test_workflow_startup_baseline_and_cropping import (
                _build_multi_group_app,
                _publish_and_create_runtime,
            )

            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl, app_doc = _build_multi_group_app(group_count=1)
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=app_doc)
            _, rid = _publish_and_create_runtime(
                client, headers, app_doc.application_id, "异常隔离测试"
            )
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers
                ).status_code
                == 200
            )
            assert (
                client.get(
                    f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                    headers=headers,
                ).status_code
                == 200
            )

            # 注入局部刷新查库故障，再发起 stop：REST 必须正常返回 200，且 /status 旧就绪态被撤销（不再返回 200）
            real_collector = client.app.state.service_status_monitor.collector
            orig_refresh_modes = real_collector._refresh_model_modes

            def boom() -> None:
                raise RuntimeError("simulated status db hiccup")

            monkeypatch.setattr(real_collector, "_refresh_model_modes", boom)
            stop_resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers
            )
            assert stop_resp.status_code == 200, stop_resp.text
            st_after = client.get(
                f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                headers=headers,
            )
            assert st_after.status_code == 503, st_after.text
            assert st_after.json()["ready"] is False
            monkeypatch.setattr(real_collector, "_refresh_model_modes", orig_refresh_modes)
    finally:
        factory.engine.dispose()


def test_scoped_trigger_query_uses_sqlite_index_and_bounded_cache_gc(
    tmp_path: Path,
) -> None:
    """验证 500 条无关启用触发器下局部刷新走 workflow_runtime_id 索引（零全表扫），以及 1000 轮创建删除缓存零泄漏。"""

    factory, storage, _ = create_test_runtime(
        tmp_path, database_name="trigger-index-plan.db"
    )
    try:
        # 1) 写入 100 个无关运行实例共 500 条启用触发器 + 目标实例 2 条启用触发器 + 1 条禁用触发器
        uow = SqlAlchemyUnitOfWork(factory.create_session())
        try:
            for r_idx in range(100):
                for t_idx in range(5):
                    uow.workflow_trigger_sources.save_trigger_source(
                        WorkflowTriggerSource(
                            trigger_source_id=f"other-trig-{r_idx}-{t_idx}",
                            project_id="project-1",
                            display_name="other",
                            trigger_kind="http",
                            workflow_runtime_id=f"other-rt-{r_idx}",
                            submit_mode="sync",
                            enabled=True,
                        )
                    )
            for t_idx in range(2):
                uow.workflow_trigger_sources.save_trigger_source(
                    WorkflowTriggerSource(
                        trigger_source_id=f"target-trig-en-{t_idx}",
                        project_id="project-1",
                        display_name="target-en",
                        trigger_kind="http",
                        workflow_runtime_id="target-rt",
                        submit_mode="sync",
                        enabled=True,
                    )
                )
            uow.workflow_trigger_sources.save_trigger_source(
                WorkflowTriggerSource(
                    trigger_source_id="target-trig-dis",
                    project_id="project-1",
                    display_name="target-dis",
                    trigger_kind="http",
                    workflow_runtime_id="target-rt",
                    submit_mode="sync",
                    enabled=False,
                )
            )
            uow.commit()
        finally:
            uow.close()

        # 2) 验证新建 SQLite 库的 EXPLAIN QUERY PLAN 强制走 ix_workflow_trigger_sources_workflow_runtime_id（绝不误选 enabled 索引）
        with factory.engine.connect() as conn:
            plan_rows = conn.execute(
                text(
                    "EXPLAIN QUERY PLAN "
                    "SELECT trigger_source_id FROM workflow_trigger_sources "
                    "WHERE workflow_runtime_id = :rid "
                    "ORDER BY trigger_source_id ASC"
                ),
                {"rid": "target-rt"},
            ).fetchall()
        plan_text = " | ".join(str(r) for r in plan_rows)
        assert "ix_workflow_trigger_sources_workflow_runtime_id" in plan_text, plan_text

        # 3) 验证查询仅返回目标实例的 2 条启用触发器，不扫描/返回 500 条无关触发器
        executed_sql: list[str] = []

        def on_exec(conn, cursor, statement, parameters, context, executemany):
            if "workflow_trigger_sources" in statement:
                executed_sql.append(statement)

        event.listen(factory.engine, "before_cursor_execute", on_exec)
        try:
            uow2 = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                rows = uow2.workflow_trigger_sources.list_trigger_sources_by_runtime(
                    "target-rt", enabled_only=True
                )
            finally:
                uow2.close()
        finally:
            event.remove(factory.engine, "before_cursor_execute", on_exec)

        assert [r.trigger_source_id for r in rows] == [
            "target-trig-en-0",
            "target-trig-en-1",
        ]
        assert executed_sql and "workflow_runtime_id" in executed_sql[0]

        # 4) 验证经过 Alembic 迁移历史链的 SQLite 库同样具备该索引
        migrated_db = tmp_path / "alembic-migrated.db"
        from backend.maintenance.database_migrations import migrate_database
        from backend.service.settings import (
            BackendServiceDatabaseConfig,
            BackendServiceSettings,
        )

        migrate_database(
            backend_service_settings=BackendServiceSettings(
                database=BackendServiceDatabaseConfig(
                    url=f"sqlite:///{migrated_db.as_posix()}"
                )
            )
        )
        with sqlite3.connect(migrated_db) as raw_conn:
            mig_plan = raw_conn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT trigger_source_id FROM workflow_trigger_sources "
                "WHERE workflow_runtime_id = 'target-rt' "
                "ORDER BY trigger_source_id ASC"
            ).fetchall()
        mig_plan_text = " | ".join(str(r) for r in mig_plan)
        assert (
            "ix_workflow_trigger_sources_workflow_runtime_id" in mig_plan_text
        ), mig_plan_text

        # 5) 1,000 轮创建/切版/删除后，_runtime_seq、_deleted_seqs 与 _dependencies 必须完全回收归零
        mgr = _StubManager({})
        readiness = mgr.readiness
        for i in range(1000):
            rid = f"ephemeral-rt-{i}"
            seq1 = readiness.begin_runtime_refresh(rid)
            readiness.upsert_runtime_scope(
                rid,
                RuntimeScope("project-1", rid, "v1", f"rev-{i}", 1, "fp", _routes()),
                mutation_seq=seq1,
            )
            readiness.end_runtime_refresh(rid)
            seq2 = readiness.begin_runtime_refresh(rid)
            readiness.remove_runtime_scope(rid, mutation_seq=seq2)
            readiness.end_runtime_refresh(rid)
        readiness.publish(
            monotonic(), {}, {}, collected_at_seq=readiness.current_mutation_seq()
        )
        assert len(readiness._runtime_seq) == 0
        assert len(readiness._deleted_seqs) == 0
        assert len(readiness._runtime_triggers) == 0
        assert not readiness._committed_seq
    finally:
        factory.engine.dispose()


def test_late_summary_after_full_collection_and_pending_read():
    """旧补丁晚于全量发布时丢弃，已开始但尚未提交的刷新仍能发布。"""
    index = _StubManager({}).readiness
    request = index.begin_runtime_refresh("rt")
    watermark = index.current_mutation_seq()
    full_seq, *_ = index.publish(monotonic(), {}, {}, collected_at_seq=watermark)
    assert index.upsert_runtime_scope(
        "rt", RuntimeScope("p", "rt", "v", "r", 1, "fp", _routes()), mutation_seq=request
    )
    index.end_runtime_refresh("rt")
    committed = index.committed_sequence("rt", request)
    assert committed > full_seq

    class Collector:
        """模拟全量结果已包含较新状态，过期的补丁才交给监控器。"""
        last_collection_meta = {"publish_seq": full_seq}

        def __call__(self):
            return []

        def refresh_runtime(self, rid):
            return {"seq": committed, "runtime_id": rid, "trigger_items": (),
                    "runtime_item": {"kind": "runtimes", "id": rid, "ready": False, "code": "old"}}

    collector = Collector()
    monitor = ServiceStatusMonitor(collector, "test")
    monitor.refresh()
    monitor.notify_runtime_changed("rt")
    assert monitor._cached_resources[0]["code"] == "old"
    # 用屏障控制补丁已计算完成、摘要尚未发布的窗口。
    pending = threading.Event()
    resume = threading.Event()
    build = collector.refresh_runtime

    def delayed(rid):
        result = build(rid)
        pending.set()
        assert resume.wait(5)
        return result

    collector.refresh_runtime = delayed
    thread = threading.Thread(target=monitor.notify_runtime_changed, args=("rt",))
    thread.start()
    try:
        assert pending.wait(5)
        collector.last_collection_meta = {"publish_seq": committed + 1}
        monitor.refresh()
    finally:
        resume.set()
        thread.join(5)
    assert not thread.is_alive()
    assert monitor._cached_resources == []
    assert not monitor._pending_runtime_patches


def test_catalog_change_during_dependency_read_and_revision_gc(monkeypatch):
    """切换目录后重新计算正在读盘的旧依赖，并验证真实依赖缓存回收。"""
    from backend.service.application import service_status_collector as module

    registry = SimpleNamespace(rev="old")
    registry.get_versioned_catalog_snapshot = lambda: (
        registry.rev, SimpleNamespace(node_definitions={"node": registry.rev})
    )
    monkeypatch.setattr(module, "model_modes", dict)
    monkeypatch.setattr(module, "entry_dependencies", lambda template, modes: dict(modes))
    runtime = SimpleNamespace(node_catalog_registry=registry,
                              workflow_runtime_worker_manager=_StubManager({}))
    collector = ServiceStatusCollector(runtime)
    collector._refresh_model_modes()

    def read_template(key):
        if registry.rev == "old":
            registry.rev = "new"
            collector._refresh_model_modes()
        return {}

    runtime.dataset_storage = SimpleNamespace(read_json=read_template)
    workflow = SimpleNamespace(workflow_runtime_id="r", active_revision_id="a",
                               template_snapshot_object_key="template")
    assert collector._model_dependencies(workflow) == {"node": "new"}
    for i in range(1000):
        workflow.active_revision_id = str(i)
        collector._prune_runtime_dependencies("r", str(i))
        assert collector._model_dependencies(workflow) == {"node": "new"}
        assert len(collector._dependencies) == 1
    collector._prune_runtime_dependencies("r", None)
    assert not collector._dependencies

    def delete_during_read(key):
        collector._prune_runtime_dependencies("r", None)
        return {}

    runtime.dataset_storage.read_json = delete_during_read
    collector._model_dependencies(workflow)
    assert not collector._dependencies


def test_initial_refresh_failure_prevents_stale_ready_until_new_collection():
    """首次局部刷新失败时，已开始的全量查询不能误报成功。"""
    index = _StubManager({}).readiness
    request = index.begin_runtime_refresh("rt")
    watermark = index.current_mutation_seq()
    scope = RuntimeScope("p", "rt", "v", "r", 1, "fp", _routes())
    assert index.invalidate_runtime_scope("rt", "status_collection_failed", mutation_seq=request)
    index.end_runtime_refresh("rt")
    seq, merged, *_ = index.publish(monotonic(), {"rt": scope}, {}, collected_at_seq=watermark)
    assert merged["rt"].problem == "status_collection_failed"
    _, restored, *_ = index.publish(monotonic(), {"rt": scope}, {}, collected_at_seq=seq)
    assert restored["rt"].problem is None
