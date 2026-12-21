"""多路真实 Workflow Worker 的 100 ms 节拍检查。海康 SDK 使用纯色模拟帧，API 经 TestClient 调用。"""

import argparse
import base64
import gc
import json
import math
import os
import tempfile
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from time import perf_counter_ns, sleep
from unittest.mock import patch

from tests.hikrobot_mvs_camera import CAMERAS, SIZES

ROOT = Path(__file__).resolve().parents[1] / "custom_nodes"
PERIOD = 100_000_000
SHOT = ["start", "trigger", "receive", "free", "stop"]


def _client(root, stack, *, broker=False, production_host=False, split_host=False):
    """隔离数据库和设备状态，broker 仅在测试正式 LocalBuffer 路径时启用。"""
    from fastapi.testclient import TestClient

    from backend.service.api.app import create_app
    from backend.service.application.local_buffers import LocalBufferBrokerSettings
    from backend.service.application.local_memory import LocalMemorySettings
    from backend.service.settings import (
        BackendServiceCustomNodesConfig,
        BackendServiceDatabaseConfig,
        BackendServiceDatasetStorageConfig,
        BackendServiceQueueConfig,
        BackendServiceSettings,
    )
    from tests.api_test_support import build_test_headers, create_test_runtime
    from tests.test_hikrobot_mvs_runtime_process import _install_test_pack

    nodes = _install_test_pack(root, timed=True)
    factory, storage, queue = create_test_runtime(root, database_name="cadence.db")
    stack.callback(factory.engine.dispose)
    app = create_app(
        settings=BackendServiceSettings(
            local_memory=LocalMemorySettings(root_dir=str(root / "buffers")),
            local_buffer_broker=(
                LocalBufferBrokerSettings(
                    enabled=True,
                    arena_size_bytes=256 * 1024**2,
                    max_allocation_bytes=64 * 1024**2,
                    takeover_existing_process=False,
                )
                if broker else LocalBufferBrokerSettings(enabled=False)
            ),
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(nodes)),
        ),
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
        production_host=production_host,
        **({"split_host": True} if split_host else {}),
    )
    if split_host:
        from backend.service.api.production_gc import install_production_gc

        install_production_gc(app, dedicated=True)
    client = stack.enter_context(TestClient(app, raise_server_exceptions=False))
    client.headers.update(build_test_headers(scopes="workflows:read,workflows:write"))
    return client, factory


def _documents(serial, transport, preview, display_only=False):
    """各自发布单拍模板，预连接本路相机，按需保留图像预览。"""
    from backend.contracts.workflows import workflow_graph as graph

    data = json.loads(
        (
            ROOT.parent / "docs/examples/workflows/hikrobot_mvs_single.workflow.json"
        ).read_bytes()
    )
    name = "camera-" + serial
    data["template"]["template_id"] = data["application"]["application_id"] = name
    data["application"]["template_ref"]["template_id"] = name
    if not preview and not display_only:
        template = data["template"]
        template["nodes"] = [
            n for n in template["nodes"] if n["node_id"] == "shot_single"
        ]
        template["edges"] = []
    if not preview:
        template = data["template"]
        template["template_outputs"] = [
            o
            for o in template["template_outputs"]
            if o["output_id"] == "single_summary"
        ]
        data["application"]["bindings"] = [
            b
            for b in data["application"]["bindings"]
            if b["binding_id"] == "single_summary"
        ]
    template = graph.WorkflowGraphTemplate.model_validate(data["template"])
    shot = next(node for node in template.nodes if node.node_id == "shot_single")
    shot.parameters.update(
        serial_number=serial,
        transport=transport,
        connection_scope="runtime",
        preconnect_on_start=True,
    )
    return template, graph.FlowApplication.model_validate(data["application"])


def _stop(client, factory, runtime, worker):
    """正式停止后检查进程与持久化回执。"""
    from tests.test_node_pack_workflow_execution import RUNTIMES
    from tests.test_node_pack_workflow_recovery import _runtime

    client.post(f"{RUNTIMES}/{runtime}/stop").raise_for_status()
    if (
        worker.is_running()
        or not _runtime(factory, runtime).health_summary["shutdown"]["confirmed"]
    ):
        raise RuntimeError("Worker 未确认退出")


@dataclass
class Call:
    """一次实际投递的计划、发起、返回时间（ns），以及摘要或调用方错误。"""

    due: int
    sent: int
    done: int
    summary: dict | None
    error: str | None


def _invoke(client, url, serial, size, preview, sample):
    """同步调用仅一次。HTTP 错误、业务错误和错误结果都直接交给本次调用方。"""
    response = client.post(url + "/invoke", json={"input_bindings": {}})
    if response.status_code != 200:
        raise ValueError(f"HTTP {response.status_code} {response.text[:250]}")
    body = response.json()
    if body["state"] != "succeeded" or body["error"] is not None:
        raise ValueError(str(body["error"])[:250])
    summary = body["results"]["single_summary"]["value"]
    if (
        summary["workflow_run_id"] != body["workflow_run_id"]
        or summary["serial_number"] != serial
        or summary["trigger_status"] != "frame_received"
        or (summary["width"], summary["height"]) != SIZES[size]
        or (preview and not body["results"]["single_image"]["image"]["image_base64"])
    ):
        raise ValueError("返回的运行、设备、触发状态或图像不匹配")
    if preview and not sample:
        # 每路每段只保留首幅供停止后解码，避免把校验开销计入调用时间。
        image = body["results"]["single_image"]["image"]
        if (image["source_width"], image["source_height"]) != SIZES[size]:
            raise ValueError("预览原图尺寸与相机不一致")
        sample.append(
            (
                int(summary["frame_number"]),
                image["image_base64"],
                (image["display_width"], image["display_height"]),
            )
        )
    return summary


def _check_image(sample, size):
    """第一幅预览按 Mono8 灰度解码，核对画幅及与拍次对应的全部像素。"""
    import cv2
    import numpy as np

    if not sample:
        return False
    number, encoded, display_size = sample[0]
    data = np.frombuffer(base64.b64decode(encoded), dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    return (
        image is not None
        and image.shape == display_size[::-1]
        and all(d <= s for d, s in zip(display_size, SIZES[size], strict=True))
        and bool(np.all(image == number % 256))
    )


def _drive(count, start, invoke, clock=perf_counter_ns, pause=sleep):
    """每路只允许一个同步调用。占用时错过的节拍和调度迟到整周期的节拍均不补发。"""
    import httpx

    calls = []
    busy = late = 0
    for index in range(count):
        due = start + index * PERIOD
        if calls and calls[-1].done > due:
            busy += 1
            continue
        while (remaining := due - clock()) > 0:
            pause(remaining / 1e9)
        sent = clock()
        if sent >= due + PERIOD:
            late += 1
            continue
        try:
            summary = invoke()
        except (
            httpx.HTTPError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            OSError,
        ) as exc:
            calls.append(
                Call(due, sent, clock(), None, f"{type(exc).__name__}: {exc}"[:300])
            )
        else:
            calls.append(Call(due, sent, clock(), summary, None))
    return calls, busy, late


def _phase(client, workers, count, shift, size, preview, samples):
    """每个 Worker 对应一个独立调用线程，使用共同起点和固定相位。"""
    from tests.node_pack_soak import _start_now

    samples.update({serial: [] for serial in workers})
    origin = perf_counter_ns() + PERIOD
    tasks = {
        serial: _start_now(
            _drive,
            count,
            origin + index * shift,
            lambda url=url, serial=serial: _invoke(
                client, url, serial, size, preview, samples[serial]
            ),
        )
        for index, (serial, (url, _)) in enumerate(workers.items())
    }
    return {serial: task.result() for serial, task in tasks.items()}


def _ms(samples):
    """按最近秩报告 ns 序列的毫秒分位。"""
    data = sorted(samples)
    if not data:
        return {}
    return {
        f"p{p}": round(data[math.ceil(p * len(data) / 100) - 1] / 1e6, 3)
        for p in (50, 95, 99, 100)
    }


def _report(root, pid, phases, pauses=(), image_checks=None):
    """按实际投递窗口对照 SDK 事件，检查漏拍、重拍、帧号、连接和资源释放。"""
    events = []
    path = root / f"{pid}.log"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else ():
        timestamp, key = line.split()
        events.append((int(timestamp), key))
    totals = Counter(key for _, key in events)
    triggers = [t for t, key in events if key == "trigger"]
    # 仅临时测试包有阶段旁记。旧日志缺少的区间保持空缺，不计为零开销。
    trace = path.with_suffix(".stages")
    counters = {}
    if trace.exists():
        for line in trace.read_text(encoding="utf-8").splitlines():
            timestamp, key, *extra = line.split()
            events.append((int(timestamp), key))
            if extra:
                counters[int(timestamp), key] = tuple(map(int, extra))
        events.sort(key=lambda item: item[0])
    timestamps = [t for t, _ in events]
    spans = {
        "sent_to_trigger": ("sent", "trigger"),
        "trigger_to_receive": ("trigger", "receive"),
        "receive_to_free": ("receive", "free"),
        "copy_frame": ("receive", "free_begin"),
        "copy_body": ("copy_begin", "free_begin"),
        "overwrite_body": ("free_begin", "overwrite_end"),
        "mock_overwrite": ("free_begin", "free"),
        "free_to_response": ("free", "done"),
        "sent_to_node": ("sent", "node_begin"),
        "node_to_trigger": ("node_begin", "trigger"),
        "borrow_wait": ("borrow_submit", "borrow_begin"),
        "borrow_wakeup": ("borrow_end", "borrow_return"),
        "acquire_wait": ("acquire_submit", "acquire_begin"),
        "sent_to_start": ("sent", "start"),
        "start_to_clear": ("start", "clear"),
        "clear_to_trigger": ("clear", "trigger"),
        "free_to_node_end": ("free", "node_end"),
        "node_end_to_response": ("node_end", "done"),
    }
    for guard in ("guard_settings", "guard_pending"):
        spans[guard + "_open"] = (guard + "_begin", guard + "_opened")
        spans[guard + "_link"] = (guard + "_opened", guard + "_linked")
        spans[guard + "_write"] = (guard + "_linked", guard + "_fsync_begin")
        spans[guard + "_close"] = (guard + "_fsync_end", guard + "_end")
    for name in (
        "node", "parameters", "borrow", "settings", "guard_settings",
        "guard_settings_fsync", "guard_pending", "guard_pending_fsync",
    ):
        spans[name] = (name + "_begin", name + "_end")
    details = {}
    successes = []
    for phase, (calls, busy, late) in phases.items():
        counts = Counter()
        delays = []
        shots = []
        samples = {name: [] for name in spans}
        errors = Counter()
        mismatches = 0
        for call in calls:
            begin, end = (
                bisect_left(timestamps, call.sent),
                bisect_right(timestamps, call.done),
            )
            actions = [key for _, key in events[begin:end]]
            counts.update(actions)
            # 同步单路按实发窗口关联。共用的 due_ns 才能跨路对齐，跳过的拍次没有伪造事件。
            unique = Counter(actions)
            times = {
                key: timestamp for timestamp, key in events[begin:end] if unique[key] == 1
            }
            clock = {"sent": call.sent, "done": call.done, **times}
            durations = {
                name: clock[right] - clock[left]
                for name, (left, right) in spans.items()
                if left in clock and right in clock and clock[right] >= clock[left]
            }
            # 不把跨线程时间差或不可用的周期计数当作线程运行时间。
            thread_cost = {}
            for name in durations:
                left, right = spans[name]
                a = counters.get((clock[left], left))
                b = counters.get((clock[right], right))
                if a and b and a[0] == b[0]:
                    thread_cost[name] = {
                        "tid": a[0], "cpu_ns": b[1] - a[1],
                        "cycles": b[2] - a[2] if b[2] >= a[2] >= 0 else None,
                    }
            shots.append({
                "due_ns": call.due, "sent_ns": call.sent, "done_ns": call.done,
                "workflow_run_id": (call.summary or {}).get("workflow_run_id"),
                "capture_id": (call.summary or {}).get("capture_id"),
                "error": call.error,
                "events_ns": times,
                "thread_cost": thread_cost,
                "stages_ms": {key: round(ns / 1e6, 3) for key, ns in durations.items()},
            })
            if call.error:
                errors[call.error] += 1
                continue
            summary = call.summary
            successes.append(summary)
            number = bisect_right(triggers, call.done)
            sequence = [k for k in actions if k in SHOT]
            if sequence != SHOT or summary["frame_number"] != str(number):
                mismatches += 1
            else:
                delays.append(triggers[number - 1] - call.due)
                for name, ns in durations.items():
                    samples[name].append(ns)
        percentiles = {name: _ms(values) for name, values in samples.items() if values}
        misses = [c for c in calls if c.done > c.due + PERIOD]
        long_gc = [
            p
            for p in pauses
            if p["ms"] >= 10
            and any(c.due < p["to"] * 1e9 and c.done > p["from"] * 1e9 for c in misses)
        ]
        details[phase] = {
            "planned": len(calls) + busy + late,
            "skipped_busy": busy,
            "skipped_late": late,
            "sent": len(calls),
            "errors": errors.total(),
            "first_errors": list(errors.items())[:3],
            "results": len(calls) - errors.total(),
            "mismatches": mismatches,
            "first_preview_pixels_match": image_checks[phase] if image_checks else None,
            "sdk": {k: counts[k] for k in ("trigger", "receive", "free")},
            "deadline_misses": len(misses),
            "host_gc_overlapping_misses_ms": [round(p["ms"], 3) for p in long_gc],
            "dispatch_lag_ms": _ms(c.sent - c.due for c in calls),
            "dispatch_interval_ms": _ms(b.sent - a.sent for a, b in pairwise(calls)),
            "trigger_lag_ms": _ms(delays),
            "shots": shots,
            "stage_ms": percentiles,
            "stage_p50_ms": {
                key: percentiles.get(key, {}).get("p50")
                for key in (
                    "sent_to_trigger",
                    "trigger_to_receive",
                    "receive_to_free",
                    "free_to_response",
                )
            },
            "response_ms": _ms(c.done - c.sent for c in calls),
        }
    valid = (
        all(
            totals[k] == 1
            for k in ("init", "create", "open", "close", "destroy", "finalize")
        )
        and all(totals[k] == len(successes) for k in SHOT)
        and all(
            len({s[key] for s in successes}) == len(successes)
            for key in ("capture_id", "workflow_run_id")
        )
        and len({s["connection"]["connection_id"] for s in successes}) == 1
        and (not image_checks or all(image_checks.values()))
        and all(not d["errors"] and not d["mismatches"] for d in details.values())
    )
    # 结果一致不代表能够跟上生产节拍，漏发和跨期都要单独判失败。
    meets_cadence = valid and all(
        d["planned"] == d["results"] and not d["deadline_misses"]
        for d in details.values()
    )
    return {
        "worker_pid": pid,
        "meets_cadence": meets_cadence,
        "shutdown_confirmed": True,
        "consistent": valid,
        "sdk_total": totals,
        **details,
    }


def _memory(pid):
    """Windows 记录进程历史工作集峰值，其他平台只报告结束时的驻留内存。"""
    import psutil

    info = psutil.Process(pid).memory_info()
    return {"rss": info.rss, "peak_wset": getattr(info, "peak_wset", None)}


def _observe(client, stack, runtime, url, frames):
    """订阅与工作台 WebSocket 相同的 Worker 通道，只记录身份和一份像素样本。"""
    snapshot = client.get(url + "/preview-snapshot").raise_for_status().json()
    channel = client.app.state.workflow_runtime_worker_manager.get_preview_channel(
        runtime,
        revision_id=snapshot["workflow_runtime_revision_id"],
        generation=snapshot["runtime_generation"],
        worker_instance_id=snapshot["worker_instance_id"],
    )
    subscription = client.portal.call(channel.subscribe)

    async def read():
        """读取真实显示帧，主动检查执行身份与显示错误。"""
        while (text := await subscription.receive()) is not None:
            frame = json.loads(text)
            if frame["display_error"] or len(frame["displays"]) != 1:
                raise ValueError(f"预览通道异常 {frame['display_error']}")
            body = frame["displays"][0]["payload"]["image"]
            frames.append((frame["workflow_run_id"], frame["sequence"],
                           body["image_base64"] if not frames else None,
                           (body["display_width"], body["display_height"])))

    task = client.portal.start_task_soon(read)
    stack.callback(task.result, timeout=5)
    stack.callback(channel.unsubscribe, subscription)


def _check_observed(frames, phases, serial, size):
    """显示允许跳帧，禁止跨工作流、回放和错误像素。"""
    numbers = {
        call.summary["workflow_run_id"]: int(call.summary["frame_number"])
        for phase in phases.values()
        for call in phase[serial][0]
        if not call.error
    }
    valid = (
        bool(frames)
        and all(run in numbers and numbers[run] == seq for run, seq, _, _ in frames)
        and all(a[1] < b[1] for a, b in pairwise(frames))
        and _check_image([(frames[0][1], frames[0][2], frames[0][3])], size)
    )
    return {"frames": len(frames), "valid": valid}


def measure(root, count, lanes=2, size="tiny", preview=True, buffered=False,
            display_only=False, subscribe=False, sync_only=False, loopback=False):
    """多路使用同一宿主和不同常驻进程，预热后执行同步与错峰两段。"""
    import httpx
    import psutil

    from tests.node_pack_http_load import loopback_server
    from tests.node_pack_soak import _Collections
    from tests.test_node_pack_workflow_execution import RUNTIMES
    from tests.test_node_pack_workflow_recovery import _publish_and_bind

    (root / "frame-size").write_text(size, encoding="utf-8")
    if buffered:
        (root / "buffer-events").touch()
    with ExitStack() as stack:
        stack.enter_context(
            patch.dict(
                os.environ,
                AMVAR_MVS_STATE_DIR=str(root),
                MVCAM_COMMON_RUNENV=str(root / "no-sdk"),
            )
        )
        client, factory = _client(root, stack)
        workers = {}
        observed = {}
        for serial, transport in CAMERAS[:lanes]:
            runtime, _ = _publish_and_bind(
                client, _documents(serial, transport, preview, display_only), transport + serial
            )
            url = f"{RUNTIMES}/{runtime}"
            pid = (
                client.post(url + "/start")
                .raise_for_status()
                .json()["worker_process_id"]
            )
            stack.callback(_stop, client, factory, runtime, psutil.Process(pid))
            if subscribe:
                _observe(client, stack, runtime, url, observed.setdefault(serial, []))
            workers[serial] = (url, pid)
        if len({os.getpid(), *(pid for _, pid in workers.values())}) != lanes + 1:
            raise RuntimeError("未使用独立子进程")
        driver = client
        if loopback:
            key, port = stack.enter_context(loopback_server(client, tuple(url for url, _ in workers.values())))
            driver = stack.enter_context(httpx.Client(
                base_url=f"http://127.0.0.1:{port}", headers={"x-probe": key},
                trust_env=False, timeout=60, follow_redirects=False,
            ))
        probe = _Collections(0)
        samples = {}
        gc.callbacks.append(probe.observe)
        try:
            phases = {
                name: _phase(
                    driver,
                    workers,
                    n,
                    shift,
                    size,
                    preview,
                    samples.setdefault(name, {}),
                )
                for name, n, shift in (
                    ("warmup", 1, 0),
                    ("sync", count, 0),
                    ("staggered", count, PERIOD // lanes),
                )
                if name != "staggered" or not sync_only
            }
        finally:
            gc.callbacks.remove(probe.observe)
        host = _memory(os.getpid())
        memory = {pid: _memory(pid) for _, pid in workers.values()}
    return {
        serial: {
            "frame_size": SIZES[size],
            "preview": preview,
            "display_only": display_only,
            "transport": "loopback" if loopback else "test-client",
            "subscription": _check_observed(observed[serial], phases, serial, size) if subscribe else None,
            "buffered_events": buffered,
            "worker_memory_bytes": memory[pid],
            "host_memory_bytes": host,
            **_report(
                root,
                pid,
                {key: phase[serial] for key, phase in phases.items()},
                probe.summary()["longest"],
                {
                    name: _check_image(group[serial], size)
                    for name, group in samples.items()
                }
                if preview
                else None,
            ),
        }
        for serial, (_, pid) in workers.items()
    }


def main():
    """每段每路计划 count 次，JSON 可写入指定文件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=300)
    parser.add_argument("--lanes", type=int, choices=(2, 3, 4), default=2)
    parser.add_argument("--size", choices=SIZES, default="tiny")
    parser.add_argument("--summary-only", action="store_true")
    parser.add_argument("--display-only", action="store_true", help="保留末端显示节点，只绑定业务摘要")
    parser.add_argument("--subscribe", action="store_true", help="每路订阅生产运行画布")
    parser.add_argument("--sync-only", action="store_true", help="只执行同步段和预热")
    parser.add_argument("--loopback", action="store_true", help="经本机 Uvicorn 回环 HTTP 调用")
    parser.add_argument(
        "--buffer-events",
        action="store_true",
        help="退出时一次写入 SDK 事件，默认逐项写入以复核旧基线",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.summary_only and (args.display_only or args.subscribe):
        parser.error("无显示节点时不能订阅或指定末端显示")
    if args.count < 1:
        parser.error("count 必须为正数")
    base = ROOT.parent / ".tmp"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix="dc-camera-") as path:
        report = measure(
            Path(path),
            args.count,
            args.lanes,
            args.size,
            not (args.summary_only or args.display_only),
            args.buffer_events,
            args.display_only,
            args.subscribe,
            args.sync_only,
            args.loopback,
        )
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    print(text)
    if not all(camera["consistent"] and (not args.subscribe or camera["subscription"]["valid"])
               for camera in report.values()):
        raise SystemExit(1)
    if not all(camera["meets_cadence"] for camera in report.values()):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
