"""按 xperf dumper -add_rawdata 的 QPC 时间戳，将首窗调度与磁盘事件对齐到调用。"""

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from tests.node_pack_camera_cadence import _ms


def _events(lines, tids, frequency):
    """读取 lines 的 xperf 英文输出，只留 tids 的运行、就绪和刷盘区间。frequency 为 ETL 的 QPC 频率。"""
    result = defaultdict(lambda: defaultdict(list))
    running, ready, pending = {}, {}, {}
    # 完成事件的线程可能是 0。只用实测线程发起的 IRP 匹配完成事件，不读取文件名。
    files = {b"FileIoCreate": "create", b"FileIoFlush": "file_flush",
             b"FileIoSetInfo": "set_info", b"FileIoCleanup": "cleanup"}
    counts = Counter()
    lost = current = first = last = origin = None
    for line in lines:
        if line.startswith(b"OS Version:"):
            match = re.search(rb"Events Lost: (\d+), Buffers lost: (\d+)", line)
            if match:
                lost = tuple(map(int, match.groups()))
        if line.startswith(b"#"):
            raw = line.split(b"#", 4)
            stamp = raw[2].strip()
            current = int(stamp, 16) * 1_000_000_000 // frequency if stamp.startswith(b"0x") else None
            if current is not None:
                # xperf 另给相对纳秒，每条绝对时钟减相对时间应得到同一个起点。
                delta = current - int(raw[3])
                if origin is None:
                    origin = delta
                if abs(delta - origin) > 1000:
                    raise ValueError("QPC 频率与 xperf 纳秒时间不一致")
            continue
        if current is None:
            continue
        now, current = current, None
        if first is None:
            first = now
        last = now
        kind = line.lstrip().split(b",", 1)[0]
        if kind in files or kind == b"FileIoOpEnd":
            fields = line.split(b",", 13)
            irp = fields[7].strip()
            if kind == b"FileIoOpEnd":
                request = pending.pop(irp, None)
                if request and request[0] == fields[12].strip():
                    op, tid, start = request
                    result[tid][files[op]].append((start, now))
                    counts[files[op]] += 1
            else:
                tid = int(fields[3])
                if tid in tids and int(irp, 16):
                    pending[irp] = (kind, tid, now)
                else:
                    pending.pop(irp, None)
            continue
        if kind == b"HardFault":
            fields = line.split(b",", 8)
            tid = int(fields[3])
            counts["HardFault"] += 1
            if tid in tids:
                counts["measured_hard_fault"] += 1
                result[tid]["hard_fault"].append((now - int(fields[7]) * 1000, now))
            continue
        if kind not in (b"CSwitch", b"ReadyThread", b"DiskFlush"):
            continue
        counts[kind.decode()] += 1
        fields = line.split(b",")
        if kind == b"ReadyThread":
            tid = int(fields[5])
            if tid in tids:
                ready.setdefault(tid, now)
        elif kind == b"CSwitch":
            new, old = int(fields[3]), int(fields[9])
            if old in tids:
                if old in running:
                    result[old]["running"].append((running.pop(old), now))
                if fields[12].strip() in (b"Ready", b"DeferredReady"):
                    ready[old] = now
            if new in tids:
                running[new] = now
                result[new]["priorities"].append(int(fields[4]))
                if new in ready:
                    result[new]["ready"].append((ready.pop(new), now))
        else:
            tid = int(fields[3])
            if tid in tids:
                result[tid]["flush"].append((now - int(fields[6]) * 1000, now))
    if lost != (0, 0) or not counts["ReadyThread"] or not counts["CSwitch"]:
        raise ValueError(f"内核数据不完整，丢失 {lost}，计数 {counts}")
    return result, dict(counts), first, last


def _covered(events, start, end):
    """求事件区间并集与 [start, end) 的重叠纳秒，嵌套 I/O 不重复累计。"""
    total = 0
    for left, right in sorted(events):
        if left >= end:
            break
        total += max(0, min(right, end) - max(left, start))
        start = max(start, right)
    return total


def analyze(report, stream, frequency):
    """仅对齐同机 report 首窗和 stream，核对时间覆盖，不把多线程墙钟相加。"""
    window = report["windows"]["mmap1"]
    if not window["kernel_trace_requested"]:
        raise ValueError("首窗未开启跟踪")
    shots = [shot for lane in report["lanes"].values() for shot in lane["mmap1"]["shots"]
             if not shot["error"]]
    tids = {s["client_tid"] for s in shots}
    tids.update(t["tid"] for s in shots for t in s["thread_cost"].values())
    # 本场景只用 EVENT。ACK 后的归还发生在统一轮询线程，多个来源不作单线程归因。
    release_threads = {row[3] for row in window["broker_lock"] if row[4] == "conditional-release"}
    releases = [(a, b) for a, _, b, _, action in window["broker_lock"] if action == "conditional-release"]
    if len(release_threads) == 1:
        tids.update(release_threads)
    data, counts, first, last = _events(stream, tids, frequency)
    if first > min(s["due_ns"] for s in shots) or last < max(s["done_ns"] for s in shots):
        raise ValueError("内核记录未完整覆盖测量窗口")
    if tids - set(data):
        raise ValueError("内核记录缺少被测线程")
    rows = []
    for shot in shots:
        e, t = shot["events_ns"], shot["thread_cost"]
        due, done, client = shot["due_ns"], shot["done_ns"], shot["client_tid"]
        device, node = t["copy_body"]["tid"], t["node"]["tid"]
        row = {"due_ns": due, "capture_id": shot["capture_id"], "late": done - due > 100_000_000}
        if len(release_threads) == 1:
            release_tid, = release_threads
            row["poller"] = {
                kind: _covered(data[release_tid][kind], shot["sent_ns"], e["node_begin"])
                for kind in ("ready", "running")
            }
            # 重叠只是可能的相互影响。节点执行前还包含路由、准入、IPC，不等同于等待 ACK。
            row["poller"]["release_overlap"] = _covered(releases, shot["sent_ns"], e["node_begin"])
        # ACK 与读端计时以客户端内部时间为准，返回至 _drive 的少量 Python 开销未剔除。
        read = done - round(sum(shot["client_timings_ms"][k] for k in ("ack", "read_validate")) * 1e6)
        for key, tid, start, end in (
            ("client_dispatch", client, due, shot["sent_ns"]),
            ("client_read", client, read, done),
            ("worker", node, shot["sent_ns"], e["node_begin"]),
            ("device", device, e["node_begin"], e["trigger"]),
            ("guard", device, e["guard_settings_begin"], e.get("guard_pending_end", e["guard_settings_end"])),
            ("link", device, e["guard_settings_opened"], e.get("guard_settings_linked")),
            ("pending_fsync", device, e.get("guard_pending_fsync_begin"), e.get("guard_pending_fsync_end")),
            ("arm", device, e["clear"], e["trigger"]),
            ("fsync", device, e["guard_settings_fsync_begin"], e["guard_settings_fsync_end"]),
            ("copy", device, e["copy_begin"], e["free_begin"]),
            ("overwrite", device, e["free_begin"], e["overwrite_end"]),
            ("output", node, e["node_end"], read),
        ):
            if start is None or end is None:
                continue
            row[key] = {"wall": end - start}
            metrics = ["ready", "running", "flush"]
            if counts.get("HardFault"):
                metrics.append("hard_fault")
            if key in ("guard", "link", "fsync", "pending_fsync"):
                metrics.extend(k for k in ("create", "file_flush", "set_info", "cleanup") if counts.get(k))
            for kind in metrics:
                row[key][kind] = _covered(data[tid][kind], start, end)
        rows.append(row)
    summary = {}
    for key in sorted({k for row in rows for k, v in row.items() if isinstance(v, dict)}):
        stages = [row[key] for row in rows if key in row]
        summary[key] = {kind: _ms(stage[kind] for stage in stages) for kind in stages[0]}
    # 记录换入时的动态优先级分布，不能以配置值推定线程已经获得运行时间。
    groups = {"client": {s["client_tid"] for s in shots}, "poller": release_threads}
    priorities = {role: dict(Counter(p for tid in ids for p in data[tid]["priorities"]))
                  for role, ids in groups.items() if ids <= tids}
    return {"counts": counts, "lost": 0, "frequency": frequency, "matched_threads": len(tids),
            "priority_histograms": priorities, "summary_ms": summary, "shots_ns": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--dump", type=Path, required=True)
    parser.add_argument("--frequency", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.dump.open("rb") as handle:
        result = analyze(json.loads(args.report.read_bytes()), handle, args.frequency)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2)
    print(result["counts"], result["matched_threads"])
    for name, stats in result["summary_ms"].items():
        print(name, {kind: (v["p50"], v["p99"]) for kind, v in stats.items()})
