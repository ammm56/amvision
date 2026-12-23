"""工作流提交上下文。实际任务与可追溯的续接凭据在同一事务创建。"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256

from .task_records import TaskEvent, TaskRecord

_current = ContextVar("workflow_task_origin", default=None)


def prefix(runtime_id: str) -> str:
    """固定长度前缀可按运行实例检索，不把外部名称拼入条件。"""
    return "wf-link-" + sha256(runtime_id.encode()).hexdigest()[:32] + "-"


@dataclass(frozen=True)
class TaskOrigin:
    """由正式执行器从固定图生成，不能从用户输入的 JSON 反序列化。"""

    runtime_id: str
    project_id: str
    version: str
    submission_id: str
    group: str
    routes: dict


@contextmanager
def submitting(origin, node_id):
    """提交上下文只持续一次服务节点调用，不传递给后续流程。"""
    if not isinstance(origin, TaskOrigin) or node_id not in origin.routes:
        yield
        return
    token = _current.set((origin, node_id))
    try:
        yield
    finally:
        _current.reset(token)


def submission_event(task: TaskRecord) -> TaskEvent | None:
    """同一运行和来源节点重复创建根任务时由事件主键阻止第二次提交。"""
    context = _current.get()
    if not context or task.parent_task_id:
        return None
    origin, node_id = context
    if task.project_id != origin.project_id:
        raise ValueError("续接任务不能跨项目提交")
    entry = origin.routes[node_id]
    digest = sha256(f"{origin.submission_id}\0{node_id}".encode()).hexdigest()
    return TaskEvent(
        event_id=prefix(origin.runtime_id) + digest, task_id=task.task_id,
        created_at=task.created_at, message="工作流任务已关联完成入口",
        payload={"format": "amvar.workflow-task-link.v1", "runtime_id": origin.runtime_id,
                 "project_id": task.project_id, "version": origin.version, "entry_id": entry,
                 "submission_id": origin.submission_id, "source": node_id,
                 "group": origin.group, "attempt": max(task.current_attempt_no, 1)},
    )
