"""基于公开 Node SDK 声明参数、端口和受控操作。"""

from functools import partial
from math import isfinite

from amvar_node_sdk.operations import bind_operations
from amvar_node_sdk.values import build_value_payload, require_value_payload

OPERATIONS = {
    "custom.amvar.ui.image-preview": "display.image-preview",
    "custom.amvar.ui.table-preview": "display.table-preview",
    "custom.amvar.ui.value-display": "display.value-display",
    "custom.amvar.ui.value-preview": "display.value-preview",
    "custom.amvar.ui.frame-window-preview": "display.frame-window-preview"
}


WIDGETS = ("metric", "indicator", "trend", "button", "number", "text")


def execute(request, *, kind):
    """校验实际事件值。SDK 直接调用和工作台操作使用相同的约束。"""
    value = require_value_payload(request.inputs["value"])["value"]
    # 读取项目设备返回的带时间戳的单点结果。纯标量没有采集时钟，界面标记接收时间。
    sampled_at = None
    if kind in {"metric", "indicator", "trend"} and isinstance(value, dict):
        sampled_at = value.get("timestamp")
        if type(sampled_at) not in (int, float) or not isfinite(sampled_at) or "value" not in value:
            raise ValueError("采样需要数值或状态及有效的采集时间")
        value = value["value"]
    params = request.parameters
    if kind in {"metric", "trend", "number"}:
        if type(value) not in (int, float) or not isfinite(value):
            raise ValueError("需要有限数值")
        if kind == "number" and not params.get("minimum", -1e9) <= value <= params.get("maximum", 1e9):
            raise ValueError("输入超出节点允许范围")
    elif kind == "indicator" and type(value) is not bool:
        raise ValueError("状态需要布尔值")
    elif kind == "button" and value is not True:
        raise ValueError("按钮仅接受 true")
    elif kind == "text" and (not isinstance(value, str) or not value.strip() or len(value) > 256):
        raise ValueError("需要 1 至 256 个字符的非空文本")
    body = {"type": "value-preview", "value": value, "title": params.get("title", "")}
    if sampled_at is not None:
        body["sampled_at"] = sampled_at
    return {"body": body, "value": build_value_payload(value)}


def register(context):
    """登记本包的操作，权限和资源由宿主管理。"""
    bind_operations(context, OPERATIONS)
    for kind in WIDGETS:
        context.register_python_callable("custom.amvar.ui." + kind, partial(execute, kind=kind))
