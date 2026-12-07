"""隔离整栈启动后验证持久化模型恢复及首次 HTTP 推理，不发送启动或预热命令。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
import time

import httpx


def checked(response: httpx.Response) -> dict:
    """检查 HTTP 状态；响应中的登录凭据不写入测量结果。"""
    response.raise_for_status()
    return response.json()


def validate_result(result: dict, deployment_id: str) -> None:
    """确认真实模型返回对应部署、图片尺寸和结构完整的检测结果。"""
    assert result["deployment_instance_id"] == deployment_id
    assert result["image_width"] == result["image_height"] == 64
    assert result["detection_count"] == len(result["detections"])
    assert result["model_build_id"]


def probe_async_task(client: httpx.Client, *, deployment_id: str, form: dict, image: bytes) -> dict:
    """分开记录客户端提交、轮询和结果读取，以及服务端任务生命周期；不输出凭据。"""
    before = time.perf_counter()
    submission = checked(client.post("/models/detection/inference-tasks", data={**form, "project_id": "project-1", "deployment_instance_id": deployment_id}, files={"input_image": ("input.png", image, "image/png")}))
    submitted = time.perf_counter()
    task_url = f"/models/detection/inference-tasks/{submission['task_id']}"
    polls = []
    sleep_seconds = 0.0
    while True:
        poll_start = time.perf_counter()
        task = checked(client.get(task_url))
        polls.append({"state": task["state"], "http_ms": round((time.perf_counter() - poll_start) * 1000, 3)})
        if task["state"] == "succeeded":
            break
        if task["state"] in {"failed", "cancelled", "timeout"}:
            raise RuntimeError(f"异步推理失败: {task['state']}")
        if time.perf_counter() - before > 120:
            raise TimeoutError("异步推理超过 120 秒")
        sleep_start = time.perf_counter()
        time.sleep(.1)
        sleep_seconds += time.perf_counter() - sleep_start
    observed = time.perf_counter()
    payload = checked(client.get(task_url + "/result"))
    finished = time.perf_counter()
    assert payload["file_status"] == "ready"
    validate_result(payload["payload"], deployment_id)
    timestamps = {key: task.get(key) for key in ("created_at", "started_at", "finished_at")}

    def interval_ms(start_key: str, end_key: str) -> float | None:
        """仅比较服务端同一时钟的时间戳，不与客户端单调时钟相减。"""
        start_value, end_value = timestamps[start_key], timestamps[end_key]
        if not start_value or not end_value:
            return None
        return round((datetime.fromisoformat(end_value) - datetime.fromisoformat(start_value)).total_seconds() * 1000, 3)

    return {
        "total_ms": round((finished - before) * 1000, 3),
        "submit_http_ms": round((submitted - before) * 1000, 3),
        "observe_after_submit_ms": round((observed - submitted) * 1000, 3),
        "result_http_ms": round((finished - observed) * 1000, 3),
        "poll_sleep_ms": round(sleep_seconds * 1000, 3),
        "polls": polls,
        "server_timestamps": timestamps,
        "server_created_to_started_ms": interval_ms("created_at", "started_at"),
        "server_started_to_finished_ms": interval_ms("started_at", "finished_at"),
        "runtime_ms": payload["payload"].get("latency_ms"),
    }


def probe_model_recovery(directory: Path, *, port: int, started: float, timeout: float) -> dict:
    """认证后等待全部测试模型恢复，逐一测量首请求、后续请求和首个异步任务。"""
    ids = json.loads((directory / "deployment-ids.json").read_text(encoding="utf-8"))
    image = (directory / "input.png").read_bytes()
    result: dict = {"deployments": {}, "startup_actions_sent": [], "observation_started_seconds": round(time.perf_counter() - started, 3)}
    evidence = directory / "model-recovery.json"

    def save() -> None:
        """每个阶段保存指标，后续请求失败时也保留已完成样本。"""
        evidence.write_text(json.dumps(result, indent=2), encoding="utf-8")

    save()
    with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1", timeout=30, trust_env=False) as client:
        login = checked(client.post("/auth/login", json={"username": "amvar", "password": "123456"}))
        client.headers["Authorization"] = f"Bearer {login['access_token']}"
        deadline = started + timeout
        pending = {(deployment_id, mode) for deployment_id in ids for mode in ("sync", "async")}
        next_progress = 0.0
        while pending:
            for deployment_id, mode in sorted(pending):
                health = checked(client.get(f"/models/detection/deployment-instances/{deployment_id}/{mode}/health"))
                if health["process_state"] == "running" and health["healthy_instance_count"] == health["instance_count"]:
                    result["deployments"].setdefault(deployment_id, {})[f"{mode}_ready_seconds"] = round(time.perf_counter() - started, 3)
                    pending.remove((deployment_id, mode))
                    save()
                if time.perf_counter() >= deadline:
                    raise TimeoutError(f"模型恢复超时: {deployment_id}/{mode}: {health['process_state']}, {health.get('last_error')}")
            if pending:
                if time.perf_counter() >= next_progress:
                    print(json.dumps({"event": "model_recovery", "seconds": round(time.perf_counter() - started, 1), "pending_channels": len(pending)}), flush=True)
                    next_progress = time.perf_counter() + 10
                time.sleep(1)
        for deployment_id in ids:
            form = {"model_type": "yolov8", "input_transport_mode": "storage", "save_result_image": "false", "return_preview_image_base64": "false", "score_threshold": "0.25", "extra_options": "{}"}
            samples = []
            result["deployments"][deployment_id]["sync_samples"] = samples
            for index in range(6):
                before = time.perf_counter()
                payload = checked(client.post(f"/models/detection/deployment-instances/{deployment_id}/infer", data=form, files={"input_image": ("input.png", image, "image/png")}))
                elapsed = (time.perf_counter() - before) * 1000
                validate_result(payload, deployment_id)
                samples.append({"http_ms": round(elapsed, 3), "runtime_ms": payload["latency_ms"], "detection_count": payload["detection_count"]})
                save()
                print(json.dumps({"event": "sync_inference", "index": index, **samples[-1]}), flush=True)
            async_samples = []
            result["deployments"][deployment_id]["async_samples"] = async_samples
            for index in range(6):
                sample = probe_async_task(client, deployment_id=deployment_id, form=form, image=image)
                async_samples.append(sample)
                if index == 0:
                    result["deployments"][deployment_id]["first_async_task_ms"] = sample["total_ms"]
                save()
                print(json.dumps({"event": "async_inference", "index": index, **sample}), flush=True)
    return result
