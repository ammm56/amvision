"""在真实子进程退出边界核对未决拍摄。只使用模拟 MVS，永不连接现场相机。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.nodes.runtime_support import ExecutionImageRegistry
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.runtime.resource_scope import (
    get_or_create_workflow_resource_scope,
)
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from tests.hikrobot_mvs_camera import FakeCamera
from tests.hikrobot_mvs_package import Handlers, MvsSdk
from tests.test_hikrobot_mvs_nodes import DEFINITIONS
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 复用节点装配
from tests.test_hikrobot_mvs_runtime import RUNTIME, context, shot
from tests.test_hikrobot_mvs_runtime import worker as worker  # noqa: PLC0414 - 复用正式上下文


def _exit_after_trigger(root: Path) -> None:
    """模拟 SDK 已接收命令而进程未获得返回值，不执行任何 finally 或关闭回调。"""
    os.environ["AMVAR_MVS_STATE_DIR"] = str(root)

    class CrashCamera(FakeCamera):
        """只在厂商触发命令执行后中断，测试主管、相机和系统锁的进程边界。"""

        def MV_CC_IsDeviceConnected(self):
            """让受管物理会话完成连通性检查。"""
            return True

        def MV_CC_SetCommandValue(self, command):
            """记录实际命令次数后立即结束整个子进程。"""
            super().MV_CC_SetCommandValue(command)
            with (root / "issued").open("x", encoding="utf-8") as stream:
                stream.write(command)
            os._exit(91)

    camera = CrashCamera()
    handler = Handlers(lambda: MvsSdk(camera.binding))
    meta = {
        "workflow_run_id": "crash-run",
        "execution_image_registry": ExecutionImageRegistry(),
    }
    scope = get_or_create_workflow_resource_scope(meta)
    runtime = context("interrupted-worker")
    try:
        handler(
            WorkflowNodeExecutionRequest(
                node_id="capture-frame",
                node_definition=DEFINITIONS["capture-frame"],
                parameters=RUNTIME,
                input_values={},
                execution_metadata=meta,
                runtime_context=runtime,
            )
        )
    finally:
        scope.close()
        runtime.close()


def test_worker_restart_cannot_replay_ambiguous_capture(rig, worker, tmp_path):
    """原进程锁已解除时，新 Worker 仍须拒绝拍摄，完整保留证据。"""
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "tests.test_hikrobot_mvs_guard_crash",
            str(tmp_path),
        ],
        cwd=Path(__file__).resolve().parents[1],
        timeout=60,
        check=False,
    )
    assert child.returncode == 91
    assert (tmp_path / "issued").read_text(encoding="utf-8") == "TriggerSoftware"
    (pending,) = tmp_path.glob("*.pending")
    original = pending.read_bytes()
    record = json.loads(original)
    assert record["capture_id"] and record["generation"]
    with pytest.raises(ServiceConfigurationError, match="未决"):
        shot(rig, worker)
    assert not rig.fake.shots and "trigger" not in rig.fake.events
    assert pending.read_bytes() == original


if __name__ == "__main__":
    _exit_after_trigger(Path(sys.argv[1]))
