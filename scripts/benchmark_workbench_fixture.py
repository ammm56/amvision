"""用隔离的本机数据目录和预构建前端启动性能测试服务。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event, Thread
from urllib.error import URLError
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]


def install_navigation_probe(fixtures: Path) -> None:
    """仅改写隔离构建入口，记录正常浏览器点击到绘制的耗时。"""
    frontend = fixtures / "frontend"
    index = frontend / "index.html"
    source = index.read_text(encoding="utf-8")
    if 'name="amvision-benchmark"' in source:
        raise ValueError("夹具已安装导航探针，请使用新构建")
    shutil.copyfile(ROOT / "frontend/web-ui/e2e/navigation-probe.js", frontend / "navigation-probe.js")
    shutil.copyfile(ROOT / "frontend/web-ui/e2e/graph-performance-probe.js", frontend / "graph-performance-probe.js")
    index.write_text(source.replace("<head>", '<head><meta name="amvision-benchmark" content="navigation"><script src="/navigation-probe.js"></script><script src="/graph-performance-probe.js"></script>', 1), encoding="utf-8")


def run_api(port: int) -> None:
    """独立 API 使用停止文件正常退出，回收 Broker 与后台线程。"""
    import uvicorn

    server = uvicorn.Server(uvicorn.Config("backend.service.api.app:app", host="127.0.0.1", port=port, access_log=False))
    done = Event()

    def wait_for_stop() -> None:
        """测试结束时由父任务创建停止文件，不影响其他服务。"""
        while not done.wait(0.1):
            if Path("stop").is_file():
                server.should_exit = True
                return

    watcher = Thread(target=wait_for_stop, name="benchmark-stop")
    watcher.start()
    try:
        server.run()
    finally:
        done.set()
        watcher.join()


def seed_deployments(fixtures: Path, *, count: int = 25, recover: bool = False) -> None:
    """生成一份可复制的 SQLite 和 ObjectStore 测试数据，不访问已有项目。"""
    sys.path.insert(0, str(ROOT))
    import torch

    from backend.service.application.deployments.detection_deployment_service import (
        DetectionDeploymentInstanceCreateRequest,
        SqlAlchemyDetectionDeploymentService,
    )
    from backend.service.infrastructure.db.schema import initialize_database_schema
    from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
    from backend.service.application.runtime.deployment.deployment_runtime_state_service import DeploymentRuntimeStateService
    from tests.integration.test_yolov8_detection_runtime_backend_smoke import (
        _build_runtime_target_from_conversion,
        _build_test_image_bytes,
        _create_dataset_storage,
        _INPUT_SIZE,
        _seed_model_version,
    )

    data = fixtures / "data"
    data.mkdir(parents=True)
    factory = SessionFactory(DatabaseSettings(url=f"sqlite:///{(data / 'amvision.db').as_posix()}"))
    storage = _create_dataset_storage(data / "files")
    try:
        initialize_database_schema(factory)
        torch.manual_seed(0)
        torch.set_num_threads(1)
        version_id = _seed_model_version(session_factory=factory, dataset_storage=storage)
        target = _build_runtime_target_from_conversion(
            session_factory=factory, dataset_storage=storage, model_version_id=version_id,
            target_format="openvino-ir", runtime_backend="openvino",
        )
        deployments = SqlAlchemyDetectionDeploymentService(session_factory=factory, dataset_storage=storage)
        ids = [
            deployments.create_deployment_instance(
                DetectionDeploymentInstanceCreateRequest(
                    project_id="project-1", model_build_id=target.model_build_id,
                    model_type="yolov8",
                    runtime_backend="openvino", device_name="cpu", runtime_precision=target.runtime_precision,
                    display_name=f"Benchmark deployment {index:02d}",
                ),
                created_by=None,
            ).deployment_instance_id
            for index in range(1, count + 1)
        ]
        if recover:
            states = DeploymentRuntimeStateService(session_factory=factory)
            for deployment_id in ids:
                for mode in ("sync", "async"):
                    states.set_desired_state(deployment_instance_id=deployment_id, runtime_mode=mode, desired_state="running")
        (fixtures / "deployment-ids.json").write_text(json.dumps(ids), encoding="utf-8")
        (fixtures / "input.png").write_bytes(_build_test_image_bytes(_INPUT_SIZE))
    finally:
        factory.engine.dispose()


def run_with_daemon(port: int) -> None:
    """待 API 初始化 Broker 后启动推理守护进程，退出时收回子进程。"""
    import uvicorn

    server = uvicorn.Server(uvicorn.Config("backend.service.api.app:app", host="127.0.0.1", port=port, access_log=False))
    stop = Event()
    failed: list[Exception] = []

    def supervise_daemon() -> None:
        try:
            for _ in range(240):
                if stop.wait(0.25):
                    return
                try:
                    with urlopen(f"http://127.0.0.1:{port}/runtime-config.json", timeout=1):
                        break
                except (URLError, TimeoutError):
                    continue
            else:
                raise RuntimeError("测试 API 未能启动")
            with Path("daemon.log").open("wb") as log:
                daemon = subprocess.Popen(
                    [sys.executable, "-m", "backend.inference_daemon.main"],
                    stdout=log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    while not stop.wait(0.25):
                        if Path("stop").is_file():
                            server.should_exit = True
                            return
                        if daemon.poll() is not None:
                            raise RuntimeError("推理守护进程提前退出，详见 daemon.log")
                finally:
                    if daemon.poll() is None:
                        daemon.terminate()
                        daemon.wait(timeout=10)
        except Exception as error:
            failed.append(error)
            server.should_exit = True

    supervisor = Thread(target=supervise_daemon, name="benchmark-inference-daemon")
    supervisor.start()
    try:
        server.run()
    finally:
        stop.set()
        supervisor.join()
    if failed:
        raise failed[0]


def main() -> None:
    """校验路径与端口，创建最小测试配置并在回环地址启动服务。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path, help="仓库 .tmp/performance 下的测试目录")
    parser.add_argument("--source", type=Path, default=ROOT, help="待测后端源码根目录")
    parser.add_argument("--port", type=int, default=15600, help="隔离服务的回环端口")
    parser.add_argument("--navigation-probe", action="store_true", help="只在隔离生产构建中记录浏览器导航耗时")
    deployments = parser.add_mutually_exclusive_group()
    deployments.add_argument("--seed-deployments", action="store_true", help="生成 25 个部署和固定推理输入后退出")
    deployments.add_argument("--deployment-seed", type=Path, help="复制已生成的部署夹具并启动推理守护进程")
    parser.add_argument("--deployment-count", type=int, default=25)
    parser.add_argument("--recover-deployments", action="store_true", help="将测试部署的同步和异步通道设置为启动时恢复")
    args = parser.parse_args()
    fixtures = args.fixtures.resolve()
    source = args.source.resolve()
    if not fixtures.is_relative_to(ROOT / ".tmp" / "performance"):
        parser.error("fixtures 必须位于仓库 .tmp/performance 下")
    if args.seed_deployments:
        if fixtures.exists() or not 1 <= args.deployment_count <= 25:
            parser.error("种子目录必须不存在，部署数量范围为 1–25")
        seed_deployments(fixtures, count=args.deployment_count, recover=args.recover_deployments)
        return
    if not 1024 < args.port < 65536 or args.port in (5600, 5601, 6601):
        parser.error("请使用独立的非默认端口")
    if not (fixtures / "frontend" / "index.html").is_file():
        parser.error("请将 Vite 生产构建输出到 fixtures/frontend")
    if (fixtures / "config" / "backend-service.local.json").exists():
        parser.error("测试目录不能有 backend-service.local.json")
    if args.deployment_seed:
        seed = args.deployment_seed.resolve()
        if not seed.is_relative_to(ROOT / ".tmp" / "performance") or not (seed / "deployment-ids.json").is_file():
            parser.error("deployment-seed 必须是独立生成的性能测试夹具")
        shutil.copytree(seed / "data", fixtures / "data")
        for name in ("deployment-ids.json", "input.png"):
            shutil.copyfile(seed / name, fixtures / name)

    defaults = json.loads((source / "config" / "backend-service.json").read_text(encoding="utf-8"))
    config = {
        "zeromq_trigger": defaults["zeromq_trigger"],
        "local_buffer_broker": {
            "enabled": True,
            "takeover_existing_process": False,
            "arena_size_bytes": 64 * 1024 * 1024,
            "max_allocation_bytes": 16 * 1024 * 1024,
        },
        "inference_daemon": {"runtime_owner": "daemon"},
        "projects": {"items": [{"project_id": "project-1", "display_name": "Benchmark"}]},
    }
    if args.navigation_probe:
        config["custom_nodes"] = {"root_dir": str(source / "custom_nodes")}
        install_navigation_probe(fixtures)
    if args.deployment_seed:
        service_id = f"workbench-benchmark-{args.port}"
        config["inference_daemon"]["service_id"] = service_id
        config["async_inference_gateway"] = {"service_id": service_id}
        config["deployment_runtime_reconciler"] = {"enabled": False}
    config_file = fixtures / "config" / "backend-service.json"
    config_file.parent.mkdir(exist_ok=True)
    if config_file.exists() and json.loads(config_file.read_text(encoding="utf-8")) != config:
        parser.error("测试目录已有其他配置，请使用新的 fixtures 目录")
    config_file.write_text(json.dumps(config, indent=2), encoding="utf-8")

    # 只清理当前测试进程的覆盖配置，子进程继承测试目录与源码路径。
    for name in tuple(os.environ):
        if name.startswith("AMVISION_"):
            del os.environ[name]
    os.environ["PYTHONPATH"] = str(source)
    os.chdir(fixtures)
    sys.path.insert(0, str(source))

    if args.deployment_seed:
        run_with_daemon(args.port)
        return

    run_api(args.port)


if __name__ == "__main__":
    main()
