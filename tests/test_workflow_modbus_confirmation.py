"""PLC 的重试、错误回显与多信号部分完成边界。"""

from contextlib import closing

import pytest

from amvar_node_sdk.modbus_tcp import (
    ModbusTcpDeviceError,
    ModbusTcpWriteUnconfirmed,
    ProjectModbusTcpClient,
)
from custom_nodes.plc_nodes.protocols.modbus_tcp.backend.nodes import write_result_signals
from custom_nodes.plc_nodes.protocols.modbus_tcp.backend.runtime.errors import DeviceError
from tests.sdk_invocation import invocation
from tests.workflow_device_simulation import simulated_plc


def _client(server):
    return ProjectModbusTcpClient(server.host, port=server.port, retries=2, timeout=1)


@pytest.mark.parametrize("fault", ["drop", "mismatch", "late"])
@pytest.mark.parametrize("code", [5, 6, 16])
def test_write_attempted_only_once(fault, code):
    """回执不可信时重连仅核对寄存器，不重发。"""
    with simulated_plc() as plc, closing(_client(plc)) as client:
        plc.faults[1] = fault
        with pytest.raises(ModbusTcpWriteUnconfirmed) as exc:
            if code == 5:
                client.write_single_coil(18, True, device_id=7)
            elif code == 6:
                client.write_single_register(18, 9, device_id=7)
            else:
                client.write_multiple_registers(18, [9, 11], device_id=7)
        assert exc.value.function_code == code
        assert exc.value.transaction_id == plc.calls[0][1]
        assert len(plc.calls) == 1
        assert plc.registers[7, 18] == (65280 if code == 5 else 9)
        client.read_holding_registers(18, count=2, device_id=7)
        assert [call[3] for call in plc.calls] == [code, 3]


def test_confirmed_rejection_and_read_retries():
    with simulated_plc() as plc, closing(_client(plc)) as client:
        plc.faults.update({1: "reject", 2: "drop"})
        with pytest.raises(ModbusTcpDeviceError):
            client.write_single_register(12, 10, device_id=1)
        result = client.read_holding_registers(18, count=2, device_id=7)
        assert result.retries == 1
        assert [call[3] for call in plc.calls] == [6, 3, 3]
        assert not plc.registers


def test_partial_signal_report_stops_after_lost_reply():
    """即使选择了遇错继续，也不能在结果不确定时发出后续完成信号。"""
    with simulated_plc() as plc:
        plc.faults[2] = "drop"
        request = invocation(
            node_id="signal",
            node_type_id=write_result_signals.NODE_TYPE_ID,
            parameters={
                "host": plc.host,
                "port": plc.port,
                "continue_on_error": True,
                "signal_mappings": [
                    {"signal_name": name, "source_scope": "literal", "literal_value": index,
                     "register_address": str(400001 + index), "data_type": "uint16"}
                    for index, name in enumerate(["code", "count", "done"])
                ],
            },
            inputs={"result": {"format_id": "amvision.result-record.v1", "state": "ok", "passed": True}},
        )
        with pytest.raises(DeviceError) as exc:
            write_result_signals.handle_node(request)
        assert exc.value.details["confirmed_signals"] == ["code"]
        assert exc.value.details["unknown_signal"] == "count"
        assert exc.value.details["pending_signals"] == ["done"]
        assert [call[4] for call in plc.calls] == [0, 1]
