"""异常模型选轮、标定、评估和部署使用相同的 FP32 前向精度。"""

from contextlib import AbstractContextManager, nullcontext


def anomaly_inference_precision(device_type: str) -> AbstractContextManager[None]:
    """CUDA 禁用 TF32 舍入，离开前向作用域时恢复调用进程的原设置。"""
    if device_type != "cuda":
        return nullcontext()

    # 与 PatchCore 共用同一个可重入锁，防止并发会话交错恢复进程级设置。
    from backend.service.application.models.anomalib_core.models.image.patchcore_precision import (
        patchcore_precision,
    )

    return patchcore_precision()
