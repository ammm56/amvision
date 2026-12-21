"""仅测 25 MP Mono8 从模拟 SDK 保存为独立原图的成本，不代替四路工作流验收。"""

import argparse
import json
import os
import tempfile
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import psutil

from tests.hikrobot_mvs_camera import TimedCamera
from tests.hikrobot_mvs_package import MvsDevice
from tests.node_pack_camera_cadence import _ms


def measure(root: Path) -> dict:
    """在同一设备上按 ABBA 交替，归还后逐像素验证，测量区间只包含 _copy。"""
    (root / "frame-size").write_text("25mp", encoding="utf-8")
    (root / "buffer-events").touch()
    with patch.dict(os.environ, AMVAR_MVS_STATE_DIR=str(root)):
        camera = TimedCamera()
    device = MvsDevice(camera.binding, camera)
    process = psutil.Process()
    records = []
    for index, reuse in enumerate((False, True) + (False, True, True, False) * 25):
        camera.shots.append(dict(camera.values))
        frame = SimpleNamespace()
        if camera.MV_CC_GetImageBuffer(frame, 10):
            raise RuntimeError("模拟取帧失败")
        try:
            before = getattr(process.memory_info(), "num_page_faults", None)
            start = perf_counter_ns()
            image, meta = device._copy(frame, camera.values, transient_gray=reuse)
            elapsed = perf_counter_ns() - start
            after = getattr(process.memory_info(), "num_page_faults", None)
        finally:
            camera.MV_CC_FreeImageBuffer(frame)
        if (
            meta["frame_number"] != str(index + 1)
            or image.flags.writeable or image.shape != (5120, 5120)
            or not np.all(image == index + 1)
        ):
            raise RuntimeError("SDK 归还后整帧像素或帧号不符")
        del image
        if index >= 2:
            records.append({
                "reuse": reuse, "ns": elapsed,
                "faults": None if before is None else after - before,
            })
    return {
        "records": records,
        "before": _ms(r["ns"] for r in records if not r["reuse"]),
        "after": _ms(r["ns"] for r in records if r["reuse"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    temp = Path(__file__).resolve().parents[1] / ".tmp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp, prefix="camera-copy-") as folder:
        report = measure(Path(folder))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(report["before"], report["after"])
