"""workflow task.get 节点测试。"""

from __future__ import annotations

from pathlib import Path

from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphInput,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.service.application.tasks.task_service import (
    CreateTaskRequest,
    SqlAlchemyTaskService,
)
from backend.service.application.workflows.runtime_service import WorkflowRuntimeService
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from tests.test_workflow_runtime_sanitization import (
    _build_runtime_service as _build_base_runtime_service,
)
from tests.workflow_official_packages import execute_snapshot


def test_task_get_preview_has_no_system_access(tmp_path: Path) -> None:
    """图预览不能借用正式快照的系统服务权限。"""
    from tests.workflow_editor_graph_support import execute_editor_graph

    service, _, _ = _build_task_runtime_service(tmp_path)
    result = execute_editor_graph(
        service, project_id="project-1", application=_build_task_get_application(),
        template=_build_task_get_template(task_id="not-submitted"), input_bindings={},
    )
    assert result.state == "failed" and not result.outputs
    assert result.error_message == "请使用正式运行实例调用系统能力"


def test_snapshot_run_task_get_node_reads_existing_task_detail(tmp_path: Path) -> None:
    """验证 task.get 节点可以在正式快照中返回任务详情。"""

    service, _, session_factory = _build_task_runtime_service(tmp_path)
    task_record = SqlAlchemyTaskService(session_factory).create_task(
        CreateTaskRequest(
            project_id="project-1",
            task_kind="demo-task",
            display_name="Demo Task",
            created_by="tester",
            task_spec={"dataset_id": "dataset-1"},
            metadata={"source": "unit-test"},
        )
    )

    snapshot_run = execute_snapshot(service, project_id="project-1", application=_build_task_get_application(), template=_build_task_get_template(task_id=task_record.task_id, include_events=True), input_bindings={})

    body = snapshot_run.outputs["task_body"]
    assert body["task_id"] == task_record.task_id
    assert body["task_kind"] == "demo-task"
    assert body["task_spec"]["dataset_id"] == "dataset-1"
    assert body["events"][0]["event_type"] == "status"


def test_snapshot_run_task_get_node_defaults_to_lightweight_detail(tmp_path: Path) -> None:
    """验证 task.get 节点默认不返回事件列表。"""

    service, _, session_factory = _build_task_runtime_service(tmp_path)
    task_record = SqlAlchemyTaskService(session_factory).create_task(
        CreateTaskRequest(
            project_id="project-1",
            task_kind="demo-task-default-lightweight",
            display_name="Default Lightweight Task",
            created_by="tester",
            task_spec={"dataset_id": "dataset-lightweight-1"},
        )
    )

    snapshot_run = execute_snapshot(service, project_id="project-1", application=_build_task_get_application(), template=_build_task_get_template(task_id=task_record.task_id), input_bindings={})

    body = snapshot_run.outputs["task_body"]
    assert body["task_id"] == task_record.task_id
    assert body["task_kind"] == "demo-task-default-lightweight"
    assert body["events"] == []


def test_snapshot_run_task_get_node_accepts_dynamic_request_payload(tmp_path: Path) -> None:
    """验证 task.get 节点可以从 request 输入读取动态 task_id。"""

    service, _, session_factory = _build_task_runtime_service(tmp_path)
    task_record = SqlAlchemyTaskService(session_factory).create_task(
        CreateTaskRequest(
            project_id="project-1",
            task_kind="demo-task-dynamic",
            display_name="Dynamic Task",
            created_by="tester",
            task_spec={"dataset_id": "dataset-dynamic-1"},
            metadata={"source": "dynamic-test"},
        )
    )

    snapshot_run = execute_snapshot(service, project_id="project-1", application=_build_dynamic_task_get_application(), template=_build_dynamic_task_get_template(), input_bindings={
                "request_payload": {
                    "value": {
                        "task_id": task_record.task_id,
                        "include_events": False,
                    }
                }
            })

    body = snapshot_run.outputs["task_body"]
    assert body["task_id"] == task_record.task_id
    assert body["task_kind"] == "demo-task-dynamic"
    assert body["task_spec"]["dataset_id"] == "dataset-dynamic-1"
    assert body["events"] == []


def _build_task_runtime_service(
    tmp_path: Path,
) -> tuple[WorkflowRuntimeService, LocalWorkflowJsonService, object]:
    """构造支持 task.get 节点测试的 runtime service。"""

    service, workflow_service, _node_catalog_registry = _build_base_runtime_service(tmp_path)
    return service, workflow_service, service.session_factory


def _build_task_get_template(*, task_id: str, include_events: bool | None = None) -> WorkflowGraphTemplate:
    """构造 task.get 最小模板。"""

    parameters: dict[str, object] = {"task_id": task_id}
    if include_events is not None:
        parameters["include_events"] = include_events

    return WorkflowGraphTemplate(
        template_id="task-get-template",
        template_version="1.0.0",
        display_name="Task Get Template",
        nodes=(
            WorkflowGraphNode(
                node_id="task_get",
                node_type_id="custom.amvar.system.task.get",
                parameters=parameters,
            ),
        ),
        edges=(),
        template_inputs=(),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="task_body",
                display_name="Task Body",
                payload_type_id="response-body.v1",
                source_node_id="task_get",
                source_port="body",
            ),
        ),
    )


def _build_task_get_application() -> FlowApplication:
    """构造 task.get 最小流程应用。"""

    return FlowApplication(
        application_id="task-get-app",
        display_name="Task Get App",
        template_ref=FlowTemplateReference(
            template_id="task-get-template",
            template_version="1.0.0",
            source_kind="json-file",
            source_uri="placeholder",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="task_body",
                direction="output",
                template_port_id="task_body",
                binding_kind="workflow-execute-output",
                config={"payload_type_id": "response-body.v1"},
                metadata={},
            ),
        ),
        runtime_mode="python-json-workflow",
        metadata={},
    )


def _build_dynamic_task_get_template() -> WorkflowGraphTemplate:
    """构造通过 request 输入驱动 task.get 的模板。"""

    return WorkflowGraphTemplate(
        template_id="task-get-dynamic-template",
        template_version="1.0.0",
        display_name="Task Get Dynamic Template",
        nodes=(
            WorkflowGraphNode(
                node_id="task_get",
                node_type_id="custom.amvar.system.task.get",
                parameters={},
            ),
        ),
        edges=(),
        template_inputs=(
            WorkflowGraphInput(
                input_id="request_payload",
                display_name="Request Payload",
                payload_type_id="value.v1",
                target_node_id="task_get",
                target_port="request",
            ),
        ),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="task_body",
                display_name="Task Body",
                payload_type_id="response-body.v1",
                source_node_id="task_get",
                source_port="body",
            ),
        ),
    )


def _build_dynamic_task_get_application() -> FlowApplication:
    """构造通过 request 输入驱动 task.get 的流程应用。"""

    return FlowApplication(
        application_id="task-get-dynamic-app",
        display_name="Task Get Dynamic App",
        template_ref=FlowTemplateReference(
            template_id="task-get-dynamic-template",
            template_version="1.0.0",
            source_kind="json-file",
            source_uri="placeholder-dynamic",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="request_payload",
                direction="input",
                template_port_id="request_payload",
                binding_kind="workflow-execute-input",
                config={"payload_type_id": "value.v1"},
                metadata={},
            ),
            FlowApplicationBinding(
                binding_id="task_body",
                direction="output",
                template_port_id="task_body",
                binding_kind="workflow-execute-output",
                config={"payload_type_id": "response-body.v1"},
                metadata={},
            ),
        ),
        runtime_mode="python-json-workflow",
        metadata={},
    )
