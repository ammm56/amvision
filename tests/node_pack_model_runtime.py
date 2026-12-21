"""受管 SDK 的大图生成与 CPU 分类节点。包内只依赖已声明模块。"""

from functools import lru_cache
from hashlib import sha256
from time import perf_counter

import numpy as np
import onnxruntime as ort

from amvar_node_sdk import ImageOutput

MODEL = b""
# 名称、左上角、红色值、类别表、缺陷阈值。最后一组只交换类别表。
CASES = (
    ("below", 0, 0, 127, ("OK", "NG"), 0.5),
    ("tie", 4992, 0, 128, ("OK", "NG"), 0.5),
    ("above", 0, 4992, 129, ("OK", "NG"), 0.5),
    ("empty", 4992, 4992, 129, ("OK", "NG"), 0.99),
    ("remap", 2496, 2496, 129, ("NG", "OK"), 0.5),
)


def frame():
    """生成紧密排列 BGR24 原图，四角和中央各有一个 8×8 样本。"""
    matrix = np.zeros((5000, 5000, 3), np.uint8)
    for _, x, y, red, _, _ in CASES:
        matrix[y : y + 8, x : x + 8] = [9, 57, red]
    return matrix


@lru_cache(maxsize=1)
def session(model):
    """按固定 ONNX 字节延迟创建单线程 CPU 会话。"""
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    return ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])


def summarize(name, roi, tensor, output, categories, threshold):
    """记录每个 ROI 的原始输入、模型输出和经过阈值筛选的缺陷。"""
    if not np.isfinite(tensor).all() or not np.isfinite(output).all():
        raise ValueError("非有限张量")
    defects = [i for i, label, p in categories if label == "NG" and p >= threshold]
    return {
        "name": name,
        "roi": sha256(roi.tobytes()).hexdigest(),
        "tensor": sha256(tensor.tobytes()).hexdigest(),
        "shape": list(tensor.shape),
        "dtype": str(tensor.dtype),
        "raw": output.tolist(),
        "categories": categories,
        "defects": defects,
        "decision": "NG" if defects else "OK",
    }


def predict(matrix, model):
    """在同一张图中逐块验证 BGR 转 RGB、ImageNet 归一化和二分类。"""
    runtime = session(model)
    started = perf_counter()
    digest = sha256(matrix).hexdigest()
    timing = {
        "hash": (perf_counter() - started) * 1000,
        "pre": 0.0,
        "infer": 0.0,
        "post": 0.0,
    }
    rows = []
    for name, x, y, _, labels, threshold in CASES:
        start = perf_counter()
        roi = matrix[y : y + 8, x : x + 8]
        rgb = roi[..., ::-1].astype(np.float32) / 255
        rgb -= np.array([0.485, 0.456, 0.406], np.float32)
        rgb /= np.array([0.229, 0.224, 0.225], np.float32)
        tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None])
        before = perf_counter()
        output = runtime.run(None, {"image": tensor})[0]
        after = perf_counter()
        categories = [
            [int(i), labels[i], round(float(output[0, i]), 6)]
            for i in np.argsort(output[0])[::-1]
        ]
        rows.append(summarize(name, roi, tensor, output, categories, threshold))
        timing["pre"] += (before - start) * 1000
        timing["infer"] += (after - before) * 1000
        timing["post"] += (perf_counter() - after) * 1000
    return {"image": digest, "rows": rows, "ms": timing}


def source(request):
    """经 SDK 的输出复制边界交付整张图。"""
    request.control.checkpoint()
    return {"image": ImageOutput(5000, 5000, "BGR24", memoryview(frame()).cast("B"))}


def execute(request):
    """只在调用期间借用图像视图。"""
    image = request.inputs["image"]
    if (image.pixel_format, image.width, image.height) != ("BGR24", 5000, 5000):
        raise ValueError("图像规格变化")
    matrix = np.frombuffer(image.pixels, np.uint8).reshape(5000, 5000, 3)
    return {"result": predict(matrix, MODEL)}


def register(context):
    """登记源节点和推理节点。"""
    context.register_python_callable("custom.example.frame", source)
    context.register_python_callable("custom.example.inspect", execute)
