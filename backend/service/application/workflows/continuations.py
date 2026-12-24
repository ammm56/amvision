"""任务完成入口。跟踪原任务尝试，执行前落盘占用，丢失回执时绝不自动重放。"""

import logging
from collections import deque
from hashlib import sha256
from threading import Lock, Thread

from backend.contracts.workflows.resource_semantics import (
    build_workflow_app_runtime_snapshot_object_key,
)
from backend.service.application.errors import (
    ResourceConflictError,
    ResourceNotFoundError,
    WorkflowRuntimeBusyError,
)

from .runtime.invokes import WorkflowRuntimeInvokeRequest

LOG = logging.getLogger(__name__)


def task_routes(template):
    """从原始发布图固定任务来源与后续入口，不接受调用参数指定下一步。"""
    return {n["parameters"]["task_node_id"]: n["node_id"] for n in template.get("nodes", ())
            if n.get("enabled", True) and n["node_type_id"] == "core.event.task"}


def task_state(task, row):
    """刚入队的第零次对应首次尝试。重试、取消或删除不延续到另一批。"""
    if not task or task.project_id != row["project_id"]:
        return "missing"
    if task.current_attempt_no != row["attempt"] and not (
        task.current_attempt_no == 0 and row["attempt"] == 1 and task.state == "queued"
    ):
        return "attempt_changed"
    if task.state in {"failed", "cancelled", "timed_out", "succeeded"}:
        return task.state
    return "waiting"


def fair_steps(pending, resume, last):
    """优先轮到上次未拿到名额的实例，各实例内从上次已派发的下一步继续。"""
    ids = list(pending)
    if resume in ids:
        offset = ids.index(resume)
        ids = ids[offset:] + ids[:offset]
    queues = deque()
    for rid in ids:
        keys = pending[rid]
        previous = last.get(rid)
        if previous in keys:
            offset = keys.index(previous) + 1
            keys = keys[offset:] + keys[:offset]
        if keys:
            queues.append((rid, deque(keys)))
    while queues:
        rid, keys = queues.popleft()
        yield rid, keys.popleft()
        if keys:
            queues.append((rid, keys))


class Continuations:
    """只在存在待处理步骤时启动一个观察线程。按实例保存，独立于运行历史。"""

    def __init__(self, manager):
        self.manager = manager
        self.storage = manager.dataset_storage
        self.service = None
        self._lock = Lock()
        self._watching = set()
        self._thread = None

    @staticmethod
    def _path(rid):
        return build_workflow_app_runtime_snapshot_object_key(rid, "continuations-v1.json")

    def _load(self, rid):
        path = self._path(rid)
        if not self.storage.resolve(path).is_file():
            return {}
        doc = self.storage.read_json(path)
        if doc["runtime_id"] != rid or doc["format"] != "amvar.workflow-continuations.v1":
            raise ResourceConflictError("任务续接记录与实例不符")
        return doc["steps"]

    def _save(self, rid, rows):
        # 在同一次原子替换中保留防重键，不另设完成日志或清理线程。
        rows = {k: {"state": "completed"} if v["state"] == "completed" else v for k, v in rows.items()}
        self.storage.write_json(self._path(rid), {
            "format": "amvar.workflow-continuations.v1", "runtime_id": rid, "steps": rows,
        })

    def _watch(self, rid):
        self._watching.add(rid)
        if self.service and not self._thread:
            self._thread = Thread(target=self._loop, name="workflow-task-completion", daemon=True)
            self._thread.start()

    def attach(self, rid, *, group=None):
        """只恢复尚未派发的批次。进程中断前已派发的记录保留待核对。"""
        if group is not None:
            self._recover_runtime(rid, group=group)
        with self._lock:
            if any(r["state"] == "waiting" for r in self._load(rid).values()):
                self._watch(rid)

    def pause(self, rid):
        """操作员停机后，待处理的步骤必须逐条确认。"""
        if getattr(self.manager, "session_factory", None):
            self._recover_runtime(rid)
        with self._lock:
            self._watching.discard(rid)
            rows = self._load(rid)
            pending = [r for r in rows.values() if r["state"] == "waiting"]
            for row in pending:
                row.update(state="confirm")
            if pending:
                self._save(rid, rows)

    def list_steps(self, rid):
        with self._lock:
            return [row for row in self._load(rid).values() if row["state"] != "completed"]

    def _task(self, task_id):
        from backend.service.application.tasks.task_service import SqlAlchemyTaskService

        try:
            return SqlAlchemyTaskService(self.manager.session_factory).get_task(task_id, include_events=False).task
        except ResourceNotFoundError:
            return None

    @staticmethod
    def _add(rows, runtime, submission, entry, task_id, attempt, version, state="waiting"):
        """正常回执与恢复共用同一个步骤键。已有步骤包括终态均不覆盖。"""
        key = sha256(f"{entry}\0{task_id}\0{attempt}".encode()).hexdigest()
        if key in rows:
            return False
        rows[key] = {
            "id": key, "task_id": task_id, "attempt": attempt, "entry_id": entry,
            "submission_id": submission, "project_id": runtime.project_id,
            "version": version, "state": state, "owner": runtime.created_by,
        }
        return True

    def _recover_runtime(self, rid, *, group=None):
        """仅核对本次恢复的提交组，避免提前处理其他组仍在执行的提交。"""
        from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

        unit = SqlAlchemyUnitOfWork(self.manager.session_factory.create_session())
        try:
            runtime = unit.workflow_runtime.get_workflow_app_runtime(rid)
        finally:
            unit.close()
        if runtime:
            self.recover(runtime, group=group)

    def recover(self, runtime, *, group=None, submission=None, review=False):
        """从任务事务补齐缺失的回执。仅补登记，绝不重新入队。"""
        from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

        rid = runtime.workflow_runtime_id
        unit = SqlAlchemyUnitOfWork(self.manager.session_factory.create_session())
        try:
            events = unit.tasks.workflow_links(rid, runtime.project_id)
        finally:
            unit.close()
        if not events:
            return
        with self._lock:
            rows = self._load(rid)
            before = len(rows)
            for event in events:
                d = event.payload
                if (d.get("format") != "amvar.workflow-task-link.v1" or d.get("runtime_id") != rid
                        or d.get("project_id") != runtime.project_id
                        or group is not None and d.get("group") != group
                        or submission is not None and d.get("submission_id") != submission):
                    continue
                self._add(rows, runtime, d["submission_id"], d["entry_id"], event.task_id,
                          d["attempt"], d["version"], "check_result" if review else "waiting")
            if len(rows) != before:
                self._save(rid, rows)
                if not review:
                    self._watch(rid)

    def register(self, runtime, submission_id, entry, task_id, *, submitted=False):
        """同一任务查询可能重复到达，提交节点固定跟踪入队时的首次尝试。"""
        task = self._task(task_id)
        if not task or task.project_id != runtime.project_id:
            raise ResourceConflictError("续接任务不属于当前项目")
        rid = runtime.workflow_runtime_id
        attempt = 1 if submitted else max(1, task.current_attempt_no)
        with self._lock:
            rows = self._load(rid)
            if self._add(rows, runtime, submission_id, entry, task_id, attempt,
                         runtime.metadata["workflow_app_version_id"]):
                self._save(rid, rows)
                self._watch(rid)

    def _loop(self):
        """每个步骤仅允许一个在途检查。饱和时下轮从未提交的位置继续。"""
        from functools import partial

        from backend.service.application.errors import WorkflowTriggerExecutorBusyError

        from .trigger_sources.local_shared_runtime import BoundedWorkflowTriggerExecutor

        pool = BoundedWorkflowTriggerExecutor(max_workers=4)
        active = {}
        resume = None
        last = {}
        try:
            while not self.manager._stopping.wait(1):
                active = {k: f for k, f in active.items() if not f.done()}
                with self._lock:
                    if not self._watching and not active:
                        self._thread = None
                        return
                    busy = {rid for rid, _ in active}
                    ids = sorted(self._watching, key=lambda rid: (rid in busy, rid))
                pending = {}
                last = {rid: key for rid, key in last.items() if rid in ids}
                for rid in ids:
                    try:
                        with self._lock:
                            keys = [k for k, row in self._load(rid).items() if row["state"] == "waiting"]
                            if not keys:
                                self._watching.discard(rid)
                        pending[rid] = [k for k in keys if (rid, k) not in active]
                    except Exception:
                        LOG.exception("未能读取运行实例 %s 的续接记录", rid)
                ordered = fair_steps(pending, resume, last)
                resume = None
                for pair in ordered:
                    if self.manager._stopping.is_set():
                        break
                    try:
                        active[pair] = pool.submit(partial(self._advance_pending, *pair))
                        last[pair[0]] = pair[1]
                    except WorkflowTriggerExecutorBusyError:
                        resume = pair[0]
                        break
        finally:
            pool.shutdown()

    def _advance_pending(self, rid, key):
        """沿用实例原有准入和执行组互斥，不在观察线程等待业务回调。"""
        try:
            self.advance(rid, key)
        except (ResourceConflictError, WorkflowRuntimeBusyError):
            return
        except Exception:
            LOG.exception("未能续接运行实例 %s 的任务 %s", rid, key)

    def _authorized(self, row):
        """自动续接按实例创建者当前项目权限复核，无法核验时禁止自动执行。"""
        from backend.service.application.auth.local_auth_service import LocalAuthService
        from backend.service.application.auth.permissions import scope_granted

        if not row.get("owner"):
            return False
        try:
            user = LocalAuthService(settings=self.manager.settings,
                                    session_factory=self.manager.session_factory).get_user(row["owner"])
        except ResourceNotFoundError:
            return False
        return (user.is_active and (not user.project_ids or row["project_id"] in user.project_ids)
                and all(scope_granted(user.scopes, scope) for scope in ("tasks:read", "workflows:write")))

    def _change(self, rid, key, expected, state, **extra):
        """只有当前步骤仍匹配才能改变状态，防止手动确认与自动恢复同时派发。"""
        with self._lock:
            rows = self._load(rid)
            if key not in rows or rows[key]["state"] != expected:
                raise ResourceConflictError("续接状态已经变化")
            rows[key].update(state=state, **extra)
            self._save(rid, rows)

    def reconcile(self, rid, key, *, actor):
        """核对已派发步骤的原始执行证据。无记录或结果未知时不关闭、不重发。"""
        from backend.contracts.workflows.entries import ROUTE_KEY

        with self._lock:
            row = self._load(rid).get(key)
        if not row or row["state"] not in ("dispatching", "check_result") or not row.get("run_id"):
            raise ResourceConflictError("没有可核对的续接执行记录")
        run = self.service.get_workflow_run(row["run_id"])
        event = {k: row[k] for k in ("task_id", "attempt", "submission_id")}
        if (run.workflow_run_id != row["run_id"] or run.workflow_runtime_id != rid
                or run.project_id != row["project_id"] or run.workflow_app_version_id != row["version"]
                or run.metadata.get(ROUTE_KEY) != "task:" + row["entry_id"]
                or run.metadata.get("task_completion") != event
                or run.state not in ("succeeded", "failed", "cancelled", "timed_out")
                or task_state(self._task(row["task_id"]), row) != "succeeded"):
            raise ResourceConflictError("原任务或执行结果无法确认，保留待核对状态")
        with self._lock:
            rows = self._load(rid)
            if rows.get(key) != row:
                raise ResourceConflictError("续接状态已经变化")
            self.service._append_workflow_run_event(
                run, event_type="run.continuation_reconciled", message="已核对续接执行记录，未重新执行",
                payload={"actor": actor, "step_id": key, "result": run.state},
            )
            rows[key] = {"state": "completed"}
            self._save(rid, rows)
        return {"state": "completed", "run_id": run.workflow_run_id, "result": run.state}

    def advance(self, rid, key, *, actor=None):
        """仅任务成功才派发。提交与执行之间先持久化执行编号，异常后不重放。"""
        expected = "confirm" if actor else "waiting"
        with self._lock:
            row = self._load(rid).get(key)
        if not row or row["state"] != expected:
            raise ResourceConflictError("任务已处理或不处于可续接状态")
        state = task_state(self._task(row["task_id"]), row)
        if state != "succeeded":
            if state != "waiting":
                self._change(rid, key, expected, state)
            if actor:
                raise ResourceConflictError("原任务尚未成功或尝试次数已变化")
            return
        runtime = self.service.get_workflow_app_runtime(rid)
        if runtime.metadata.get("workflow_app_version_id") != row["version"] or runtime.project_id != row["project_id"]:
            self._change(rid, key, expected, "version_changed")
            raise ResourceConflictError("运行版本与登记任务时不一致")
        if not actor and not self._authorized(row):
            self._change(rid, key, expected, "confirm")
            return
        if runtime.desired_state != "running" or runtime.observed_state != "running":
            if actor:
                raise ResourceConflictError("实例未就绪")
            return
        event = {k: row[k] for k in ("task_id", "attempt", "submission_id")}
        request = WorkflowRuntimeInvokeRequest(
            entry_key="task:" + row["entry_id"], expected_app_version_id=row["version"],
            execution_metadata={"task_completion": event}, public_response_only=True,
        )
        admission = self.service.admit_sync_workflow_run(rid, request, created_by=actor or row["owner"])
        try:
            if task_state(self._task(row["task_id"]), row) != "succeeded":
                raise ResourceConflictError("任务状态已变化")
            if not actor and not self._authorized(row):
                self._change(rid, key, expected, "confirm")
                raise ResourceConflictError("续接执行权限已变化")
            self._change(rid, key, expected, "dispatching", run_id=admission.workflow_run.workflow_run_id)
        except Exception as exc:
            self.service.fail_admitted_sync_workflow_run(admission, error=exc)
            raise
        result = self.service.invoke_admitted_sync_workflow_run(admission)
        if result.workflow_run.workflow_run_id != admission.workflow_run.workflow_run_id:
            raise ResourceConflictError("续接回执的执行编号不一致，请核对原执行记录")
        state = "completed" if result.workflow_run.state == "succeeded" else "check_result"
        self._change(rid, key, "dispatching", state)
        return {"state": state, "run_id": result.workflow_run.workflow_run_id}
