"""任务完成入口。跟踪原任务尝试，执行前落盘占用，丢失回执时绝不自动重放。"""

import logging
from collections import deque
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Lock, RLock, Thread
from weakref import WeakValueDictionary

from backend.service.application.errors import (
    ResourceConflictError,
    ResourceNotFoundError,
    WorkflowRuntimeBusyError,
)
from backend.service.domain.tasks.workflow_link import (
    FIRST_ATTEMPT,
    bind_attempt,
    step_key,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

from .runtime.event_lines import continuation_event_exists
from .runtime.invokes import WorkflowRuntimeInvokeRequest

LOG = logging.getLogger(__name__)


def task_routes(template):
    """从原始发布图固定任务来源与后续入口，不接受调用参数指定下一步。"""
    return {n["parameters"]["task_node_id"]: n["node_id"] for n in template.get("nodes", ())
            if n.get("enabled", True) and n["node_type_id"] == "core.event.task"}


def task_state(task, row):
    """核对原尝试。尚未领取就终止的任务只能结束等待，不能据此派发。"""
    if not task or task.project_id != row["project_id"]:
        return "missing"
    current = task.current_attempt_no
    if task.state in ("failed", "cancelled", "timed_out") and current + 1 == row["attempt"]:
        return task.state
    if bind_attempt(task.state, current) != row["attempt"]:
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
    """只在存在待处理步骤时启动一个观察线程。只保存调度凭据，独立于运行历史。"""

    def __init__(self, manager):
        self.manager = manager
        self.service = None
        self._lock = Lock()
        self._runtime_locks: WeakValueDictionary[str, RLock] = WeakValueDictionary()
        self._watching = set()
        self._thread = None

    def _runtime_lock(self, rid: str) -> RLock:
        """返回按运行实例隔离的可重入锁，避免单实例登记阻塞其他实例。"""
        with self._lock:
            lock = self._runtime_locks.get(rid)
            if lock is None:
                lock = RLock()
                self._runtime_locks[rid] = lock
            return lock

    @contextmanager
    def _steps(self, *, write=False):
        """单次读取或状态转换，绝不跨外部调用持有事务。"""
        unit = SqlAlchemyUnitOfWork(self.manager.session_factory.create_session())
        try:
            yield unit.tasks
            if write:
                unit.commit()
        finally:
            unit.close()

    def _step(self, rid, key):
        """按完整键查找，避免因单次派发加载整个实例的历史。"""
        with self._steps() as repo:
            return repo.workflow_step(rid, key)

    def _watch(self, rid):
        with self._lock:
            self._watching.add(rid)
            if self.service and not self._thread:
                self._thread = Thread(target=self._loop, name="workflow-task-completion", daemon=True)
                self._thread.start()

    def attach(self, rid, *, group=None):
        """只自动恢复已确认提交、尚未派发的步骤。"""
        with self._runtime_lock(rid):
            with self._steps() as repo:
                waiting = repo.workflow_steps(rid, "waiting", "log_pending", "confirm")
            if waiting:
                self._watch(rid)

    def pause(self, rid):
        """主动停机先关准入，已提交但尚未收到原分支成功回执的步骤也不能自动执行。"""
        with self._runtime_lock(rid):
            with self._lock:
                self._watching.discard(rid)
            with self._steps(write=True) as repo:
                repo.pause_workflow_steps(rid)

    def list_steps(self, rid):
        """只展示未决步骤，已知终态可从实例事件查看。"""
        with self._steps() as repo:
            return repo.workflow_steps(rid)

    def _task(self, task_id):
        from backend.service.application.tasks.task_service import SqlAlchemyTaskService

        try:
            return SqlAlchemyTaskService(self.manager.session_factory).get_task(task_id, include_events=False).task
        except ResourceNotFoundError:
            return None

    def recover(self, runtime, *, group=None, submission=None, review=False):
        """失败或失联只核对原提交。任务完成本身不能代替原分支成功回执。"""
        rid = runtime.workflow_runtime_id
        if review:
            with self._runtime_lock(rid), self._steps(write=True) as repo:
                for row in repo.workflow_steps(rid):
                    if (row["project_id"] == runtime.project_id and row["submission_id"] == submission
                            and row["state"] in ("pending_submission", "paused_submission", "waiting", "confirm")):
                        repo.change_step(rid, row["id"], row["state"], "submission_review")
        else:
            self.attach(rid, group=group)

    def register(self, runtime, submission_id, entry, task_id, *, submitted=False, observed_attempt=None, stopped=False):
        """提交必须命中原事务。查询使用 Worker 当次读到的尝试，不能重新取最新尝试。"""
        task = self._task(task_id)
        if not task or task.project_id != runtime.project_id:
            raise ResourceConflictError("续接任务不属于当前项目")
        if not submitted and (type(observed_attempt) is not int or observed_attempt < 0):
            raise ResourceConflictError("查询回执缺少任务尝试号")
        rid = runtime.workflow_runtime_id
        attempt = FIRST_ATTEMPT if submitted else observed_attempt
        key = step_key(entry, task_id, attempt)
        version = runtime.metadata["workflow_app_version_id"]
        with self._runtime_lock(rid):
            with self._steps(write=True) as repo:
                current = repo.workflow_step(rid, key)
                state = "confirm" if stopped else "waiting"
                if submitted:
                    if not current:
                        raise ResourceConflictError("未找到同事务的任务提交凭据")
                    if current["state"] not in ("pending_submission", "paused_submission"):
                        return
                    if (current["submission_id"] != submission_id or current["project_id"] != runtime.project_id
                            or current["version"] != version):
                        raise ResourceConflictError("原提交与任务回执不匹配")
                    if current["state"] == "paused_submission":
                        state = "confirm"
                    if not repo.change_step(rid, key, current["state"], state, owner=runtime.created_by):
                        return
                elif current:
                    return
                else:
                    repo.observe_step(rid, key, state, {
                        "task_id": task_id, "attempt": attempt, "entry_id": entry,
                        "submission_id": submission_id, "project_id": runtime.project_id,
                        "version": version, "owner": runtime.created_by,
                    })
            if state == "waiting" or task.state != "succeeded" or task.current_attempt_no != attempt:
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
                        with self._runtime_lock(rid):
                            with self._steps() as repo:
                                rows = repo.workflow_steps(rid, "waiting", "log_pending", "confirm")
                                # 停机期间结束的任务只清理失败项，已成功的留给操作员，不持续轮询。
                                keys = [
                                    row["id"] for row in rows if row["state"] != "confirm"
                                    or task_state(repo.get_task(row["task_id"]), row) != "succeeded"
                                ]
                            if not keys:
                                with self._lock:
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
        with self._runtime_lock(rid), self._steps(write=True) as repo:
            if not repo.change_step(rid, key, expected, state, **extra):
                raise ResourceConflictError("续接状态已经变化")

    def _close(self, rid, row, *, reason=None, run=None, actor=None):
        """条件更新先关闭业务步骤。日志失败只补写事件，不重新受理业务。"""
        key = row["id"]
        if reason:
            pending = {k: row[k] for k in ("task_id", "attempt", "entry_id")}
            pending["reason"] = reason
        else:
            pending = {"run_id": run.workflow_run_id, "result": run.state, "actor": actor}
        with self._runtime_lock(rid):
            pending["closed_at"] = datetime.now(UTC).isoformat()
            self._change(rid, key, row["state"], "log_pending", **pending)
            try:
                self._flush_log(rid, key, pending, run=run)
            except Exception:
                LOG.exception("续接步骤已关闭，事件待补写 %s / %s", rid, key)
                self._watch(rid)

    def _flush_log(self, rid, key, pending, *, run=None):
        """补写时以实例、步骤和执行编号去重，不从日志恢复派发权。"""
        reason = pending.get("reason")
        if reason:
            runtime = self.service.get_workflow_app_runtime(rid)
            self.service._append_workflow_app_runtime_event(
                runtime, event_type="runtime.continuation_skipped", message="原任务不再满足续接条件，未派发",
                created_at=pending["closed_at"],
                payload={"step_id": key, **{k: pending[k] for k in ("task_id", "attempt", "entry_id", "reason")}},
            )
        else:
            run = run or self.service.get_workflow_run(pending["run_id"])
            if (run.workflow_runtime_id != rid or run.workflow_run_id != pending["run_id"]
                    or run.state != pending["result"]):
                raise ResourceConflictError("核对记录已变化")
            self.service._append_workflow_run_event(
                run, event_type="run.continuation_reconciled", message="已核对原执行记录，未重新执行",
                payload={"actor": pending["actor"], "step_id": key, "result": run.state,
                         "closed_at": pending["closed_at"]},
            )
        self._change(rid, key, "log_pending", reason or "completed")

    def reconcile(self, rid, key, *, actor):
        """核对已派发步骤的原始执行证据。无记录或结果未知时不关闭、不重发。"""
        from backend.contracts.workflows.entries import ROUTE_KEY

        row = self._step(rid, key)
        original = row and row["state"] in ("pending_submission", "paused_submission", "submission_review")
        if not original and (not row or row["state"] not in ("dispatching", "check_result") or not row.get("run_id")):
            raise ResourceConflictError("没有可核对的执行记录")
        run_id = row["submission_id"] if original else row["run_id"]
        try:
            run = self.service.get_workflow_run(run_id)
        except ResourceNotFoundError as exc:
            raise ResourceConflictError("未保存或已清理原执行记录，无法核对，未重新执行") from exc
        if (run.workflow_run_id != run_id or run.workflow_runtime_id != rid
                or run.project_id != row["project_id"] or run.workflow_app_version_id != row["version"]
                or run.state not in ("succeeded", "failed", "cancelled", "timed_out")):
            raise ResourceConflictError("执行结果无法确认，保留待核对状态")
        event = {k: row[k] for k in ("task_id", "attempt", "submission_id")}
        # 派发时已核实任务成功并持久化 run_id。事后只允许关闭这次执行，任务现状不能替代历史凭据。
        if not original and (run.metadata.get(ROUTE_KEY) != "task:" + row["entry_id"]
                             or run.metadata.get("task_completion") != event
                             or key != step_key(row["entry_id"], row["task_id"], row["attempt"])):
            raise ResourceConflictError("续接执行与任务不一致，保留待核对状态")
        with self._runtime_lock(rid):
            if self._step(rid, key) != row:
                raise ResourceConflictError("续接状态已经变化")
            self._close(rid, row, run=run, actor=actor)
        return {"state": "completed", "run_id": run.workflow_run_id, "result": run.state}

    def advance(self, rid, key, *, actor=None):
        """仅任务成功才派发。提交与执行之间先持久化执行编号，异常后不重放。"""
        expected = "confirm" if actor else "waiting"
        row = self._step(rid, key)
        if not actor and row and row["state"] == "log_pending":
            with self._runtime_lock(rid):
                if self._step(rid, key) == row:
                    if continuation_event_exists(self.manager.dataset_storage, rid, key, row.get("run_id")):
                        self._change(rid, key, "log_pending", row.get("reason", "completed"))
                    else:
                        self._flush_log(rid, key, row)
            return
        if not actor and row and row["state"] == "confirm":
            state = task_state(self._task(row["task_id"]), row)
            if state not in ("waiting", "succeeded"):
                self._close(rid, row, reason=state)
                return
            raise ResourceConflictError("主动停机后需要人工确认")
        if not row or row["state"] != expected:
            raise ResourceConflictError("任务已处理或不处于可续接状态")
        state = task_state(self._task(row["task_id"]), row)
        if state != "succeeded":
            if state != "waiting":
                self._close(rid, row, reason=state)
            if actor:
                raise ResourceConflictError("原任务尚未成功或尝试次数已变化")
            return
        runtime = self.service.get_workflow_app_runtime(rid)
        if runtime.metadata.get("workflow_app_version_id") != row["version"] or runtime.project_id != row["project_id"]:
            self._close(rid, row, reason="version_changed")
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
