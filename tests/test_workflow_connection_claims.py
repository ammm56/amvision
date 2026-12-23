"""两次请求都已核对设备空闲，但都尚未进入驱动时，第二个必须被拒绝。"""
from types import SimpleNamespace

import pytest

from backend.service.application.errors import WorkflowRuntimeBusyError
from backend.service.application.workflows.project_runtime.runtime import ProjectRuntime


def test_reserve_until_io_even_before_device_started(tmp_path):
    """按连接代次互斥，同组多操作一次获取，排队节点仍由驱动处理。"""
    runtime = ProjectRuntime(SimpleNamespace(dataset_storage=tmp_path))
    keys = {"plc": "x", "other": "y"}
    def status():
        return {k: {"connection_id": v, "available": True, "busy": False, "wait_ms": 0} for k, v in keys.items()} | {
            "wait": {"connection_id": "x", "available": True, "busy": False, "wait_ms": 20}
        }

    for worker in ("a", "b"):
        runtime._sessions[worker] = SimpleNamespace(status=status)
    runtime.reserve("a", "first", ["plc"])
    assert runtime.status("b")["plc"]["busy"]
    with pytest.raises(WorkflowRuntimeBusyError):
        runtime.reserve("b", "second", ["other", "plc"])
    assert not runtime.status("b")["other"]["busy"]
    runtime.reserve("b", "wait", ["wait"])
    runtime.release("wait")
    keys["plc"] = "new"
    runtime.reserve("b", "third", ["plc"])
    runtime.release("first")
    assert runtime.status("a")["plc"]["busy"]
    runtime.release("third")
    assert not runtime.status("a")["plc"]["busy"]
