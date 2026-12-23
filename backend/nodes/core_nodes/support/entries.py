"""图入口和实例内存节点，资源、调度和执行由 Workflow Runtime 负责。"""

from __future__ import annotations

import json

from backend.contracts.workflows.workflow_graph import (
    NODE_IMPLEMENTATION_CORE,
    NODE_RUNTIME_PYTHON_CALLABLE,
    NodeDefinition,
    NodePortDefinition,
)
from backend.nodes.core_nodes.support.base import CoreNodeSpec
from backend.nodes.core_nodes.support.logic import (
    build_value_payload,
    require_value_payload,
)
from backend.nodes.core_nodes.support.state import require_workflow_variable_name
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.graph_executor import (
    WorkflowNodeExecutionRequest,
)


def _port(name="value", *, required=True):
    """构建通用 JSON 值端口。"""
    return NodePortDefinition(
        name=name,
        display_name=name.title(),
        payload_type_id="value.v1",
        required=required,
    )


def _entry(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """有输入时透传值，否则提供事件信息，便于下游按需读取。"""
    if request.node_definition.node_type_id in ("core.event.change", "core.event.timeout"):
        return {"value": build_value_payload(request.execution_metadata.get("state_event"))}
    if request.node_definition.node_type_id == "core.event.task":
        return {"value": build_value_payload(request.execution_metadata.get("task_completion"))}
    if request.node_definition.node_type_id == "core.event.sdk":
        return {"value": build_value_payload(request.execution_metadata.get("sdk_event_value"))}
    value = request.input_values.get("value")
    if value is None:
        value = build_value_payload(
            {
                "entry": request.node_id,
                "type": request.node_definition.node_type_id.removeprefix(
                    "core.event."
                ),
                "event_id": request.execution_metadata.get("trigger_event_id"),
            }
        )
    return {"value": value}


def event_spec(kind: str, name: str, description: str) -> CoreNodeSpec:
    """定义可直接连线的入口。没有值输入的设备节点也可指定起始节点。"""
    from backend.contracts.workflows.entries import PROTOCOLS

    properties = {
        "display_name": {"type": "string", "title": "入口名称", "maxLength": 120},
        "group_id": {"type": "string", "title": "执行组", "default": "default"},
    }
    if kind not in ("start", "stop"):
        properties["allow_when_degraded"] = {
            "type": "boolean", "title": "其他必需组故障时仍接收请求", "default": False,
        }
    if kind == "trigger":
        properties["protocol"] = {
            "type": "string", "title": "触发协议", "enum": list(PROTOCOLS),
        }
    if kind in ("change", "timeout"):
        properties.update({
            "scope": {"type": "string", "title": "变量范围", "enum": ["project", "instance"], "default": "project"},
            "name": {"type": "string", "title": "变量名", "minLength": 1, "maxLength": 128},
            "wait_ms": {"type": "integer", "title": "执行组忙时最多等待（毫秒）",
                        "minimum": 0, "maximum": 60000, "default": 1000},
            "execution_timeout_seconds": {"type": "integer", "title": "执行超时（秒，0 跟随实例）",
                                          "minimum": 0, "maximum": 86400, "default": 0},
        })
        if kind == "timeout":
            properties["timeout_ms"] = {"type": "integer", "title": "未更新时限（毫秒）",
                                        "minimum": 100, "maximum": 86400000, "default": 5000}
    if kind == "task":
        properties["task_node_id"] = {
            "type": "string", "title": "任务来源节点 ID", "minLength": 1,
            "description": "填写另一条流程中的任务提交或任务查询节点 ID。任务成功后执行此分支。",
        }
    if kind == "daily":
        properties["at"] = {"type": "string", "title": "每日时间（HH:MM）", "default": "08:00"}
        properties["utc_offset"] = {"type": "string", "title": "固定时区（UTC 偏移）", "default": "+08:00"}
    if kind == "interval":
        properties["interval_ms"] = {
            "type": "integer",
            "title": "间隔（毫秒）",
            "minimum": 100,
            "maximum": 86400000,
            "default": 1000,
        }
        properties["mode"] = {
            "type": "string",
            "title": "调度方式",
            "enum": ["fixed-delay", "fixed-rate"],
            "default": "fixed-delay",
        }
    properties["target_node_id"] = {
        "type": "string",
        "title": "起始节点（已连线可留空）",
    }
    return CoreNodeSpec(
        node_definition=NodeDefinition(
            node_type_id=f"core.event.{kind}",
            display_name=name,
            category="core.logic.event",
            description=description,
            implementation_kind=NODE_IMPLEMENTATION_CORE,
            runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
            input_ports=(_port(required=False),)
            if kind in ("trigger", "invoke")
            else (),
            output_ports=(_port(),),
            parameter_schema={
                "type": "object",
                "properties": properties,
                "additionalProperties": False,
            },
            capability_tags=("workflow.entry",),
        ),
        handler=_entry,
    )


def _state(request: WorkflowNodeExecutionRequest) -> dict[str, object]:
    """只允许有界 JSON 值，禁止在实例状态中保留图像、设备句柄或运行时对象。"""
    name = require_workflow_variable_name(request.parameters.get("name"))
    store = request.runtime_context.instance_values
    if request.node_definition.node_type_id.endswith(".set"):
        value = require_value_payload(
            request.input_values["value"], field_name="value"
        )["value"]
        if len(json.dumps({**store, name: value}, allow_nan=False).encode()) > 65536:
            raise InvalidRequestError("实例变量总量超过 64 KiB")
        store[name] = value
    return {
        "value": build_value_payload(store.get(name, request.parameters.get("default")))
    }


def state_spec(action: str) -> CoreNodeSpec:
    """实例变量可在独立流程之间传值，预览和重启使用全新状态。"""
    write = action == "set"
    properties = {"name": {"type": "string", "title": "变量名", "minLength": 1}}
    if not write:
        properties["default"] = {"title": "初始值"}
    return CoreNodeSpec(
        node_definition=NodeDefinition(
            node_type_id=f"core.logic.instance.{action}",
            display_name="写入实例变量" if write else "读取实例变量",
            category="core.logic.variable",
            description="同一运行实例内跨次使用，重启后清空。预览不改变运行实例。",
            implementation_kind=NODE_IMPLEMENTATION_CORE,
            runtime_kind=NODE_RUNTIME_PYTHON_CALLABLE,
            input_ports=(_port(),) if write else (_port("after", required=False),),
            output_ports=(_port(),),
            parameter_schema={
                "type": "object",
                "properties": properties,
                "required": ["name"],
            },
            capability_tags=("workflow.instance",),
        ),
        handler=_state,
    )
