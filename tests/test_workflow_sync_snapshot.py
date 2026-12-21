"""同步准入必须使用当前实例的实时修订，任何身份冲突都先于真实执行。"""

from dataclasses import replace

import pytest
from sqlalchemy import event, update

from backend.service.application.errors import (
    ResourceConflictError,
    ResourceNotFoundError,
)
from backend.service.application.workflows.runtime_service import (
    WorkflowAppRuntimeCreateRequest,
)
from backend.service.infrastructure.persistence.workflow_runtime_orm import (
    WorkflowAppRuntimeRecord,
)
from tests.test_workflow_runtime_sanitization import (
    WorkflowRuntimeWorkerRunResult,
    WorkflowRuntimeWorkerState,
    _build_image_decode_preview_application,
    _build_image_decode_preview_template,
    _build_runtime_service,
    _FakeWorkerManager,
)


def test_read_admission_once_and_reject_changed_or_missing_revision(tmp_path):
    """每次准入只发一条 SELECT，拒绝串实例、代次错误、指纹错误和活动修订丢失。"""
    manager = _FakeWorkerManager(
        worker_result=WorkflowRuntimeWorkerRunResult(
            state="succeeded", worker_state=WorkflowRuntimeWorkerState(observed_state="running")
        )
    )
    service, workflows, _ = _build_runtime_service(tmp_path, worker_manager=manager)
    engine = service.session_factory.engine
    try:
        with pytest.raises(ResourceNotFoundError):
            service._sync_admission_state("missing")
        workflows.save_template(project_id="project-1", template=_build_image_decode_preview_template())
        workflows.save_application(project_id="project-1", application=_build_image_decode_preview_application())
        runtime = service.create_workflow_app_runtime(
            WorkflowAppRuntimeCreateRequest(project_id="project-1", application_id="image-decode-preview-app"),
            created_by="workflow-user",
        )
        key = runtime.workflow_runtime_id
        service.start_workflow_app_runtime(key, updated_by="workflow-user")
        statements = []

        def record(conn, clauseelement, multiparams, params, execution_options):
            """记录语句对象，不保存绑定参数，防止每拍重新构建循环引用。"""
            if clauseelement.is_select:
                statements.append(clauseelement)

        event.listen(engine, "before_execute", record)
        try:
            current, revision = service._sync_admission_state(key)
            assert len(statements) == 1
            with pytest.raises(ResourceNotFoundError):
                service._sync_admission_state("missing")
            assert len(statements) == 2 and statements[0] is statements[1]
        finally:
            event.remove(engine, "before_execute", record)
        for invalid in (
            replace(revision, workflow_runtime_id="elsewhere"),
            replace(revision, generation=revision.generation + 1),
            replace(revision, expected_snapshot_fingerprint="changed"),
        ):
            with pytest.raises(ResourceConflictError):
                service._validate_active_revision(current, invalid)
        with engine.begin() as connection:
            connection.execute(
                update(WorkflowAppRuntimeRecord)
                .where(WorkflowAppRuntimeRecord.workflow_runtime_id == key)
                .values(active_revision_id="missing")
            )
        with pytest.raises(ResourceConflictError):
            service._sync_admission_state(key)
        assert manager.execution_tokens == {}
    finally:
        engine.dispose()
