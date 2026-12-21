"""同一个 Broker 上比较既有转发与本地直达的父端清理，排除相机、原图和预览成本。"""

import argparse
import json
import tempfile
from contextlib import ExitStack
from itertools import count
from pathlib import Path
from time import perf_counter_ns

import psutil

from backend.service.application.workflows.worker.manager import (
    WorkflowRuntimeWorkerManager,
)
from tests.node_pack_camera_cadence import PERIOD, _drive, _ms
from tests.node_pack_camera_controlled import BASE, _sample, _usage
from tests.node_pack_soak import _start_now
from tests.test_local_buffer_broker_phase1 import _supervisor


def _window(manager, processes, group):
    """group 标识独立窗口，复现输出已转移后对 Run 名下剩余资源的空扫描。"""
    serial = count()

    def cleanup():
        """模拟每个 Run 唯一标识，通道失败须向上报告。"""
        owner = f"probe-{group}-{next(serial)}"
        return manager.cleanup_workflow_run_local_buffer_owner(owner, require_complete=True)

    before = _sample(processes)
    start = perf_counter_ns() + PERIOD
    tasks = [_start_now(_drive, 25, start, cleanup) for _ in range(4)]
    groups = [task.result() for task in tasks]
    usage = _usage(before, _sample(processes))
    calls = [call for group in groups for call in group[0]]
    if any(call.error or call.summary != 0 for call in calls):
        raise RuntimeError("清理失败或释放了意外的资源")
    return {
        **usage,
        "sent": len(calls),
        "busy": sum(row[1] for row in groups),
        "expired": sum(row[2] for row in groups),
        "ms": _ms(c.done - c.sent for c in calls),
        "from_plan_ms": _ms(c.done - c.due for c in calls),
        "calls": [(c.due, c.sent, c.done) for c in calls],
    }


def measure(root, *, compare_direct=False):
    """root 为独立临时目录，两个管理器先各完成一次不计入窗口的预热。"""
    rows = []
    with ExitStack() as scope:
        supervisor = _supervisor(root)
        supervisor.start()
        scope.callback(supervisor.stop)
        processes = [psutil.Process(), psutil.Process(supervisor.get_status()["process_id"])]
        managers = {}
        for optimized in (False, True):
            manager = object.__new__(WorkflowRuntimeWorkerManager)
            manager.local_buffer_broker_event_channel_provider = supervisor.get_event_channel
            if optimized or compare_direct:
                manager._cleanup_client_provider = supervisor.create_client
            managers[optimized] = manager
            scope.callback(manager._close_cleanup_local_buffer_client)
            if manager._get_cleanup_local_buffer_client() is None:
                raise RuntimeError("缺少 Broker 清理通道")
            if compare_direct and not optimized:
                # 已建立直达通道，仅复用这一条响应路由；发生错误时仍由 require_complete 报错。
                manager._cleanup_client_provider = None
            manager.cleanup_workflow_run_local_buffer_owner("probe-warm", require_complete=True)
        for group, optimized in enumerate((False, True, True, False)):
            row = _window(managers[optimized], processes, group)
            direct = optimized or compare_direct
            rows.append({"direct": direct, "independent_routes": optimized, **row})
            print(direct, optimized, row["sent"], row["ms"], row["other_pct"], flush=True)
        if supervisor.get_status()["active_lease_count"]:
            raise RuntimeError("存在残留租约")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare-direct", action="store_true", help="对照共享与独立直达响应路由")
    args = parser.parse_args()
    (BASE / ".tmp").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE / ".tmp", prefix="cleanup-") as temp:
        data = measure(Path(temp), compare_direct=args.compare_direct)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
