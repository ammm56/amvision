"""Modbus TCP 常驻连接和静态授权测点，不从业务输入选择站号或地址。"""

from __future__ import annotations

from ipaddress import ip_address
from math import isfinite
from time import monotonic

from amvar_node_sdk.devices import (
    DeviceFault, DeviceInputError, DeviceOutcomeUnknown, DeviceProvider, DeviceReading,
)
from .modbus import (
    modbus_resource,
    ModbusTcpDeviceError, ModbusTcpError, ModbusTcpWriteUnconfirmed, ProjectModbusTcpClient,
)
from amvar_node_sdk.values import build_value_payload, plain_json

DRIVER = "modbus-tcp"
READ = "custom.plc.modbus.read-point"
WRITE = "custom.plc.modbus.write-point"


def _identity(config):
    """项目共用连接按远端 IP 和端口独占，站号属于逻辑通道。"""
    host = config.get("host")
    if not isinstance(host, str) or set(config) - {"host", "port", "timeout_seconds", "retries"}:
        raise DeviceInputError("请提供 PLC 的固定 IP 和受支持的连接参数")
    try:
        address = ip_address("127.0.0.1" if host.lower() == "localhost" else host)
    except ValueError:
        raise DeviceInputError("常驻 PLC 地址需要使用固定 IP") from None
    if address.is_unspecified or address.is_multicast or "%" in host:
        raise DeviceInputError("常驻 PLC 地址必须是单个设备地址")
    address = getattr(address, "ipv4_mapped", None) or address
    port = config.get("port", 502)
    timeout = config.get("timeout_seconds", 3)
    retries = config.get("retries", 1)
    if (
        type(port) is not int or not 1 <= port <= 65535
        or type(timeout) not in (float, int) or not isfinite(timeout) or not 0 < timeout <= 60
        or type(retries) is not int or not 0 <= retries <= 5
    ):
        raise DeviceInputError("PLC 端口、通信时限或读取重试次数无效")
    return modbus_resource(str(address), port)


def _point(params, action):
    """参数按零基地址定义，布尔量和寄存器分别核对读写范围。"""
    area = params.get("area", "holding_register")
    unit = params.get("unit_id", 1)
    address = params.get("address")
    count = params.get("count", 1)
    if (
        set(params) - {"area", "unit_id", "address", "count"}
        or type(unit) is not int or not 1 <= unit <= 255
        or area not in ("coil", "discrete_input", "input_register", "holding_register")
        or action not in ("read", "write")
        or type(address) is not int or type(count) is not int
        or not 0 <= address < address + count <= 65536
    ):
        raise DeviceInputError("PLC 区域、站号、地址或长度无效")
    if action == "write":
        if area not in ("coil", "holding_register") or count > (1 if area == "coil" else 123):
            raise DeviceInputError("PLC 目标不可写或长度超出协议限制")
    elif count > (2000 if area in ("coil", "discrete_input") else 125):
        raise DeviceInputError("PLC 读取长度超出协议限制")
    return f"{unit}:{area}", address, count


def _connect(config, watch):
    """不做隐式业务读取或写入。"""
    _identity(config)
    host = config["host"]
    client = ProjectModbusTcpClient(
        "127.0.0.1" if host.lower() == "localhost" else host, port=config.get("port", 502),
        timeout=config.get("timeout_seconds", 3), retries=config.get("retries", 1),
    )
    try:
        with watch.operation("modbus.connect", config.get("timeout_seconds", 3)):
            client.connect()
    except ModbusTcpError as exc:
        raise DeviceFault("无法连接 PLC") from exc
    return client


def _execute(client, action, params, value, remaining):
    """同一连接按事务编号校验，写入必须收到地址和内容相符的回执。"""
    _, address, count = _point(params, action)
    unit = params.get("unit_id", 1)
    area = params.get("area", "holding_register")
    client.set_deadline(monotonic() + remaining)
    try:
        if action == "read":
            read = {
                "coil": client.read_coils,
                "discrete_input": client.read_discrete_inputs,
                "holding_register": client.read_holding_registers,
                "input_register": client.read_input_registers,
            }[area]
            result = read(address, count=count, device_id=unit)
            data = result.bits if area in ("coil", "discrete_input") else result.registers
        else:
            data = value if isinstance(value, list) else [value]
            if len(data) != count:
                raise DeviceInputError("PLC 写入数量与通道不匹配")
            if area == "coil":
                if type(data[0]) is not bool:
                    raise DeviceInputError("线圈仅允许写入布尔值")
                result = client.write_single_coil(address, data[0], device_id=unit)
            else:
                if not all(type(v) is int and 0 <= v <= 65535 for v in data):
                    raise DeviceInputError("寄存器值必须为 0 至 65535 的整数")
                if count == 1:
                    result = client.write_single_register(address, data[0], device_id=unit)
                else:
                    result = client.write_multiple_registers(address, data, device_id=unit)
        return DeviceReading({
            "value": data[0] if count == 1 else data, "transaction_id": result.transaction_id,
            "function_code": result.function_code, "unit_id": unit, "address": address,
            "count": count, "area": area, "confirmed": True, "retries": result.retries,
        })
    except ModbusTcpWriteUnconfirmed as exc:
        raise DeviceOutcomeUnknown("PLC 回写结果未知，请核对设备状态", details={"transaction_id": exc.transaction_id}) from exc
    except ModbusTcpDeviceError as exc:
        raise DeviceFault("PLC 拒绝请求") from exc
    except ModbusTcpError as exc:
        raise DeviceFault("PLC 通信失败") from exc
    finally:
        client.set_deadline(None)


PROVIDER = DeviceProvider(
    _identity, _point, _connect, _execute, ProjectModbusTcpClient.close, ProjectModbusTcpClient.check_connected
)


def operate(request):
    """动作、目标和时限均由宿主按冻结配置提供。"""
    if request.device_action is None:
        raise DeviceInputError("需要已启动的设备连接")
    value = None
    if request.definition.node_type_id == WRITE:
        value = plain_json(request.inputs["value"]["value"])
    return {"result": build_value_payload(request.device_action(value).value)}
