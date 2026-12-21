"""四路 mmap 压测的管理负载，独立工作台通过真实 HTTP 查询同一项目。"""

import gc
import os
from contextlib import contextmanager
from threading import Event, Thread
from time import perf_counter

import httpx
import psutil

from tests.api_test_support import build_test_headers


@contextmanager
def workbench_load(app, processes):
    """为已启用生产 app 启动管理进程，在 processes 中独立计量其 CPU。

    生产调用仍直达 Mailbox。管理查询在本机独立线程中同步发起，发生错误
    立即终止该负载并报告失败。统计结果不含访问令牌和响应内容。
    """
    from backend.service.api.split_host import start_workbench

    with (
        start_workbench(app, owner_socket=None, port=0) as address,
        httpx.Client(
            base_url=address, trust_env=False, timeout=5.0,
            headers=build_test_headers(scopes="tasks:read"),
        ) as client,
    ):
        status = client.get("/api/v1/system/liveness").raise_for_status().json()
        pid = int(status["pid"])
        if pid in {p.pid for p in processes}:
            raise RuntimeError("工作台没有使用独立进程")
        management = psutil.Process(pid)
        processes.append(management)
        report = {
            "production_pid": os.getpid(), "management_pid": pid,
            "frozen_objects": gc.get_freeze_count(), "completed": 0, "max_ms": 0,
        }
        stop = Event()
        errors = []

        def query():
            """仅执行只读任务列表，校验状态和分页头。"""
            started = perf_counter()
            response = client.get("/api/v1/tasks", params={"project_id": "project-1"})
            response.raise_for_status()
            if not isinstance(response.json(), list) or "x-total-count" not in response.headers:
                raise RuntimeError("管理查询未返回任务列表")
            report["completed"] += 1
            report["max_ms"] = max(report["max_ms"], (perf_counter() - started) * 1000)

        def read():
            """管理负载只允许一个在途查询，失败后退出。"""
            try:
                while not stop.wait(0.05):
                    query()
            except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                errors.append(exc)

        query()
        thread = Thread(target=read, name="workbench-list-tasks")
        thread.start()
        try:
            yield report
        finally:
            stop.set()
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("管理查询未停止")
        if errors:
            raise errors[0]
        if not management.is_running():
            raise RuntimeError("工作台在测试结束前异常退出")
    if management.is_running():
        raise RuntimeError("工作台未确认退出")
