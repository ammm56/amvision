"""离线复核 mmap 报告。各窗独立，预热不计入恢复统计，周期沿用 D10 的 100 ms。"""

import argparse
import json
from collections import Counter
from itertools import groupby
from pathlib import Path

PERIOD_NS = 100_000_000
COUNTS = ("planned", "sent", "on_time", "late", "errors", "busy", "expired")


def _lane(start, count, row, seen):
    """从该路首拍 start 和计划数 count 还原 row，seen 跨路跨窗核对成功调用身份。"""
    slots = ["expired"] * count
    previous = -1
    for shot in row["shots"]:
        due, sent, done = (shot[key] for key in ("due_ns", "sent_ns", "done_ns"))
        index, remainder = divmod(due - start, PERIOD_NS)
        if remainder or not previous < index < count or slots[index] == "busy":
            raise ValueError(f"计划重复、错位或占用期间发起调用 {due}")
        if not due <= sent < due + PERIOD_NS or done < sent:
            raise ValueError(f"调用时间无效 {due}")
        previous = index
        # 完成时刻恰好等于下一计划时刻时，该拍仍可发出。
        stop = min(count, (done - start + PERIOD_NS - 1) // PERIOD_NS)
        for skipped in range(index + 1, stop):
            slots[skipped] = "busy"
        if shot["error"] is not None:
            slots[index] = "errors"
            continue
        for key, ids in seen.items():
            identity = shot[key]
            if not identity or identity in ids:
                raise ValueError(f"{key} 缺失或重复 {due}")
            ids.add(identity)
        slots[index] = "late" if done > due + PERIOD_NS else "on_time"

    states = Counter(slots)
    sent_count = count - states["busy"] - states["expired"]
    if (row["planned"], row["sent"], row["skipped_busy"], row["skipped_late"],
            row["validated_and_acked"]) != (
        count, sent_count, states["busy"], states["expired"], sent_count - states["errors"]
    ):
        raise ValueError("计划、实发、漏拍或 ACK 总数不符")

    # 从后向前看，分别保留下一计划、排除占用后的首个计划和下一次实际调用。
    following = dict.fromkeys(("next_plan", "next_available", "next_sent"), "end")
    outcomes = {key: Counter() for key in following}
    trailing = 0
    recovered = False
    unresolved = 0
    for state in reversed(slots):
        if state == "late":
            for key, result in following.items():
                outcomes[key][result] += 1
            unresolved += int(not recovered)
        recovered |= state == "on_time"
        trailing += int(not recovered)
        following["next_plan"] = state
        if state != "busy":
            following["next_available"] = state
            if state != "expired":
                following["next_sent"] = state
    runs = (sum(1 for _ in group) for missed, group in groupby(
        slots, key=lambda state: state != "on_time"
    ) if missed)
    return {
        "planned": count, "sent": sent_count,
        **{key: states[key] for key in COUNTS[2:]},
        "unique_capture_ids": states["late"] + states["on_time"],
        "unique_workflow_run_ids": states["late"] + states["on_time"],
        "frame_mismatches": row["mismatches"],
        "max_consecutive_missed": max(runs, default=0),
        "trailing_missed": trailing, "unresolved_late": unresolved,
        "after_late": outcomes,
    }


def analyze(report):
    """按报告 report 中的相位逐窗汇总，保留负载与一致性标记，不跨窗拼接恢复。"""
    windows = {}
    lanes = report["lanes"]
    if not lanes or lanes.keys() != report["phase_ms"].keys() or not report["windows"]:
        raise ValueError("相机列表或窗口无效")
    if report.get("field_cadence") and sorted(report["phase_ms"].values()) != [0, 25, 50, 75]:
        raise ValueError("现场组必须使用固定四路相位")
    seen = {"capture_id": set(), "workflow_run_id": set()}
    for name, window in report["windows"].items():
        if window["schedule_errors"] or window["planned_cycles"] <= 0:
            raise ValueError(f"{name} 计划无效")
        rows = {}
        for serial, lane in lanes.items():
            start = window["origin_ns"] + report["phase_ms"][serial] * 1_000_000
            rows[serial] = _lane(start, window["planned_cycles"], lane[name], seen)
        totals = {key: sum(row[key] for row in rows.values()) for key in COUNTS}
        if any(window[key] != value for key, value in totals.items()):
            raise ValueError(f"{name} 窗口汇总与逐路记录不符")
        windows[name] = {
            "load_ok": window["load_ok"], "subscribed": window["subscribed"],
            **totals, "lanes": rows,
        }
    return {"consistent": report["consistent"], "phase_ms": report["phase_ms"], "windows": windows}


def main(argv=None):
    """从 argv 读取多个报告路径，默认打印 JSON，指定输出时只创建新文件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    summaries = []
    for path in args.reports:
        report = json.loads(path.read_text(encoding="utf-8-sig"))
        summaries.append({"path": str(path), **analyze(report)})
    text = json.dumps(summaries, indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as output:
            print(text, file=output)
    else:
        print(text)


if __name__ == "__main__":
    main()
