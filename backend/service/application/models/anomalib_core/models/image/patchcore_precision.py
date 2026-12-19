"""保持 PatchCore 特征和近邻距离的 FP32 计算精度。"""

from collections.abc import Iterator
from contextlib import contextmanager
from threading import RLock

import torch

# cuDNN 和矩阵精度是进程设置，避免同一进程的多个会话交错恢复。
_precision_lock = RLock()


@contextmanager
def patchcore_precision() -> Iterator[None]:
    """在 CUDA 前向计算期间禁止 TF32 舍入改变最近邻及其加权分数。"""
    with _precision_lock:
        conv = torch.backends.cudnn.conv
        matmul = torch.backends.cuda.matmul
        previous_conv, previous_matmul = conv.fp32_precision, matmul.fp32_precision
        try:
            conv.fp32_precision = "ieee"
            matmul.fp32_precision = "ieee"
            yield
        finally:
            matmul.fp32_precision = previous_matmul
            conv.fp32_precision = previous_conv
