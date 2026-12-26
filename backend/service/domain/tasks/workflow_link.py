"""工作流提交上下文。实际任务与可追溯的续接凭据在同一事务创建。"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256

from .task_records import TaskRecord

_current = ContextVar("workflow_task_origin", default=None)

FIRST_ATTEMPT = 1


def bind_attempt(state: str, current: int) -> int:
    """队列在领取时才递增尝试号，已运行或结束的同步任务可能始终为 0。"""
    return current + 1 if state == "queued" else current


def step_key(entry: str, task_id: str, attempt: int) -> str:
    """同一实例内只允许同一入口处理同一任务尝试一次。"""
    return sha256(f"{entry}\0{task_id}\0{attempt}".encode()).hexdigest()


@dataclass(frozen=True)
class TaskOrigin:
    """由正式执行器从固定图生成，不能从用户输入的 JSON 反序列化。"""

    runtime_id: str
    project_id: str
    version: str
    submission_id: str
    group: str
    routes: dict
    owner: str | None = None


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


def submission_step(task: TaskRecord) -> dict | None:
    """同一运行和来源节点重复创建根任务时由提交唯一键阻止第二次提交。"""
    context = _current.get()
    if not context or task.parent_task_id:
        return None
    origin, node_id = context
    if task.project_id != origin.project_id:
        raise ValueError("续接任务不能跨项目提交")
    entry = origin.routes[node_id]
    # 新提交只预约首次领取。已存在任务由查询节点按当时状态绑定。
    attempt = FIRST_ATTEMPT
    source = f"{origin.runtime_id}\0{origin.submission_id}\0{node_id}"
    return {
        "runtime_id": origin.runtime_id, "step_id": step_key(entry, task.task_id, attempt),
        "submission_key": sha256(source.encode()).hexdigest(), "state": "pending_submission",
        "payload": {"project_id": task.project_id, "version": origin.version, "entry_id": entry,
                    "submission_id": origin.submission_id, "task_id": task.task_id,
                    "group": origin.group, "attempt": attempt, "owner": origin.owner},
    }
