"""数据集导出 service node。"""

from __future__ import annotations

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.service import (
    build_response_body_output,
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
    resolve_created_by,
    resolve_display_name,
)
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)


def _dataset_export_submit_handler(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """调用现有 DatasetExport 任务提交服务。"""

    fixed = request.parameters
    request = overlay_parameters_from_object_input(request)
    runtime_context = require_workflow_service_node_runtime(request)
    from pydantic import ValidationError

    from backend.contracts.datasets.export import DatasetExportCreateRequestBody
    from backend.service.application.datasets.exports import DatasetExportRequest
    from backend.service.application.errors import InvalidRequestError

    # 不能把已经核对过的固定范围带到上游传来的另一个版本。
    if fixed.get("dataset_version_id") and any(
        fixed.get(k) is not None for k in ("selection", "source_category_ids", "category_names", "included_splits")
    ):
        for key in ("dataset_id", "dataset_version_id"):
            if fixed.get(key) and fixed[key] != request.parameters.get(key):
                raise InvalidRequestError(f"{key} 与固定导出范围不一致")
    # 仅提取导出接口声明的字段，忽略上游同时传入的其他业务引用。
    fields = {k: v for k, v in request.parameters.items() if k in DatasetExportCreateRequestBody.model_fields
              and v is not None}
    for key in ("project_id", "dataset_id", "dataset_version_id", "format_id"):
        fields[key] = require_str_parameter(request, key)
    try:
        body = DatasetExportCreateRequestBody.model_validate(fields)
    except ValidationError as exc:
        raise InvalidRequestError("数据集导出参数无效", details={"field": exc.errors()[0]["loc"]}) from exc
    submission = runtime_context.build_dataset_export_task_service().submit_export_task(
        DatasetExportRequest(**body.model_dump(exclude={"display_name"})),
        created_by=resolve_created_by(request),
        display_name=resolve_display_name(request),
    )
    return build_response_body_output(submission)


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.dataset-export.submit",
        display_name="Submit Dataset Export",
        category="core.dataset.export",
        description="按现有 DatasetExport API 的公开参数直接提交一个导出任务。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="request",
                display_name="Request",
                payload_type_id="value.v1",
                required=False,
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="body",
                display_name="Body",
                payload_type_id="response-body.v1",
            ),
        ),
        parameter_schema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "dataset_id": {"type": "string"},
                "dataset_version_id": {"type": "string"},
                "format_id": {"type": "string"},
                "output_object_prefix": {"type": "string"},
                "category_names": {"type": "array", "items": {"type": "string"}},
                "include_test_split": {"type": "boolean"},
                "included_splits": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "source_category_ids": {"type": "array", "items": {"type": "integer"}, "maxItems": 10000},
                "package_name": {"type": "string", "maxLength": 180},
                "selection": {"type": "object"},
                "annotation_handoff": {"type": "boolean"},
                "display_name": {"type": "string"},
                "created_by": {"type": "string"},
            },
            "required": ["dataset_id", "dataset_version_id", "format_id"],
        },
        capability_tags=("service.dataset.export", "task.submit"),
    ),
    handler=_dataset_export_submit_handler,
)
