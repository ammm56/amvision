"""同机交替对照 4 张独立 Mono8 图的编码路径，不含 SDK 和 HTTP。"""

import argparse
import json
from pathlib import Path
from statistics import median
from threading import Barrier, local
from time import perf_counter_ns
from unittest.mock import patch

import cv2
import numpy as np

from backend.nodes.runtime_support import (
    _preview_image_response,
    _PreviewResizeBands,
    _WorkerPreviewEncoder,
    build_inline_preview_from_matrix,
)
from tests.node_pack_soak import _start_now


def compare(size, rounds, *, compare_bands=False):
    """每轮同步放行四路，同一批次轮换串行与同帧并行的先后顺序。"""
    barrier = Barrier(4, timeout=30)
    choices = ("whole", "bands") if compare_bands else ("serial", "parallel")
    mode_for_thread = local()
    plan = _PreviewResizeBands.for_matrix

    def select_plan(matrix, target):
        """只在当前试验进程内切换同一编码器的整幅或分段处理。"""
        return None if mode_for_thread.mode == "whole" else plan(matrix, target)

    def lane(number):
        """一个独立原图及其编码器，返回耗时并逐字节核对整个响应。"""
        matrix = np.full(size, 117 + number, dtype=np.uint8)
        encoder = _WorkerPreviewEncoder()
        samples = {name: [] for name in choices}
        try:
            reference = build_inline_preview_from_matrix(matrix)
            for index in range(rounds + 1):
                modes = choices if index % 2 else choices[::-1]
                for mode in modes:
                    mode_for_thread.mode = mode
                    barrier.wait()
                    start = perf_counter_ns()
                    if mode == "serial":
                        image = build_inline_preview_from_matrix(matrix)
                    else:
                        source, display, scale = encoder.try_encode(matrix)
                        image = _preview_image_response(source, display, size[1], size[0], scale)
                    elapsed = (perf_counter_ns() - start) / 1e6
                    if image != reference:
                        raise ValueError("原图、缩略图或返回元数据发生变化")
                    if index:
                        samples[mode].append(round(elapsed, 3))
            return samples
        except BaseException:
            barrier.abort()
            raise
        finally:
            encoder.close()

    with patch.object(_PreviewResizeBands, "for_matrix", staticmethod(select_plan)):
        calls = [_start_now(lane, n) for n in range(4)]
        rows = [call.result(timeout=60) for call in calls]
    return {
        mode: {"p50": median(values), "max": max(values), "samples": values}
        for mode in choices
        for values in [[value for row in rows for value in row[mode]]]
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--compare-bands", action="store_true", help="同帧并行开启时对照整幅与分段缩放")
    args = parser.parse_args()
    cv2.setNumThreads(1)
    results = {
        str(w): compare((h, w), 8, compare_bands=args.compare_bands)
        for h, w in ((2048, 2448), (5120, 5120))
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(results, stream, indent=2)
    for width, sample in results.items():
        print(width, {key: row["p50"] for key, row in sample.items()})
