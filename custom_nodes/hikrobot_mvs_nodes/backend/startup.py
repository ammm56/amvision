"""仅处理相机节点自身选择的预连接，短连接、按需连接及会话下游不参与。"""

from amvar_node_sdk.devices import DeviceInputError

from ..spec import PREFIX
from .connections import MAX_DEVICES


def startup_devices(nodes, validate) -> tuple[dict, ...]:
    """合并同序列号的设备约束。validate 使用正式节点的参数规则，预连接不接收动态输入。"""
    selected = {}
    for node in nodes:
        if "preconnect_on_start" not in node.parameters:
            continue
        key = node.node_type_id.removeprefix(PREFIX)
        if key not in ("open-device", "capture-frame"):
            continue
        p = validate(key, node.parameters)
        if not p["preconnect_on_start"]:
            continue
        serial = p.get("serial_number")
        if not serial or serial == "SET_CAMERA_SN":
            raise DeviceInputError(
                "启动预连接须填写实际相机序列号", details={"node_id": node.node_id}
            )
        selector = selected.setdefault(serial, {"serial_number": serial})
        for field, value in (
            ("expected_model", p.get("expected_model")),
            ("transport", p.get("transport")),
        ):
            if value is None or (field == "transport" and value == "all"):
                continue
            if selector.setdefault(field, value) != value:
                raise DeviceInputError(
                    "同一预连接相机的接口或型号冲突",
                    details={
                        "node_id": node.node_id,
                        "serial_number": serial,
                        "field": field,
                    },
                )
    if len(selected) > MAX_DEVICES:
        raise DeviceInputError("预连接相机数量超过单实例上限")
    return tuple(selected.values())
