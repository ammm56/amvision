"""四路相机经正式 Trigger Mailbox 返回原始 Mono8，计时覆盖读取、CRC 和 ACK。"""

import argparse
import json
import os
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import get_native_id, local
from time import monotonic, perf_counter_ns, sleep, thread_time_ns
from unittest.mock import patch
from uuid import uuid4
from zlib import crc32

import psutil

from tests import node_pack_camera_cadence as camera
from tests import node_pack_camera_controlled as controlled
from tests import node_pack_system_trace as system_trace

SOURCES = "/api/v1/workflows/trigger-sources"
TIMEOUT_SECONDS = 60


@contextmanager
def _trace_window(prefix):
    """仅在制定计划前与外部限时跟踪器握手，prefix 为本次信号文件前缀。"""
    if not prefix:
        yield
        return
    prefix = Path(prefix)
    if not prefix.with_suffix(".waiting").exists():
        raise RuntimeError("未找到就绪的内核跟踪会话")
    prefix.with_suffix(".begin").touch(exist_ok=False)
    try:
        deadline = monotonic() + 10
        while not prefix.with_suffix(".active").exists():
            if prefix.with_suffix(".error").exists() or monotonic() >= deadline:
                raise RuntimeError("内核跟踪未能启动")
            sleep(0.02)
        yield
    finally:
        prefix.with_suffix(".end").touch()


class _ControlLockTrace:
    """只包装被测宿主的原锁，记录控制请求申请至持锁、持锁至退出的墙钟。"""

    def __init__(self, client, scope):
        """client 是正式主管的 Broker 客户端，scope 在测试完成后恢复原实现。"""
        self.rows = []
        self.lock = client._request_response_lock
        self.thread = local()
        send = client._send_request

        def timed(*, action, payload):
            """只记动作名称，不复制协议内容。"""
            self.thread.action = action
            return send(action=action, payload=payload)

        scope.enter_context(patch.object(client, "_send_request", timed))
        scope.enter_context(patch.object(client, "_request_response_lock", self))

    def __enter__(self):
        """保留真实锁的互斥和等待行为。"""
        start = perf_counter_ns()
        self.lock.acquire()
        self.time = (start, perf_counter_ns())
        return self

    def __exit__(self, *args):
        """先释放原锁，后记录结束时间，避免在锁内统计。"""
        start, acquired = self.time
        end = perf_counter_ns()
        self.lock.release()
        self.rows.append((start, acquired, end, get_native_id(), self.thread.action))


def _windows(preview, crossover, reverse=False):
    """仅改变各计量窗口是否有观察者，不改变任何窗口内的调用计划。"""
    if crossover and not preview:
        raise ValueError("交叉测试需要保留显示节点")
    if reverse and not crossover:
        raise ValueError("反向测试需要交叉计划")
    states = (False, True, True, False) if crossover else (False, preview)
    if reverse:
        states = tuple(not state for state in states)
    return tuple((f"mmap{i}", state) for i, state in enumerate(states, 1))


def _documents(serial, transport, *, preview=False):
    """直接公开相机 image-ref，按需保留独立的工作台末端显示。"""
    template, app = camera._documents(serial, transport, True)
    data = template.model_dump(mode="json")
    if not preview:
        data["nodes"] = [n for n in data["nodes"] if n["node_id"] == "shot_single"]
        data["edges"] = []
    for port in data["template_outputs"]:
        if port["output_id"] == "single_image":
            port.update(source_node_id="shot_single", source_port="image",
                        payload_type_id="image-ref.v1", display_name="单拍原图")
    for binding in app.bindings:
        if binding.binding_id == "single_image":
            binding.config["payload_type_id"] = "image-ref.v1"
    return type(template).model_validate(data), app


def _source(client, stack, runtime, source):
    """通过 REST 启用每路独立的事件源，读取正式计划代次供调用端校验。"""
    response = client.post(SOURCES, json={
        "trigger_source_id": source,
        "project_id": "project-1",
        "display_name": source,
        "trigger_kind": "local-shared-memory",
        "workflow_runtime_id": runtime,
        "submit_mode": "sync",
        "reply_timeout_seconds": TIMEOUT_SECONDS,
        "result_mapping": {"result_bindings": ["single_image", "single_summary"]},
        "default_execution_metadata": {"return_timing_metadata_enabled": True},
    })
    if response.status_code != 201:
        raise RuntimeError(response.text[:1000])
    url = f"{SOURCES}/{source}"
    client.post(url + "/enable").raise_for_status()
    stack.callback(lambda: client.post(url + "/disable").raise_for_status())
    return client.get(url).raise_for_status().json()["metadata"]["trigger_response_plan"]["plan_generation"]


def _read(response, reader, event, serial, size, checksum=crc32):
    """核对调用身份、图像物理身份与形状，持 reader guard 全帧校验并抽查像素。"""
    from backend.contracts.buffers import BufferRef

    body = json.loads(response.payload)
    if response.error_code or body["state"] != "succeeded" or body["error"]:
        raise ValueError(str(body.get("error"))[:250])
    result = body["response_payload"]
    summary = result["results"]["single_summary"]["value"]
    attachment, = result["attachments"]
    image, = result["payloads"]
    ref = BufferRef.model_validate(image["buffer_ref"])
    width, height = camera.SIZES[size]
    if not (
        body["trigger_source_id"] == event.trigger_source_id
        and body["event_id"] == event.event_id
        and body["workflow_run_id"] == result["workflow_run_id"] == summary["workflow_run_id"]
        and summary["serial_number"] == serial
        and summary["trigger_status"] == "frame_received"
        and summary["width"] == image["width"] == width
        and summary["height"] == image["height"] == height
        and response.response_output_lease_count == 1
        and attachment["binding_id"] == "single_image"
        and attachment["payload_id"] == image["payload_id"]
        and image["delivery_kind"] == "local-buffer"
        and image["checksum_algorithm"] == "crc32"
        and image["content_length"] == ref.content_length == width * height
        and tuple(image["shape"]) == ref.shape == (height, width)
        and image["dtype"] == ref.dtype == "uint8"
        and image["layout"] == ref.layout == "HW"
        and image["pixel_format"] == ref.pixel_format == "gray8"
    ):
        raise ValueError(f"调用或原图信息错误 {image}")
    expected = int(summary["frame_number"]) % 256
    with reader.acquire_reader_view(ref) as view:
        if len(view) != width * height or f"{checksum(view):08x}" != image["checksum"]:
            raise ValueError("mmap 长度或 CRC 错误")
        if any(view[i] != expected for i in (0, width - 1, len(view) // 2, -width, -1)):
            raise ValueError("mmap 像素与帧号不符")
    return summary, body["metadata"]["timings"]


def _invoke(mailbox, reader, source, generation, serial, size, samples, checksum=crc32):
    """每拍仅提交一次无输入事件。仅轮询本次响应，读取完毕后 ACK。"""
    from backend.contracts.workflows import WorkflowTriggerEventRequestV1
    from backend.service.application.errors import ServiceError

    start = perf_counter_ns()
    event = WorkflowTriggerEventRequestV1(trigger_source_id=source, event_id=uuid4().hex)
    deadline = monotonic() + TIMEOUT_SECONDS
    try:
        identity = mailbox.claim_event(
            timeout_ms=TIMEOUT_SECONDS * 1000,
            route_generation=generation,
            event_payload=event.model_dump_json().encode(),
        )
        sent = perf_counter_ns()
        try:
            while (response := mailbox.read_response(identity=identity)) is None:
                if monotonic() >= deadline:
                    raise TimeoutError("未在调用期限内收到响应")
                sleep(0.001)
        except BaseException:
            mailbox.cancel(identity=identity)
            raise
        received = perf_counter_ns()
        try:
            cpu_start = thread_time_ns()
            summary, timings = _read(response, reader, event, serial, size, checksum)
            read_cpu = thread_time_ns() - cpu_start
            checked = perf_counter_ns()
        finally:
            mailbox.acknowledge(identity=identity)
    except ServiceError as exc:
        raise RuntimeError(str(exc)) from exc
    samples.append((timings, {
        "thread_id": get_native_id(),
        "claim": sent - start,
        "wait_response": received - sent,
        "read_validate": checked - received,
        "read_thread_cpu": read_cpu,
        "ack": perf_counter_ns() - checked,
    }))
    return summary


def _priority_drive(*args):
    """只在独立进程的专用线程显式切换调度级别，原样传入同一起点和调用函数。"""
    from backend.runtime.processes.call_priority import dedicated_call_priority

    with dedicated_call_priority():
        return camera._drive(*args)


def _offsets(field_cadence):
    """按固定相机顺序预设相位，单位 ns，与驱动打开顺序无关。"""
    return {
        serial: index * 25_000_000 if field_cadence else 0
        for index, (serial, _) in enumerate(camera.CAMERAS)
    }


def _phase(drivers, size, count, samples, checksum=crc32, *, prefer_client=False,
           field_cadence=False):
    """固定每路起点，返回原始计划基准和逐路结果，漏拍不改变基准。"""
    from tests.node_pack_soak import _start_now

    samples.update({serial: [] for serial in drivers})
    offsets = _offsets(field_cadence)
    if field_cadence and drivers.keys() != offsets.keys():
        raise ValueError("现场节拍需要全部四路相机")
    origin = perf_counter_ns() + camera.PERIOD
    tasks = {
        serial: _start_now(
            _priority_drive if prefer_client else camera._drive, count, origin + offsets[serial],
            lambda s=serial: _invoke(*drivers[s], s, size, samples[s], checksum),
        )
        for serial in drivers
    }
    return origin, {s: t.result() for s, t in tasks.items()}


def _cycles(origin, phase, count, offsets):
    """按原计划核对时隙和路次。每路从自己的 due 起算期限，跳拍不前移后续结果。"""
    errors = []
    complete = set(range(count))
    if phase.keys() != offsets.keys():
        errors.append("相机列表与计划不符")
    for serial, offset in offsets.items():
        calls, busy, late = phase.get(serial, ([], 0, 0))
        if min(busy, late) < 0 or len(calls) + busy + late != count:
            errors.append(f"{serial} 投递与漏拍总数不符")
        previous = -1
        on_time = set()
        for call in calls:
            index, remainder = divmod(call.due - origin - offset, camera.PERIOD)
            if remainder or not previous < index < count:
                errors.append(f"{serial} 计划时刻或拍次错误 {call.due}")
            if not call.due <= call.sent < call.due + camera.PERIOD or call.done < call.sent:
                errors.append(f"{serial} 发起或完成时刻错误 {call.due}")
            previous = index
            if call.error is None:
                if (call.summary or {}).get("serial_number") != serial:
                    errors.append(f"{serial} 返回相机错误 {call.due}")
                elif call.done <= call.due + camera.PERIOD:
                    on_time.add(index)
        complete.intersection_update(on_time)
    return {
        "origin_ns": origin, "planned_cycles": count,
        "complete_cycles": len(complete) if not errors else None,
        "schedule_errors": errors,
    }


def _record_timings(window, samples):
    """逐拍关联成功且已 ACK 的样本，分别汇总服务端毫秒和本地纳秒字段。"""
    window["validated_and_acked"] = len(samples)
    successes = (shot for shot in window["shots"] if shot["error"] is None)
    for shot, (server, client_ns) in zip(successes, samples, strict=True):
        shot["server_timings_ms"] = server
        shot["client_tid"] = client_ns.get("thread_id")
        shot["client_timings_ms"] = {
            k: round(v / 1e6, 3) for k, v in client_ns.items() if k != "thread_id"
        }
    for index, key, factor in ((0, "server_timings_ms", 1e6), (1, "client_timings_ms", 1)):
        rows = [sample[index] for sample in samples]
        window[key] = {
            k: camera._ms(row[k] * factor for row in rows if isinstance(row.get(k), (int, float)))
            for k in sorted({k for row in rows for k in row} - {"thread_id"})
        }


def _reclaimed(state, routes):
    """全部窗口结束后只读核对异步回收，绝不以等待 ACK 控制下一拍投递。"""
    supervisor = state.workflow_trigger_mailbox_supervisor
    deadline = monotonic() + 5
    while True:
        trigger = supervisor.build_status()
        broker = state.local_buffer_broker_supervisor.get_status()
        metrics = {
            "pending": trigger["pending_request_count"],
            "tasks": trigger["active_task_count"],
            "permits": trigger["routes"]["active_source_permit_count"],
            "leases": broker["active_lease_count"],
            "allocated": broker["allocated_capacity_bytes"],
            "revoking": broker["revoking_capacity_bytes"],
            "quarantined": broker["quarantined_capacity_bytes"],
            "unavailable": broker["arena_total_bytes"] - broker["free_capacity_bytes"],
        }
        if not any(metrics.values()) or monotonic() >= deadline:
            break
        sleep(0.01)
    sources = {s: supervisor.build_source_status(source) for s, (source, _) in routes.items()}
    valid = not any(metrics.values()) and not any(
        source["response_ack_timeout_count"] for source in sources.values()
    )
    return {"valid": valid, "resources": metrics, "sources": sources}


def _open_driver(stack, buffers, settings, source, generation):
    """在调用进程按事件源和代次建立独立的 Mailbox 与读端，随 stack 回收。"""
    from backend.service.application.local_buffers.direct_mmap_reader import (
        open_direct_mmap_local_buffer_access,
    )
    from backend.service.infrastructure.ipc.workflow_trigger_mailbox import (
        WorkflowTriggerMailboxClient,
    )
    mailbox = stack.enter_context(WorkflowTriggerMailboxClient(buffers_root=buffers))
    reader = open_direct_mmap_local_buffer_access(settings, root_dir=buffers)
    stack.callback(reader.close)
    return mailbox, reader, source, generation


def measure(root, size, count, ceiling, *, production_host=False, preview=False,
            split_host=False, fast_reader=False, load_threads=0, settle_seconds=12,
            crossover=False, reverse=False, isolated_client=False, prefer_client=False,
            field_cadence=False):
    """isolated_client 将整个四路调用计划移至独立进程，reverse 只反转订阅状态。"""
    from tests.test_node_pack_workflow_execution import RUNTIMES
    from tests.test_node_pack_workflow_recovery import _publish_and_bind

    if field_cadence and not isolated_client:
        raise ValueError("现场节拍需要独立调用端")
    offsets = _offsets(field_cadence)
    (root / "frame-size").write_text(size, encoding="utf-8")
    (root / "buffer-events").touch()
    workers, drivers, startup, phases, windows, samples = {}, {}, {}, {}, {}, {}
    routes = {}
    checksum = crc32
    if fast_reader:
        from backend.service.application.local_buffers.output_checksum import crc32_ieee

        checksum = crc32_ieee
    buffers = root / "buffers"
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, AMVAR_MVS_STATE_DIR=str(root),
                                      MVCAM_COMMON_RUNENV=str(root / "no-sdk")))
        client, factory = camera._client(
            root, stack, broker=True, production_host=production_host, split_host=split_host
        )
        observers, frames = {}, {}
        state = client.app.state
        broker = state.local_buffer_broker_supervisor
        for serial, transport in camera.CAMERAS:
            begin = perf_counter_ns()
            runtime, _ = _publish_and_bind(
                client, _documents(serial, transport, preview=preview), transport + serial
            )
            observers[serial] = runtime
            published = perf_counter_ns()
            response = client.post(f"{RUNTIMES}/{runtime}/start")
            started = perf_counter_ns()
            response.raise_for_status()
            pid = response.json()["worker_process_id"]
            workers[serial] = psutil.Process(pid)
            stack.callback(camera._stop, client, factory, runtime, workers[serial])
            source = "camera-trigger-" + serial
            generation = _source(client, stack, runtime, source)
            startup[serial] = {
                "publish": (published - begin) / 1e6,
                "worker": (started - published) / 1e6,
                "source": (perf_counter_ns() - started) / 1e6,
            }
            print("start", serial, startup[serial], flush=True)
            routes[serial] = source, generation
            if not isolated_client:
                drivers[serial] = _open_driver(stack, buffers, broker.settings, source, generation)
        broker_pid = broker.get_status()["process_id"]
        processes = [psutil.Process(), *workers.values(), psutil.Process(broker_pid)]
        if len({p.pid for p in processes}) != 6:
            raise RuntimeError("预期宿主、四个独立 Worker 和独立 Broker")
        def run_phase(n, records):
            """在宿主内执行 n 拍，按路记录成功样本。"""
            return _phase(drivers, size, n, records, checksum)

        client_pid = os.getpid()
        if isolated_client:
            from tests.node_pack_isolated_client import start_client

            process, run_phase = stack.enter_context(
                start_client(buffers, broker.settings, routes, size, checksum, prefer_client,
                             field_cadence=field_cadence)
            )
            processes.append(process)
            client_pid = process.pid
        management = {}
        if split_host:
            from tests.node_pack_workbench_load import workbench_load

            management = stack.enter_context(workbench_load(client.app, processes))
        if load_threads:
            from tests.node_pack_compute_load import compute_load

            processes.append(stack.enter_context(compute_load(load_threads)))
        warmup_origin, phases["warmup"] = run_phase(3, samples.setdefault("warmup", {}))
        warmup = _cycles(warmup_origin, phases["warmup"], 3, offsets)
        trace = _ControlLockTrace(
            state.workflow_trigger_mailbox_supervisor._require_local_buffer_client(), stack
        )
        observed = None
        for name, subscribed in _windows(preview, crossover, reverse):
            if subscribed and observed is None:
                observed = stack.enter_context(ExitStack())
                for serial, runtime in observers.items():
                    camera._observe(
                        client, observed, runtime, f"{RUNTIMES}/{runtime}", frames.setdefault(serial, [])
                    )
            elif not subscribed and observed is not None:
                observed.close()
                observed = None
            load = controlled._settle(processes, ceiling, seconds=settle_seconds)
            before = system_trace.snapshot(processes)
            frame_counts = [len(frames.get(s, ())) for s in routes]
            first = len(trace.rows)
            requests_before = management.get("completed", 0)
            faults = [getattr(p.memory_info(), "num_page_faults", None) for p in workers.values()]
            prefix = os.environ.get("AMVAR_TEST_ETW_PREFIX") if name == "mmap1" else None
            with _trace_window(prefix), controlled._observe_gc() as probe:
                start = controlled._sample(processes)
                origin, phases[name] = run_phase(count, samples.setdefault(name, {}))
                stats = controlled._usage(start, controlled._sample(processes))
            last = len(trace.rows)
            observed_frames = [
                len(frames.get(s, ())) - n for s, n in zip(routes, frame_counts, strict=True)
            ]
            trace_data = system_trace.summarize(before, system_trace.snapshot(processes))
            if all(value is not None for value in faults):
                stats["worker_page_faults"] = [
                    p.memory_info().num_page_faults - n
                    for p, n in zip(workers.values(), faults, strict=True)
                ]
            if load_threads:
                stats["load_cpu_ms"] = stats["worker_cpu_ms"].pop()
            if split_host:
                stats["workbench_cpu_ms"] = stats["worker_cpu_ms"].pop()
                stats["workbench_requests"] = management["completed"] - requests_before
                if not stats["workbench_requests"]:
                    raise RuntimeError("管理进程未在测量窗口内完成请求")
            if isolated_client:
                stats["client_cpu_ms"] = stats["worker_cpu_ms"].pop()
            stats["broker_cpu_ms"] = stats["worker_cpu_ms"].pop()
            windows[name] = {
                **stats, "pre_pct": load,
                "origin_ns": origin,
                "kernel_trace_requested": bool(prefix),
                "subscribed": subscribed, "observed_frames": observed_frames,
                "system_trace": trace_data,
                "broker_lock": trace.rows[first:last],
                "load_ok": max(*load[-2:], stats["other_pct"]) <= ceiling,
                "host_gc": probe.summary(),
            }
            print(name, stats, flush=True)
        if observed is not None:
            observed.close()
        cleanup = _reclaimed(state, routes)
    lanes = {}
    for serial, worker in workers.items():
        report = camera._report(
            root, worker.pid, {k: v[serial] for k, v in phases.items()},
            [p for window in windows.values() for p in window["host_gc"]["longest"]],
        )
        for name, sample in samples.items():
            _record_timings(report[name], sample[serial])
        source = cleanup["sources"][serial]
        verified = sum(len(group[serial]) for group in samples.values())
        report["consistent"] &= source["request_count"] == source["success_count"] == verified
        if preview:
            watched = {k: phases[k] for k in windows if windows[k]["subscribed"]}
            report["observation"] = camera._check_observed(frames[serial], watched, serial, size)
        lanes[serial] = report
    for name, window in windows.items():
        stages = [lane[name]["stage_p50_ms"] for lane in lanes.values()]
        window.update(controlled._summary(stages, phases[name]))
        window.update(_cycles(window["origin_ns"], phases[name], count, offsets))
    return {
        "size": size, "startup_ms": startup, "broker_pid": broker_pid,
        "windows": windows, "lanes": lanes, "cleanup": cleanup,
        "production_host": production_host, "preview": preview,
        "split_host": split_host, "management": management, "fast_reader": fast_reader,
        "crossover": crossover, "reverse": reverse,
        "isolated_client": isolated_client, "client_pid": client_pid,
        "field_cadence": field_cadence, "warmup": warmup,
        "phase_ms": {s: ns // 1_000_000 for s, ns in offsets.items()},
        "load_threads": load_threads, "settle_seconds": settle_seconds,
        "consistent": cleanup["valid"] and not warmup["schedule_errors"]
        and all(not w["schedule_errors"] for w in windows.values()) and all(
            lane["consistent"] and (not preview or lane["observation"]["valid"])
            for lane in lanes.values()
        ),
    }


def main():
    """与 HTTP 对照保持相同的输出保护、负载和节拍退出码。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", required=True, choices=("5mp", "25mp"))
    parser.add_argument("--count", type=int, default=50)
    parser.add_argument("--ceiling", type=float, default=30)
    parser.add_argument("--production-host", action="store_true", help="使用独立精简宿主")
    parser.add_argument("--split-host", action="store_true", help="真实独立工作台进程持续查询任务")
    parser.add_argument("--fast-reader", action="store_true", help="单独对照同算法加速 CRC 读方")
    parser.add_argument("--isolated-client", action="store_true", help="在独立进程执行四路调用与校验")
    parser.add_argument("--field-cadence", action="store_true", help="四路固定相位 0、25、50、75 ms")
    parser.add_argument("--prefer-client", action="store_true", help="Windows 独立调用端的线程调度对照")
    parser.add_argument("--load-threads", type=int, default=0, choices=range(5), help="独立计算进程的负载线程数")
    parser.add_argument("--settle-seconds", type=int, default=12, help="制定每组计划前最多采样秒数")
    parser.add_argument("--preview", action="store_true", help="保留末端显示，第二窗口接收画布帧")
    parser.add_argument("--crossover", action="store_true", help="按关、开、开、关测量同一批 Worker")
    parser.add_argument("--reverse", action="store_true", help="交叉计划按开、关、关、开测量")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.field_cadence and not args.isolated_client:
        parser.error("--field-cadence 需要 --isolated-client")
    if args.prefer_client and (not args.isolated_client or os.name != "nt"):
        parser.error("--prefer-client 仅限 Windows 独立调用端")
    if args.reverse and not args.crossover:
        parser.error("反向测试需要 --crossover")
    if args.crossover and (not args.preview or (args.load_threads and args.settle_seconds > 20)):
        parser.error("交叉对照需要 --preview，附加负载时每窗预采样最多 20 秒")
    if not 2 <= args.settle_seconds <= 60 or (args.load_threads and args.count > 100):
        parser.error("背景预采样限 2 至 60 秒，附加计算负载限每窗口 100 拍")
    if args.count < 1 or not 0 < args.ceiling <= 100 or args.output.exists():
        parser.error("使用正数的测试周期、有效的背景负载上限和新输出文件")
    temp = controlled.BASE / ".tmp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp, prefix="camera-mmap-") as folder:
        report = measure(
            Path(folder), args.size, args.count, args.ceiling,
            production_host=args.production_host or args.split_host, preview=args.preview,
            split_host=args.split_host, fast_reader=args.fast_reader,
            load_threads=args.load_threads, settle_seconds=args.settle_seconds,
            crossover=args.crossover, reverse=args.reverse, isolated_client=args.isolated_client,
            prefer_client=args.prefer_client, field_cadence=args.field_cadence,
        )
    report.update(cpus=psutil.cpu_count(), ceiling=args.ceiling, prefer_client=args.prefer_client)
    report["prefer_mailbox_requested"] = os.environ.get("AMVAR_WORKFLOW_MAILBOX_ABOVE_NORMAL") == "1"
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    if not report["consistent"]:
        raise SystemExit(1)
    if not all(w["load_ok"] for w in report["windows"].values()):
        raise SystemExit(3)
    if any(w["on_time"] != w["planned"] for w in report["windows"].values()):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
