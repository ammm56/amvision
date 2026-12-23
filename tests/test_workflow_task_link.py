"""同事务提交与中断后补登记。使用实际任务仓储验证唯一约束、回滚和恢复。"""

from types import SimpleNamespace as Row

import pytest

from backend.service.application.errors import PersistenceOperationError
from backend.service.application.workflows.continuations import Continuations
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.domain.tasks.workflow_link import TaskOrigin, submitting
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from tests.api_test_support import create_test_runtime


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
        assert not c.list_steps("runtime")
        c.recover(runtime, group="group")
        step, = c.list_steps("runtime")
        assert step["submission_id"] == "run" and step["task_id"] == "done"
        assert step["version"] == "v1" and step["entry_id"] == "finish"
        c.register(runtime, "run", "finish", "done", submitted=True)
        assert c.list_steps("runtime") == [step]
        c._change("runtime", step["id"], "waiting", "dispatching")
        again = Continuations(manager)
        again.recover(runtime)
        assert again.list_steps("runtime")[0]["state"] == "dispatching"
        again._change("runtime", step["id"], "dispatching", "completed")
        again.recover(runtime)
        assert not again.list_steps("runtime")
    finally:
        factory.engine.dispose()
