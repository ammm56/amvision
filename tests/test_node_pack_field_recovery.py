"""使用合成 mmap 报告验证离线恢复统计，无需启动相机或 Worker。"""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.node_pack_field_recovery import PERIOD_NS, analyze, main


def _report():
    """首拍超期后占用一拍、过期一拍，第四拍压线成功，随后错误和末拍超期。"""
    shots = []
    for i, elapsed in [(0, PERIOD_NS + 1), (3, PERIOD_NS), (4, 10), (5, PERIOD_NS + 1)]:
        due = 123 + 25_000_000 + PERIOD_NS * i
        shots.append({
            "due_ns": due, "sent_ns": due + 1, "done_ns": due + elapsed,
            "error": "CRC" if i == 4 else None,
            "capture_id": f"capture-{i}", "workflow_run_id": f"run-{i}",
        })
    return {
        "consistent": False, "phase_ms": {"A": 25},
        "windows": {"first": {
            "origin_ns": 123, "planned_cycles": 6, "schedule_errors": [],
            "load_ok": False, "subscribed": True, "planned": 6, "sent": 4,
            "late": 2, "on_time": 1, "errors": 1, "busy": 1, "expired": 1,
        }},
        "lanes": {"A": {"first": {
            "shots": shots, "planned": 6, "sent": 4, "skipped_busy": 1,
            "skipped_late": 1, "validated_and_acked": 3, "mismatches": 0,
        }}},
    }


class RecoveryTest(unittest.TestCase):
    """校验每路计划、身份和离线文件边界。"""

    def test_next_plan_is_not_next_call(self):
        """未发、失败和窗尾均不能算下一计划成功。"""
        window = analyze(_report())["windows"]["first"]
        self.assertFalse(window["load_ok"])
        lane = window["lanes"]["A"]
        self.assertEqual(lane["after_late"], {
            "next_plan": {"busy": 1, "end": 1},
            "next_available": {"expired": 1, "end": 1},
            "next_sent": {"on_time": 1, "end": 1},
        })
        self.assertEqual(lane["max_consecutive_missed"], 3)
        self.assertEqual(lane["trailing_missed"], 2)
        self.assertEqual(lane["unresolved_late"], 1)
        self.assertEqual(lane["unique_capture_ids"], 3)
        self.assertEqual(lane["unique_workflow_run_ids"], 3)

    def test_corrupt_plan_or_ack(self):
        """拒绝重复计划、错位计划和 ACK 数量不符。"""
        for offset in (0, 1, PERIOD_NS):
            report = _report()
            shots = report["lanes"]["A"]["first"]["shots"]
            shots[1]["due_ns"] = shots[0]["due_ns"] + offset
            with self.assertRaisesRegex(ValueError, "计划重复"):
                analyze(report)
        report = _report()
        report["lanes"]["A"]["first"]["validated_and_acked"] = 4
        with self.assertRaisesRegex(ValueError, "ACK"):
            analyze(report)

    def test_repeated_identity_across_lanes(self):
        """相机号不同也不能把前一路的结果当成本路成功帧。"""
        report = _report()
        report["phase_ms"]["B"] = report["phase_ms"]["A"]
        report["lanes"]["B"] = deepcopy(report["lanes"]["A"])
        with self.assertRaisesRegex(ValueError, "capture_id"):
            analyze(report)
        report["field_cadence"] = True
        with self.assertRaisesRegex(ValueError, "固定四路相位"):
            analyze(report)

    def test_repeated_identity_across_windows(self):
        """相同路的成功调用跨窗仍须唯一。"""
        for key in ("capture_id", "workflow_run_id"):
            report = _report()
            lane = report["lanes"]["A"]
            lane["second"] = deepcopy(lane["first"])
            report["windows"]["second"] = deepcopy(report["windows"]["first"])
            for shot in lane["second"]["shots"]:
                for field in ("capture_id", "workflow_run_id"):
                    if field != key:
                        shot[field] += "-second"
            with self.assertRaisesRegex(ValueError, key):
                analyze(report)

    def test_multiple_reports(self):
        """独立报告允许重用编号，按输入顺序写入新文件。"""
        with TemporaryDirectory() as directory:
            paths = [str(Path(directory) / name) for name in ("a.json", "b.json")]
            for path in paths:
                Path(path).write_text(json.dumps(_report()), encoding="utf-8")
            output = Path(directory) / "summary.json"
            args = [*paths, "--output", str(output)]
            main(args)
            results = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual([result["path"] for result in results], paths)
            with self.assertRaises(FileExistsError):
                main(args)
