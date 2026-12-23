"""项目状态节点。作用域和参数直接由图中的节点声明。"""

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.entries import _port
from backend.nodes.core_nodes.support.logic import (
    build_value_payload,
    require_value_payload,
)
from backend.service.application.errors import InvalidRequestError

_NAMES = {"get": "读取项目变量", "set": "写入项目变量", "increment": "累计项目计数", "clear": "清除项目变量"}


def _execute(request):
    """读本次调用开始时的快照。输出增量，不把未提交的快照当成累计结果。"""
    action = request.node_definition.node_type_id.rsplit(".", 1)[1]
    context = request.runtime_context
    if action == "get":
        found = request.node_id in context.project_snapshot
        return {
            "value": build_value_payload(context.project_snapshot.get(request.node_id, request.parameters.get("default"))),
            "assigned": build_value_payload(found),
        }
    if action == "set":
        value = require_value_payload(request.input_values["value"], field_name="value")["value"]
    elif action == "increment":
        value = request.parameters.get("delta", 1)
        if type(value) is not int:
            raise InvalidRequestError("累计增量必须为整数")
    else:
        value = True
    context.project_changes.append((request.node_id, value))
    return {"value": build_value_payload(value)}


def project_spec(action: str) -> CoreNodeSpec:
    """在现有变量分类下提供项目读写、原子累计与清除操作。"""
    properties = {
        "name": {"type": "string", "title": "变量名", "minLength": 1, "maxLength": 128},
    }
    if action in ("set", "increment"):
        properties["retain"] = {"type": "boolean", "title": "重启后保留", "default": False}
    if action == "increment":
        properties["delta"] = {"type": "integer", "title": "每次增量", "default": 1}
    outputs = (_port(),)
    if action == "get":
        properties["default"] = {"title": "未赋值时的默认值"}
        outputs += (_port("assigned").model_copy(update={"display_name": "已赋值"}),)
    if action == "increment":
        outputs = (_port().model_copy(update={"display_name": "本次增量"}),)
    return CoreNodeSpec(
        node_definition=NodeDefinition(
            node_type_id=f"core.logic.project.{action}", display_name=_NAMES[action],
            category="core.logic.variable",
            description={
                "get": "读取调用开始时的项目公共值。未赋值时返回默认值。",
                "set": "调用成功后写入同项目共享的值。并发计数请使用累计项目计数。",
                "increment": "调用成功后原子累计。输出本次增量，累计值由后续调用读取。",
                "clear": "按名称清除本项目的变量及其保留值。",
            }[action],
            implementation_kind=NODE_IMPLEMENTATION_CORE,
            runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
            input_ports=(_port(),) if action == "set" else (_port("after", required=False),),
            output_ports=outputs,
            parameter_schema={"type": "object", "properties": properties, "required": ["name"],
                              "additionalProperties": False},
            capability_tags=("workflow.project",),
        ),
        handler=_execute,
    )
