"""工作流复用已有标注作业和数据集发布流程。"""

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.service import (
    get_optional_int_parameter,
    get_optional_str_parameter,
    overlay_parameters_from_object_input,
    require_str_parameter,
    require_workflow_service_node_runtime,
    resolve_created_by,
)
from backend.service.application.errors import InvalidRequestError


def _publish(request):
    """每次发布使用运行编号和节点标识生成稳定请求号，目标固定在发布图中。"""
    from hashlib import sha256

    from pydantic import ValidationError

    from backend.contracts.annotations import PublishVersion
    from backend.service.application.annotations import AnnotationService

    target = {
        k: request.parameters.get(k)
        for k in ("dataset_id", "dataset_name", "split_ratios")
    }
    request = overlay_parameters_from_object_input(request)
    context = require_workflow_service_node_runtime(request)
    job_id = require_str_parameter(request, "job_id")
    version_id = get_optional_str_parameter(request, "version_id")
    run_id = request.execution_metadata.get("workflow_run_id")
    if not run_id:
        raise InvalidRequestError("标注发布需要正式执行编号")
    info = context.annotation_summary(
        require_str_parameter(request, "project_id"),
        job_id,
        version_id=version_id,
        dataset_id=target["dataset_id"],
    )
    revision = get_optional_int_parameter(request, "expected_revision")
    try:
        body = PublishVersion(
            request_id=sha256(f"{run_id}\0{request.node_id}".encode()).hexdigest(),
            expected_revision=revision
            if revision is not None
            else info["expected_revision"],
            **target,
        )
    except ValidationError as exc:
        raise InvalidRequestError(
            "请指定已有数据集 ID 或新数据集名称，划分比例合计应为 100"
        ) from exc
    config = body.publication_config(job_id)
    if version_id:
        config["version_id"] = version_id
    task = AnnotationService(context.session_factory, context.dataset_storage).submit(
        job_id,
        "publish" if version_id else "publish_job",
        body.request_id,
        config,
        resolve_created_by(request),
        project_id=info["project_id"],
    )
    return {"body": {"task_id": task.task_id, "state": task.state}}


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id="custom.amvar.system.annotation-publish.submit",
        display_name="从标注生成数据集",
        category="core.annotation",
        description="使用已标注样本生成数据集版本。可选固定标注版本，已有数据集 ID 和新名称二选一。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        input_ports=(
            NodePortDefinition(
                name="request",
                display_name="标注作业",
                payload_type_id="value.v1",
                required=False,
            ),
        ),
        output_ports=(
            NodePortDefinition(
                name="body", display_name="发布任务", payload_type_id="response-body.v1"
            ),
        ),
        parameter_schema={
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "title": "标注作业 ID"},
                "version_id": {"type": "string", "title": "标注版本 ID（留空取当前）"},
                "dataset_id": {"type": "string", "title": "已有数据集 ID"},
                "dataset_name": {"type": "string", "title": "新数据集名称"},
                "split_ratios": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "title": "训练、验证、测试比例",
                },
            },
        },
        capability_tags=("service.annotation", "task.submit"),
    ),
    handler=_publish,
)
