"""独立 inference daemon 命令行入口。"""

from __future__ import annotations

import argparse
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING
from backend.bootstrap.service_takeover import ServiceStopListener, ServiceTakeoverError
from backend.bootstrap.core import startup_phase
from backend.service.infrastructure.ipc.local_message.paths import build_inference_mailbox_paths

from backend.inference_daemon.local_buffer_dependency import (
    LocalBufferDependencyProbe,
)
from backend.service.infrastructure.ipc.inference_mailbox import InferenceLocalMmapClient
from backend.service.infrastructure.ipc.mmap_primitives import MmapOwnerLockBusyError

if TYPE_CHECKING:
    from backend.inference_daemon.runtime import InferenceDaemonRuntime
    from backend.service.settings import BackendServiceSettings


def get_backend_service_settings() -> BackendServiceSettings:
    """仅由守护进程读取配置，Windows spawn 子进程不重复装配服务依赖。"""
    from backend.service.settings import get_backend_service_settings as load_settings

    return load_settings()


def build_inference_daemon_runtime(settings: BackendServiceSettings) -> InferenceDaemonRuntime:
    """探针和参数解析完成后按需导入执行器。"""

    from backend.inference_daemon.runtime import build_inference_daemon_runtime as build_runtime

    return build_runtime(settings)


def build_argument_parser() -> argparse.ArgumentParser:
    """构建 inference daemon 参数解析器。"""

    parser = argparse.ArgumentParser(description="amvision inference daemon")
    parser.add_argument(
        "--check",
        action="store_true",
        help="只构建并校验配置与数据库，不进入常驻循环",
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="探测 mmap 推理热路径，不启动新 daemon",
    )
    parser.add_argument(
        "--probe-local-buffer",
        action="store_true",
        help="只探测 backend 主 LocalBuffer owner 与 layout",
    )
    return parser


def probe_inference_mailbox(
    settings: BackendServiceSettings,
    *,
    buffers_root: str | Path,
    timeout_seconds: float = 5.0,
    fail_on_clock_skew: bool = False,
    on_initial_progress: Callable[[int, int], None] | None = None,
) -> str | None:
    """探测完整就绪状态。可选回调仅报告首轮已就绪数和目标数，不能替代 ready。"""

    if not settings.inference_daemon.mmap_mailbox.enabled:
        return "mmap v1 热路径未启用"
    client = InferenceLocalMmapClient(
        buffers_root=buffers_root,
        service_id=settings.inference_daemon.service_id,
        request_timeout_seconds=timeout_seconds,
    )
    try:
        response = client.request({"action": "ping"})
    except Exception as error:  # noqa: BLE001 - 探针统一返回可诊断的失败原因
        return str(error) or type(error).__name__
    finally:
        client.close()
    result = response.get("result")
    if response.get("ok") is not True or not isinstance(result, dict):
        return "mmap 控制队列返回错误或响应格式无效"
    if result.get("ready") is True:
        return None
    if result.get("control_ready") is not True:
        return "推理服务控制线程未就绪"
    buffer = result.get("local_buffer")
    if isinstance(buffer, dict) and buffer.get("ready") is not True:
        return f"主 LocalBuffer 未就绪：{buffer.get('error') or '等待依赖检查'}"
    clock_error = result.get("lease_clock_error")
    if isinstance(clock_error, str) and clock_error:
        if fail_on_clock_skew:
            raise RuntimeError(f"inference-daemon 启动受阻：{clock_error}")
        return clock_error
    completed = result.get("reconcile_ready_count")
    total = result.get("desired_running_count")
    if (
        on_initial_progress is not None
        and result.get("initial_reconcile_completed") is False
        and type(completed) is int and type(total) is int
        and 0 < completed <= total
    ):
        on_initial_progress(completed, total)
    return (
        f"部署恢复未就绪，目标 {result.get('desired_running_count', 0)}，"
        f"已就绪 {result.get('reconcile_ready_count', 0)}，"
        f"失败 {result.get('reconcile_failure_count', 0)}，"
        f"待就绪 {result.get('reconcile_not_ready_count', 0)}，"
        f"首轮完成={result.get('initial_reconcile_completed')}，"
        f"预热中={result.get('recovery_in_progress')}"
    )


def main(argv: list[str] | None = None) -> int:
    """启动 daemon 并等待终止信号。"""

    args = build_argument_parser().parse_args(argv)
    settings = get_backend_service_settings()
    if args.probe_local_buffer:
        snapshot = LocalBufferDependencyProbe(
            buffers_root=settings.local_memory.root_dir,
            broker_settings=settings.local_buffer_broker,
        ).snapshot()
        if snapshot.get("ready") is True:
            return 0
        print(
            "inference-daemon LocalBuffer probe failed: "
            f"{snapshot.get('error') or 'unknown'}",
            file=sys.stderr,
        )
        return 1
    if args.probe:
        error = probe_inference_mailbox(
            settings, buffers_root=settings.local_memory.root_dir,
        )
        if error is None:
            return 0
        print(f"inference-daemon mmap probe failed: {error}", file=sys.stderr)
        return 1

    with startup_phase("inference-daemon.initialize"):
        runtime = build_inference_daemon_runtime(settings)
    if args.check:
        runtime.session_factory.engine.dispose()
        return 0

    stop_event = Event()

    def request_stop(_signum: int, _frame: object) -> None:
        """把操作系统终止信号转换为进程内停止事件。"""

        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    if hasattr(signal, "SIGBREAK"):
        # Windows full 启动器使用 CTRL_BREAK_EVENT 请求受管进程优雅退出。
        signal.signal(signal.SIGBREAK, request_stop)
    try:
        with startup_phase("inference-daemon.runtime"):
            runtime.start()
    except (MmapOwnerLockBusyError, ServiceTakeoverError) as error:
        print(
            f"inference-daemon 启动失败：{error}。"
            "同一 buffers 目录只允许一个 daemon，自动接替未完成；"
            "可执行 python -m backend.inference_daemon.main --probe 检查现有服务。"
            "请核对占用者身份或其 full 启动器，不要删除正在使用的锁或 mmap 文件。",
            file=sys.stderr,
        )
        return 1
    paths = build_inference_mailbox_paths(buffers_root=settings.local_memory.root_dir)
    try:
        with ServiceStopListener(paths.owner_lock_path, stop_event.set):
            print("inference-daemon ready", flush=True)
            while not stop_event.wait(1.0):
                if not runtime.control_dispatcher.is_running:
                    return 1
                if (
                    runtime.local_mmap_server is not None
                    and not runtime.local_mmap_server.is_running
                ):
                    return 1
    finally:
        runtime.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
