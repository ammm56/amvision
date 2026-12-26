"""使用实际任务仓储验证续接的同事务提交、唯一约束、回滚和恢复。"""

from dataclasses import replace
from types import SimpleNamespace as Row

import pytest

from backend.service.application.errors import PersistenceOperationError
from backend.service.application.workflows.continuations import Continuations
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.domain.tasks.workflow_link import TaskOrigin, submitting
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.api_test_support import create_test_runtime


def _exit_at_commit(url, commit):
    """在测试库刷入两条记录，按指定边界退出，不运行 Python 清理代码。"""
    import os

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    unit = SqlAlchemyUnitOfWork(Session(create_engine(url)))
    origin = TaskOrigin("runtime", "project-1", "v1", "run", "group", {"save": "finish"})
    with submitting(origin, "save"):
        unit.tasks.save_task(TaskRecord("task", "export", "project-1", state="succeeded", current_attempt_no=1))
        unit.session.flush()
        if commit:
            unit.commit()
        os._exit(73)


def test_process_exit_at_commit(tmp_path):
    """提交前崩溃不留孤立记录，提交后崩溃只留下待核对步骤，不自动续接。"""
    from multiprocessing import get_context

    factory, _, _ = create_test_runtime(tmp_path, database_name="crash.db")
    try:
        for commit in (False, True):
            child = get_context("spawn").Process(target=_exit_at_commit, args=(factory.engine.url, commit))
            child.start()
            child.join(60)
            if child.is_alive():
                child.kill()
                child.join()
            assert child.exitcode == 73
            steps = Continuations(Row(session_factory=factory))
            steps.attach("runtime")
            assert not steps._watching
            assert bool(steps._task("task")) == commit
            states = [row["state"] for row in steps.list_steps("runtime")]
            assert states == (["pending_submission"] if commit else [])
    finally:
        factory.engine.dispose()


@pytest.fixture
def interrupted_submission(tmp_path):
    """真实提交任务及其关联事件，保留原分支没有回执的窗口。"""
    factory, storage, _ = create_test_runtime(tmp_path, database_name="interrupted.db")
    manager = Row(session_factory=factory, dataset_storage=storage)
    runtime = Row(workflow_runtime_id="runtime", project_id="project-1", created_by="owner",
                  metadata={"workflow_app_version_id": "v1"})
    origin = TaskOrigin("runtime", "project-1", "v1", "run", "group", {"save": "finish"})
    try:
        unit = SqlAlchemyUnitOfWork(factory.create_session())
        try:
            with submitting(origin, "save"):
                unit.tasks.save_task(TaskRecord("task", "export", "project-1",
                                                state="succeeded", current_attempt_no=1))
                unit.commit()
        finally:
            unit.close()
        yield Continuations(manager), runtime
    finally:
        factory.engine.dispose()


def test_missing_submission_receipt_cannot_schedule(interrupted_submission):
    """任务成功不能证明提交该任务的分支已成功。"""
    steps, runtime = interrupted_submission
    steps.recover(runtime, group="group")
    step, = steps.list_steps("runtime")
    assert step["state"] in {"pending_submission", "submission_review"}
    assert "runtime" not in steps._watching


@pytest.mark.parametrize("recover_first", [False, True])
def test_failed_submission_requires_original_receipt_review(interrupted_submission, recover_first):
    """先恢复再收到失败和先收到失败都只能核对原提交，不能核对不存在的执行。"""
    steps, runtime = interrupted_submission
    if recover_first:
        steps.recover(runtime, group="group")
    steps.recover(runtime, submission="run", review=True)
    steps.recover(runtime, group="group")
    step, = steps.list_steps("runtime")
    assert step["submission_id"] == "run" and not step.get("run_id")
    assert step["state"] == "submission_review"


def test_late_registration_after_operator_stop_requires_confirmation(interrupted_submission):
    """停机发生在登记之前，迟到的成功回执仍需确认。"""
    steps, runtime = interrupted_submission
    steps.pause("runtime")
    steps.register(runtime, "run", "finish", "task", submitted=True)
    step, = steps.list_steps("runtime")
    assert step["state"] == "confirm"
    assert "runtime" not in steps._watching


def test_observed_attempt_must_not_follow_retry(interrupted_submission):
    """查询节点观察到的任务在提交回执到达前已重试。"""
    steps, runtime = interrupted_submission
    observed = steps._task("task")
    unit = SqlAlchemyUnitOfWork(steps.manager.session_factory.create_session())
    try:
        task = unit.tasks.get_task("task")
        unit.tasks.save_task(replace(task, current_attempt_no=2))
        unit.commit()
    finally:
        unit.close()
    assert observed.current_attempt_no == 1 and steps._task("task").current_attempt_no == 2
    steps.register(runtime, "query", "query-finish", observed.task_id, observed_attempt=observed.current_attempt_no)
    step, = [s for s in steps.list_steps("runtime") if s["entry_id"] == "query-finish"]
    assert step["attempt"] == observed.current_attempt_no


def test_atomic_link_and_recovery(tmp_path):
    """提交后直接丢弃调用上下文，模拟未收到回执。"""
    factory, storage, _ = create_test_runtime(tmp_path, database_name="link.db")
    manager = Row(session_factory=factory, dataset_storage=storage)
    origin = TaskOrigin("runtime", "project-1", "v1", "run", "group", {"save": "finish"})
    runtime = Row(workflow_runtime_id="runtime", project_id="project-1", created_by="owner",
                  metadata={"workflow_app_version_id": "v1"})

    def submit(task_id, *, commit=True, node="save"):
        unit = SqlAlchemyUnitOfWork(factory.create_session())
        try:
            with submitting(origin, node):
                unit.tasks.save_task(TaskRecord(task_id, "export", "project-1", state="succeeded",
                                                current_attempt_no=1))
                if commit:
                    unit.commit()
                else:
                    unit.rollback()
        finally:
            unit.close()

    try:
        submit("unwatched", node="other")
        submit("abort", commit=False)
        c = Continuations(manager)
        c.recover(runtime)
        assert not c.list_steps("runtime")
        submit("done")
        with pytest.raises(PersistenceOperationError):
            submit("duplicate")
        assert not c._task("abort") and not c._task("duplicate")
        c.recover(runtime, group="other")
        assert not c._watching
        c.recover(runtime, group="group")
        step, = c.list_steps("runtime")
        assert step["submission_id"] == "run" and step["task_id"] == "done"
        assert step["version"] == "v1" and step["entry_id"] == "finish"
        c.register(runtime, "run", "finish", "done", submitted=True)
        assert c.list_steps("runtime") == [dict(step, state="waiting", owner="owner")]
        c._change("runtime", step["id"], "waiting", "dispatching")
        again = Continuations(manager)
        again.recover(runtime)
        assert again.list_steps("runtime")[0]["state"] == "dispatching"
        again._change("runtime", step["id"], "dispatching", "completed")
        again.recover(runtime)
        assert not again.list_steps("runtime")
    finally:
        factory.engine.dispose()


def test_reconcile_original_without_follow_up(interrupted_submission):
    """原提交失败可直接核对关闭，迟到成功回执不能重开。"""
    from backend.service.application.errors import ResourceConflictError

    steps, runtime = interrupted_submission
    steps.recover(runtime, submission="run", review=True)
    steps.register(runtime, "run", "finish", "task", submitted=True)
    step, = steps.list_steps("runtime")
    assert step["state"] == "submission_review" and not steps._watching
    run = Row(workflow_run_id="run", workflow_runtime_id="runtime", project_id="other",
              workflow_app_version_id="v1", state="failed")
    checked = []
    steps.service = Row(get_workflow_run=lambda _: run,
                        _append_workflow_run_event=lambda _, **kw: checked.append(kw))
    with pytest.raises(ResourceConflictError):
        steps.reconcile("runtime", step["id"], actor="owner")
    run.project_id = "project-1"
    assert steps.reconcile("runtime", step["id"], actor="owner")["run_id"] == "run"
    steps.register(runtime, "run", "finish", "task", submitted=True)
    assert not steps.list_steps("runtime") and not steps._watching and len(checked) == 1


def test_stopped_before_receipt_survives_restart(interrupted_submission):
    """主动停机与迟到登记之间重启，不能丢失人工确认要求。"""
    steps, runtime = interrupted_submission
    steps.pause("runtime")
    again = Continuations(steps.manager)
    again.attach("runtime", group="group")
    again.register(runtime, "run", "finish", "task", submitted=True)
    assert again.list_steps("runtime")[0]["state"] == "confirm"
    assert not again._watching


def test_query_missing_attempt_is_rejected(interrupted_submission):
    """查询必须明确提供尝试号，不能凭登记时的最新值猜测。"""
    from backend.service.application.errors import ResourceConflictError

    steps, runtime = interrupted_submission
    with pytest.raises(ResourceConflictError):
        steps.register(runtime, "query", "another", "task")
    assert not steps._watching
