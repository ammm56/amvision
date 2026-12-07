"""只读观察指定 inference daemon 从进程创建到部署恢复就绪的时间。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import monotonic, sleep, time


def main() -> int:
    """核对真实 Mailbox owner PID，记录通道可用及全部部署恢复的观察时间。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.pid <= 0 or args.timeout <= 0:
        parser.error("pid 和 timeout 必须大于零")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import psutil
    from backend.contracts.ipc.local_message_profiles import INFERENCE_MAILBOX_PROFILE_V1
    from backend.service.infrastructure.ipc.inference_mailbox import InferenceLocalMmapClient
    from backend.service.infrastructure.ipc.local_message.common_layout import (
        CHANNEL_KIND_MAILBOX, COMMON_HEADER_SIZE, mailbox_layout, unpack_common_header,
    )
    from backend.service.infrastructure.ipc.local_message.paths import build_inference_mailbox_paths
    from backend.service.settings import get_backend_service_settings

    settings = get_backend_service_settings()
    process = psutil.Process(args.pid)
    created = process.create_time()
    started = monotonic()
    paths = build_inference_mailbox_paths(buffers_root=settings.local_memory.root_dir)
    client = InferenceLocalMmapClient(
        buffers_root=settings.local_memory.root_dir,
        service_id=settings.inference_daemon.service_id, request_timeout_seconds=3,
    )
    observations = []
    ready = False
    previous_phase = None
    last_report = 0.0
    try:
        while monotonic() - started < args.timeout:
            elapsed = time() - created
            observation = {"elapsed_seconds": round(elapsed, 3)}
            if not process.is_running() or process.create_time() != created:
                observation["phase"] = "process-exited"
                observations.append(observation)
                break
            try:
                with paths.mmap_path.open("rb") as stream:
                    header = unpack_common_header(
                        stream.read(COMMON_HEADER_SIZE), expected_kind=CHANNEL_KIND_MAILBOX,
                        expected_fingerprint=mailbox_layout(INFERENCE_MAILBOX_PROFILE_V1).fingerprint,
                    )
                if header.owner_pid != args.pid:
                    observation["phase"] = "waiting-for-owner"
                else:
                    response = client.request({"action": "ping"})
                    recovery = response.get("result", {})
                    ready = response.get("ok") is True and recovery.get("ready") is True
                    observation.update({
                        "phase": "ready" if ready else "recovering",
                        "elapsed_seconds": round(time() - created, 3),
                        "initial_reconcile_completed": recovery.get("initial_reconcile_completed"),
                        "desired_running_count": recovery.get("desired_running_count"),
                        "failure_count": recovery.get("reconcile_failure_count"),
                        "not_ready_count": recovery.get("reconcile_not_ready_count"),
                        "local_buffer_ready": recovery.get("local_buffer", {}).get("ready"),
                        "owner_epoch": header.owner_epoch,
                    })
            except Exception as error:  # noqa: BLE001 - 通道切换期间继续只读观察
                observation.update({"phase": "waiting-for-mailbox", "error": type(error).__name__})
            observations.append(observation)
            if observation["phase"] != previous_phase or monotonic() - last_report >= 10:
                print(json.dumps(observation, ensure_ascii=True), flush=True)
                previous_phase = observation["phase"]
                last_report = monotonic()
            if ready:
                break
            sleep(1)
    finally:
        client.close()
    report = {
        "pid": args.pid, "process_created_at": datetime.fromtimestamp(created, timezone.utc).isoformat(),
        "startup_parallelism": settings.deployment_runtime_reconciler.startup_parallelism,
        "observation_timeout_seconds": args.timeout, "ready": ready,
        "poll_interval_seconds": 1, "observations": observations,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
