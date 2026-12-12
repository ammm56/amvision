"""整张 Workflow 图共用的 CPU 核心选择。"""

from backend.contracts.workflows.workflow_graph import (
    CPU_CORE_POLICY_NODE,
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    WorkflowCpuCorePolicy,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)


def _handler(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """声明在执行边界已经应用；不在图遍历途中更改调度。"""
    return {}


CORE_NODE_SPEC = CoreNodeSpec(
    node_definition=NodeDefinition(
        node_type_id=CPU_CORE_POLICY_NODE,
        display_name="CPU Core Policy",
        category="core.logic.parallel",
        description="无需连线。整张图从第一个计算节点起使用所选核心；执行主机无法识别或分配指定核心时拒绝运行。",
        implementation_kind=NODE_IMPLEMENTATION_CORE,
        runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
        parameter_schema=WorkflowCpuCorePolicy.model_json_schema(),
        capability_tags=("workflow.execution-policy",),
    ),
    handler=_handler,
)
