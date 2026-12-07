"""隔离整栈的持续推理、异步任务及状态查询负载，不连接现场服务。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from pathlib import Path
import time

import httpx
import psutil

from benchmark_model_recovery import checked, validate_result


def distribution(values: list[float]) -> dict:
    """采用 nearest-rank 分位数，保留样本量，不对少量样本外推尾延迟。"""
    ordered = sorted(values)
    if not ordered:
        return {"count": 0}
    return {"count": len(ordered), **{f"p{p}": ordered[math.ceil(len(ordered) * p / 100) - 1] for p in (50, 95, 99)}, "max": ordered[-1]}


def result_identity(payload: dict, deployment_id: str) -> str:
    """验证模型输出并核对固定输入的业务结果，不包含时间或请求 ID。"""
    validate_result(payload, deployment_id)
    fields = ("model_version_id", "model_build_id", "image_width", "image_height", "labels", "detections")
    return hashlib.sha256(json.dumps({key: payload[key] for key in fields}, sort_keys=True).encode()).hexdigest()


def worker_health(directory: Path) -> dict:
    """读取当前测试 Topology 的心跳；检查六类 Worker 均存活且仍在更新。"""
    root = directory / "data/runtime/backend-workers"
    active = json.loads((root / "active.json").read_text(encoding="utf-8"))
    profiles = root / "topologies" / active["topology_epoch_id"] / "profiles"
    output = {}
    for path in profiles.glob("*.json"):
        state = json.loads(path.read_text(encoding="utf-8"))
        output[path.stem] = {"status": state["status"], "file_age_seconds": round(time.time() - path.stat().st_mtime, 3)}
    assert len(output) == 6 and all(v["status"] == "running" and v["file_age_seconds"] < 15 for v in output.values()), output
    return output


def process_label(command: list[str]) -> str:
    """仅输出入口模块或启动文件名，避免记录参数中的凭据和本地路径。"""
    if "-m" in command:
        index = command.index("-m") + 1
        if index < len(command) and command[index].startswith("backend."):
            return command[index]
        if index < len(command) and command[index] == "uvicorn":
            return "backend-service:uvicorn"
    for arg in command:
        if arg.endswith(".py"):
            return Path(arg).name
    return "python-child"


def resource_sample(parent: psutil.Process, identities: dict | None = None) -> dict:
    """记录进程树总量与身份绑定的逐进程资源；RSS 可能重复计入共享页。"""
    identities = {} if identities is None else identities
    totals = {"rss_mib": 0., "cpu_seconds": 0., "handles": 0, "threads": 0, "processes": 0}
    rows = []
    for process in [parent, *parent.children(recursive=True)]:
        try:
            with process.oneshot():
                birth = process.create_time()
                identity = (process.pid, birth)
                if identity not in identities:
                    identities[identity] = {"parent_pid": process.ppid(), "entry": process_label(process.cmdline())}
                cpu = process.cpu_times()
                row = {"pid": process.pid, "birth": birth, **identities[identity],
                       "rss_mib": process.memory_info().rss / 1024**2,
                       "cpu_seconds": cpu.user + cpu.system,
                       "handles": process.num_handles() if hasattr(process, "num_handles") else process.num_fds(),
                       "threads": process.num_threads()}
                rows.append(row)
                for key in ("rss_mib", "cpu_seconds", "handles", "threads"):
                    totals[key] += row[key]
                totals["processes"] += 1
        except psutil.NoSuchProcess:
            continue
    totals["system_cpu_percent"] = psutil.cpu_percent()
    return {**{key: round(value, 3) for key, value in totals.items()}, "process_resources": rows}


async def probe_mixed_load(directory: Path, *, port: int, duration: float, parent: psutil.Process, async_client_interval_seconds: float = 0.) -> dict:
    """同一服务先测纯同步、再混合负载、最后复测恢复；任何失败保留证据。"""
    root = Path(__file__).resolve().parents[1] / ".tmp/performance"
    if not directory.resolve().is_relative_to(root) or port in {5600, 5601, 6601} or not 10 <= duration <= 900:
        raise ValueError("仅允许隔离目录与测试端口，持续时间范围 10–900 秒")
    if not 0 <= async_client_interval_seconds <= 5:
        raise ValueError("异步客户端提交间隔范围 0–5 秒")
    ids = json.loads((directory / "deployment-ids.json").read_text(encoding="utf-8"))
    if len(ids) != 1:
        raise ValueError("持续负载基准要求一个固定测试部署")
    deployment_id = ids[0]
    image = (directory / "input.png").read_bytes()
    form = {"model_type": "yolov8", "input_transport_mode": "storage", "save_result_image": "false", "return_preview_image_base64": "false", "score_threshold": "0.25", "extra_options": "{}"}
    base = f"/models/detection/deployment-instances/{deployment_id}"
    report = {"scope": "One CPU deployment; two synchronous clients, two async task clients, two deployment status clients and one system health client. Async deployment tasks do not exercise all six generic Worker task types.", "mixed_seconds": duration, "async_client_interval_seconds": async_client_interval_seconds, "phases": [], "errors": []}
    path = directory / "mixed-load.json"

    def save() -> None:
        """每个阶段及进度点落盘，不保存认证 token 或完整业务载荷。"""
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    psutil.cpu_percent()
    identities = {}
    # Windows 首次读取命令行较慢，先建立入口标签；后续仅新身份读取一次。
    await asyncio.to_thread(resource_sample, parent, identities)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}/api/v1", timeout=30, trust_env=False, limits=httpx.Limits(max_connections=16, max_keepalive_connections=16)) as client:
        login = checked(await client.post("/auth/login", json={"username": "amvar", "password": "123456"}))
        client.headers["Authorization"] = f"Bearer {login['access_token']}"
        reference = checked(await client.post(base + "/infer", data=form, files={"input_image": ("input.png", image, "image/png")}))
        expected = result_identity(reference, deployment_id)
        report["expected_result_sha256"] = expected

        async def infer() -> float:
            """执行一次同步请求，要求全部检测结果与参照一致。"""
            before = time.perf_counter()
            payload = checked(await client.post(base + "/infer", data=form, files={"input_image": ("input.png", image, "image/png")}))
            elapsed = (time.perf_counter() - before) * 1000
            assert result_identity(payload, deployment_id) == expected, "同步输出变化"
            assert not payload.get("preview_image_base64"), "关闭预览时不应返回图片"
            return elapsed

        async def task(phase: dict) -> float:
            """提交异步任务并读取持久化结果；保留提交与完成数量及轮询开销。"""
            before = time.perf_counter()
            submission = checked(await client.post("/models/detection/inference-tasks", data={**form, "project_id": "project-1", "deployment_instance_id": deployment_id}, files={"input_image": ("input.png", image, "image/png")}))
            phase["samples_ms"]["submit"].append(round((time.perf_counter() - before) * 1000, 3))
            phase["submitted_task_ids"].append(submission["task_id"])
            task_path = f"/models/detection/inference-tasks/{submission['task_id']}"
            while True:
                state = checked(await client.get(task_path))
                phase["task_poll_requests"] += 1
                if state["state"] == "succeeded":
                    break
                if state["state"] in {"failed", "cancelled", "timeout"}:
                    raise RuntimeError(f"异步任务状态: {state['state']}")
                if time.perf_counter() - before > 120:
                    raise TimeoutError("异步任务超过 120 秒")
                await asyncio.sleep(.1)
            result = checked(await client.get(task_path + "/result"))
            assert result["file_status"] == "ready"
            assert result_identity(result["payload"], deployment_id) == expected, "异步输出变化"
            phase["completed_task_ids"].append(submission["task_id"])
            return (time.perf_counter() - before) * 1000

        async def status(mode: str) -> float:
            """请求真实运行状态，不发送启动或预热指令。"""
            before = time.perf_counter()
            payload = checked(await client.get(base + f"/{mode}/status"))
            assert payload["process_state"] == "running", payload["process_state"]
            return (time.perf_counter() - before) * 1000

        async def health() -> float:
            """测量轻量服务健康响应。"""
            before = time.perf_counter()
            checked(await client.get("/system/health"))
            return (time.perf_counter() - before) * 1000

        try:
            for name, seconds in (("sync_before", min(30, duration)), ("mixed", duration), ("sync_after", min(30, duration)), ("cooldown", 10)):
                phase = {"name": name, "scheduled_seconds": seconds, "samples_ms": {key: [] for key in ("sync", "async", "submit", "status", "health")}, "submitted_task_ids": [], "completed_task_ids": [], "async_request_starts_seconds": [], "task_poll_requests": 0, "resources": [], "workers_before": worker_health(directory)}
                report["phases"].append(phase)
                started = time.perf_counter()
                deadline = started + seconds

                async def repeat(kind: str, operation, pause: float = 0.) -> None:
                    """闭环有限并发，阶段结束后等待在途请求完成。"""
                    while time.perf_counter() < deadline:
                        request_started = time.perf_counter()
                        if kind == "async":
                            phase["async_request_starts_seconds"].append(round(request_started - started, 6))
                        elapsed = await operation()
                        phase["samples_ms"][kind].append(round(elapsed, 3))
                        delay = pause
                        if kind == "async" and async_client_interval_seconds:
                            # 固定每个客户端的最短发起间隔，不因完成更快而额外增加提交。
                            delay = max(delay, request_started + async_client_interval_seconds - time.perf_counter())
                        if delay > 0:
                            await asyncio.sleep(delay)

                async def monitor() -> None:
                    """采样不发额外业务请求，并定期输出进度。"""
                    next_progress = 0.
                    while True:
                        elapsed = time.perf_counter() - started
                        # Windows 进程信息读取可能耗时较长，不阻塞发压客户端的事件循环。
                        sample_started = time.perf_counter()
                        resources = await asyncio.to_thread(resource_sample, parent, identities)
                        phase["resources"].append({"seconds": round(elapsed, 3), "sampling_ms": round((time.perf_counter() - sample_started) * 1000, 3), **resources})
                        if elapsed >= next_progress:
                            print(json.dumps({"event": "mixed_load", "phase": name, "seconds": round(elapsed, 1), "counts": {key: len(value) for key, value in phase["samples_ms"].items()}}), flush=True)
                            save()
                            next_progress += 20
                        if time.perf_counter() >= deadline:
                            break
                        await asyncio.sleep(min(5, max(0, deadline - time.perf_counter())))

                async with asyncio.TaskGroup() as group:
                    group.create_task(monitor())
                    if name != "cooldown":
                        for _ in range(2):
                            group.create_task(repeat("sync", infer))
                    if name == "mixed":
                        for _ in range(2):
                            group.create_task(repeat("async", lambda: task(phase)))
                        for mode in ("sync", "async"):
                            group.create_task(repeat("status", lambda mode=mode: status(mode), .2))
                        group.create_task(repeat("health", health, .2))
                phase["elapsed_seconds"] = round(time.perf_counter() - started, 3)
                phase["workers_after"] = worker_health(directory)
                assert len(phase["submitted_task_ids"]) == len(phase["completed_task_ids"]) == len(set(phase["completed_task_ids"])) and set(phase["submitted_task_ids"]) == set(phase["completed_task_ids"]), "异步任务未完成或重复"
                phase["summary_ms"] = {key: distribution(value) for key, value in phase["samples_ms"].items()}
                phase["throughput_per_second"] = {key: round(len(value) / phase["elapsed_seconds"], 3) for key, value in phase["samples_ms"].items()}
                save()
        except BaseException as error:
            report["errors"].append(repr(error))
            save()
            raise
    return report
