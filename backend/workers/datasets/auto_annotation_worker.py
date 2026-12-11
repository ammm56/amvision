"""自动标注 worker，按部署通道或 Workflow 契约逐图执行并写入。"""

from hashlib import file_digest
from time import monotonic, sleep

from backend.service.application.auto_annotation_deployments import normalize_candidates
from backend.service.application.auto_annotation_workflows import (
    encode_workflow_text_input_binding,
    normalize_workflow_candidates,
)
from backend.service.application.auto_annotations import (
    TERMINAL_RESULT_STATES,
    AutoAnnotationService,
    check_run_actor,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceError,
)
from backend.service.application.tasks.task_service import (
    RecordTaskProgressRequest,
    TaskStateCommandRequest,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    AnnotationRepository,
    annotation_transaction,
)
from backend.service.infrastructure.persistence.auto_annotation_repository import (
    AutoAnnotationRepository,
)


class AutoAnnotationWorker:
    """以图像边界保存结果，恢复时继续未持久化的范围。"""

    def __init__(self, jobs, executor, workflow_executor=None):
        """复用异步部署客户端及主服务持有的同步部署、Workflow 网关。"""
        self.jobs = jobs
        self.executor = executor
        self.service_gateway = workflow_executor
        self.service = AutoAnnotationService(jobs.factory, jobs.storage)

    def run(self, task, fence, tick):
        """遍历固定范围并保存每个样本的生成结果。"""
        job_id, run_id = task.task_spec["job_id"], task.task_spec["config"]["run_id"]
        with annotation_transaction(self.jobs.factory) as domain:
            repo = AutoAnnotationRepository(domain.session)
            run = repo.run(job_id, run_id)
            job = domain.job(job_id)
            self.service._check_job(job, run)
            check_run_actor(domain.session, run, job["project_id"])
            config = run.config
            counts = repo.counts(run_id)
            total = sum(counts.values())
            completed = sum(counts.get(state, 0) for state in TERMINAL_RESULT_STATES)
            pending = [
                row.sample_id
                for row in repo.results(run_id, states=("queued", "running"))
            ]
            # 旧 Worker 可能已持久化候选，但尚未将其写入样本。
            uncommitted = [
                row.sample_id for row in repo.results(run_id, states=("succeeded",))
                if row.candidates and row.applied_revision is None and not row.error_code
            ]
        for sample_id in uncommitted:
            tick()
            self._checkpoint(task, fence, sample_id, completed, total, "running", write_sample=True)
        for sample_id in pending:
            tick()
            with annotation_transaction(self.jobs.factory) as domain:
                repo = AutoAnnotationRepository(domain.session)
                job, sample = domain.job(job_id), domain.sample(job_id, sample_id)
                run = repo.run(job_id, run_id)
                self.service._check_job(job, run)
                check_run_actor(domain.session, run, job["project_id"])
                item = repo.result(run, sample_id)
                if item.state in TERMINAL_RESULT_STATES:
                    continue
                interrupted = item.state == "running"
                eligible = self.service.current_sample(sample, item)
            started = monotonic()
            error, candidates = None, []
            if interrupted:
                error = ServiceError(
                    "上一次推理在途时工作进程中断，结果待核对",
                    code="auto_annotation_result_unknown",
                    status_code=409,
                )
            elif eligible:
                try:
                    path = self.jobs.storage.resolve(sample["image_key"])
                    with path.open("rb") as image:
                        if (
                            file_digest(image, "sha256").hexdigest()
                            != sample["image_digest"]
                        ):
                            raise InvalidRequestError("图片内容已偏离固定摘要")
                    candidates = self._predict(
                        task, fence, tick, job, sample, run_id, config, completed, total
                    )
                except OSError:
                    error = InvalidRequestError("固定样本图片不可读取")
                except (ResourceConflictError, ResourceNotFoundError):
                    # 固定部署变化后保留已提交结果，其余样本停止派发。
                    raise
                except ServiceError as exc:
                    error = exc
            else:
                error = InvalidRequestError("样本草稿已变更")
            elapsed = int(1000 * (monotonic() - started))
            tick()

            def store(row, err=error, ms=elapsed, cands=candidates):
                """样本结果与当前 TaskAttempt 进度原子提交。"""
                row.state = "failed" if err else "succeeded"
                row.elapsed_ms = ms
                row.error_code = err.code if err else None
                row.error = err.message[:1024] if err else None
                row.candidates = cands

            completed += 1
            self._checkpoint(task, fence, sample_id, completed, total, "running", store,
                             write_sample=not error and bool(candidates))
        with annotation_transaction(self.jobs.factory) as domain:
            counts = AutoAnnotationRepository(domain.session).counts(run_id)
        if not counts.get("succeeded"):
            raise InvalidRequestError("本次运行没有成功处理的样本")
        self.jobs.tasks.execute_task_state_command(
            TaskStateCommandRequest(
                task_id=task.task_id,
                target_state="succeeded",
                expected_states=("running",),
                expected_current_attempt_no=task.current_attempt_no,
                fence=fence,
                result_patch={"run_id": run_id, "sample_counts": counts},
                progress_patch={"percent": 100, "stage": "completed"},
                message="自动标注运行结束",
            )
        )

    def _predict(
        self, task, fence, tick, job, sample, run_id, config, completed, total
    ):
        """已明确拒绝的 busy 请求可有限退避；未知超时保留失败供人工重试。"""

        def attempt(row):
            row.state = "running"
            row.attempts += 1

        is_workflow = config["source"].get("kind") == "workflow-app"
        for remaining in (2, 1, 0):
            tick()
            if is_workflow:
                runtime = self.service.workflows.verify(job, config["source"])
                self._checkpoint(
                    task, fence, sample["id"], completed, total, "running", attempt
                )
                try:
                    text_payload_types = {
                        str(item["binding_id"]): str(item.get("payload_type_id") or "")
                        for item in (config["source"].get("text_inputs") or [])
                        if isinstance(item, dict) and item.get("binding_id")
                    }
                    outputs = self.service_gateway.execute_workflow(
                        workflow_runtime_id=runtime.workflow_runtime_id,
                        project_id=job["project_id"],
                        input_bindings={
                            key: encode_workflow_text_input_binding(
                                val, text_payload_types.get(key)
                            )
                            for key, val in (config.get("text_inputs") or {}).items()
                        },
                        image_input_binding=str(config["image_input"]),
                        image_key=sample["image_key"],
                        image_width=sample["width"],
                        image_height=sample["height"],
                        output_binding=str(config["output_binding"]),
                        expected_app_version_id=config["source"].get("workflow_app_version_id"),
                        expected_runtime_generation=config["source"].get("generation"),
                        created_by=task.created_by,
                        owner_id=str(config.get("workflow_owner_id") or config.get("owner_id") or ""),
                    )
                except ServiceError as error:
                    if error.code not in {"workflow_runtime_busy", "workflow_app_runtime_busy"} or not remaining:
                        raise
                    self._checkpoint(task, fence, sample["id"], completed, total, "waiting")
                    sleep(0.5 if remaining == 2 else 1.0)
                    continue
                self.service.workflows.verify(job, config["source"])
                return normalize_workflow_candidates(
                    outputs, run_id=run_id, sample=sample, config=config, job=job
                )

            source, process = self.service.deployments.verified_runtime(job, config["source"])
            self._checkpoint(
                task, fence, sample["id"], completed, total, "running", attempt
            )
            try:
                if source["async_ready"]:
                    raw = self.service.deployments.predict(
                        self.executor, process, task_type=job["task_type"],
                        config=config, image_key=sample["image_key"],
                    )
                else:
                    raw = self.service_gateway.predict_sync_deployment(
                        owner_id=config.get("annotation_gateway_owner_id") or config["owner_id"],
                        deployment_id=source["deployment_instance_id"],
                        task_type=job["task_type"], image_key=sample["image_key"],
                        score_threshold=config["score_threshold"],
                    )
            except ServiceError as error:
                if error.code != "deployment_inference_busy" or not remaining:
                    raise
                self._checkpoint(task, fence, sample["id"], completed, total, "waiting")
                sleep(0.5 if remaining == 2 else 1.0)
                continue
            self.service.deployments.verify(job, config["source"])
            return normalize_candidates(
                raw, run_id=run_id, sample=sample, config=config, job=job
            )

    def _checkpoint(self, task, fence, sample_id, completed, total, stage, mutate=None, *, write_sample=False):
        """通过 Task 进度事务拒绝已取消或过期 worker 追加检查点。"""

        def persist(unit):
            repo = AutoAnnotationRepository(unit.session)
            domain = AnnotationRepository(unit.session)
            run = repo.run(task.task_spec["job_id"], task.task_spec["config"]["run_id"])
            check_run_actor(unit.session, run, domain.job(run.job_id)["project_id"])
            if mutate or write_sample:
                row = repo.result(run, sample_id)
                if mutate:
                    mutate(row)
                if write_sample:
                    self.service.apply_sample_result(domain, repo, run, row, task.created_by)

        self.jobs.tasks.record_task_progress(
            RecordTaskProgressRequest(
                task_id=task.task_id,
                fence=fence,
                progress={
                    "percent": min(99, int(100 * completed / total)),
                    "stage": stage,
                    "processed_samples": completed,
                    "total_samples": total,
                },
                event_payload={"sample_id": sample_id},
                message="正在生成自动标注候选",
            ),
            persist_checkpoint=persist,
        )
