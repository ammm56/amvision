"""在隔离 API 生命周期内按固定请求数采集分配；不作为耗时基准。"""

from __future__ import annotations

from contextlib import asynccontextmanager
import gc
import json
import os
from pathlib import Path
from threading import Event, Thread
import time
import tracemalloc


def publish(path: Path, value: dict) -> None:
    """原子发布采样控制或结果，避免读取半写文件。"""
    temporary = path.with_suffix(".writing")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(path)


def install(application, directory: Path) -> None:
    """仅在实际进入 API lifespan 的进程启动探针，导入或 spawn 不启动。"""
    original = application.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        """保留正式启动与退出；探针线程随所属 API 关闭。"""
        async with original(app) as state:
            done = Event()
            directory.mkdir(parents=True, exist_ok=True)
            worker = Thread(target=watch, args=(directory, done), name="benchmark-api-allocation")
            worker.start()
            try:
                yield state
            finally:
                done.set()
                worker.join()
                if tracemalloc.is_tracing():
                    tracemalloc.stop()

    application.router.lifespan_context = lifespan


def capture(directory: Path, sequence: int) -> dict:
    """请求停止后执行 GC 并保存唯一 PID 快照，不记录业务载荷。"""
    import psutil

    gc.collect()
    snapshot = tracemalloc.take_snapshot()
    filename = f"api-{os.getpid()}-{sequence}.snapshot"
    snapshot.dump(str(directory / filename))
    sizes = snapshot.statistics("lineno")
    return {
        "pid": os.getpid(), "sequence": sequence, "snapshot": filename,
        "traced_bytes": sum(row.size for row in sizes),
        "tracer_bytes": tracemalloc.get_tracemalloc_memory(),
        "rss_mib": psutil.Process().memory_info().rss / 1024**2,
        "top_allocations": [{"file": row.traceback[0].filename, "line": row.traceback[0].lineno,
                             "size": row.size, "count": row.count} for row in sizes[:100]],
    }


def watch(directory: Path, done: Event) -> None:
    """处理单调递增控制号；快照由唯一 API 所有者写入。"""
    import psutil

    publish(directory / "owner.json", {"pid": os.getpid(), "birth": psutil.Process().create_time()})
    last = 0
    while not done.wait(.1):
        try:
            command = json.loads((directory / "command.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            continue
        sequence = command["sequence"]
        if sequence <= last:
            continue
        try:
            if command["action"] == "start":
                if tracemalloc.is_tracing():
                    raise RuntimeError("API 已在追踪分配")
                tracemalloc.start(1)
            elif command["action"] != "sample":
                raise ValueError("未知采样操作")
            result = capture(directory, sequence)
        except Exception as error:
            result = {"pid": os.getpid(), "sequence": sequence, "error": repr(error)}
        publish(directory / f"result-{sequence}.json", result)
        last = sequence


async def probe_api_allocations(directory: Path, *, port: int, parent) -> dict:
    """真实整栈固定批次请求，暖机后追踪，逐批验证结果并采样。"""
    import asyncio
    import httpx
    import psutil

    from benchmark_mixed_inference_load import result_identity, worker_health
    from benchmark_model_recovery import checked

    if port in {5600, 5601, 6601} or not (directory / "api-allocations").is_dir():
        raise ValueError("需要带探针的隔离整栈")
    output = directory / "api-allocations"
    owner = json.loads((output / "owner.json").read_text(encoding="utf-8"))
    owned = {p.pid: p for p in (parent, *parent.children(recursive=True))}
    process = owned.get(owner["pid"])
    if process is None or abs(process.create_time() - owner["birth"]) > .01:
        raise ValueError("探针不属于本次启动器")
    ids = json.loads((directory / "deployment-ids.json").read_text())
    if len(ids) != 1:
        raise ValueError("固定批次要求一个测试部署")
    deployment_id = ids[0]
    base = f"/models/detection/deployment-instances/{deployment_id}"
    image = (directory / "input.png").read_bytes()
    form = {"model_type": "yolov8", "input_transport_mode": "storage", "save_result_image": "false",
            "return_preview_image_base64": "false", "score_threshold": "0.25", "extra_options": "{}"}
    report = {"scope": "API-only allocation tracing in a real isolated full stack; not latency evidence",
              "owner": owner, "batches": [], "errors": []}

    async def sample(sequence: int) -> dict:
        """只向已核实的 API 发送文件控制，最多等待三十秒。"""
        publish(output / "command.json", {"sequence": sequence, "action": "start" if sequence == 1 else "sample"})
        started = time.monotonic()
        while time.monotonic() - started < 30:
            path = output / f"result-{sequence}.json"
            if path.exists():
                result = json.loads(path.read_text())
                assert result["pid"] == owner["pid"] and not result.get("error"), result
                return result
            if not psutil.pid_exists(owner["pid"]):
                raise RuntimeError("API 退出")
            await asyncio.sleep(.1)
        raise TimeoutError("API 分配采样超时")

    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}/api/v1", timeout=60, trust_env=False) as client:
        login = checked(await client.post("/auth/login", json={"username": "amvar", "password": "123456"}))
        client.headers["Authorization"] = f"Bearer {login['access_token']}"
        reference = checked(await client.post(base + "/infer", data=form, files={"input_image": ("input.png", image, "image/png")}))
        expected = result_identity(reference, deployment_id)
        report["expected_result_sha256"] = expected

        async def sync() -> None:
            """实际同步推理并检查结果摘要。"""
            value = checked(await client.post(base + "/infer", data=form, files={"input_image": ("input.png", image, "image/png")}))
            assert result_identity(value, deployment_id) == expected

        async def task() -> None:
            """实际异步提交、等待持久化结果并核对模型输出。"""
            value = checked(await client.post("/models/detection/inference-tasks", data={**form, "project_id": "project-1", "deployment_instance_id": deployment_id}, files={"input_image": ("input.png", image, "image/png")}))
            route = f"/models/detection/inference-tasks/{value['task_id']}"
            started = time.monotonic()
            while time.monotonic() - started < 120:
                state = checked(await client.get(route))
                if state["state"] == "succeeded":
                    result = checked(await client.get(route + "/result"))
                    assert result["file_status"] == "ready"
                    assert result_identity(result["payload"], deployment_id) == expected
                    return
                assert state["state"] not in {"failed", "cancelled", "timeout"}, state["state"]
                await asyncio.sleep(.1)
            raise TimeoutError("异步推理未完成")

        async def queries() -> None:
            """读取运行状态和健康，不启动其他实例。"""
            for mode in ("sync", "async"):
                state = checked(await client.get(base + f"/{mode}/status"))
                assert state["process_state"] == "running"
            checked(await client.get("/system/health"))

        try:
            for _ in range(8):
                await sync()
                await task()
                await queries()
            report["warmup"] = {"sync": 9, "async": 8, "status": 16, "health": 8}
            report["baseline"] = await sample(1)
            for batch in range(1, 4):
                for index in range(256):
                    await sync()
                    await queries()
                    if index % 4 == 0:
                        await task()
                    if index % 64 == 63:
                        print(json.dumps({"event": "api_allocations", "batch": batch, "sync_completed": index + 1}), flush=True)
                row = {"batch": batch, "counts": {"sync": 256, "async": 64, "status": 512, "health": 256},
                       "allocation": await sample(batch + 1), "workers": worker_health(directory)}
                report["batches"].append(row)
                publish(directory / "api-allocation-results.json", report)
        except BaseException as error:
            report["errors"].append(repr(error))
            raise
        finally:
            publish(directory / "api-allocation-results.json", report)
    return report
