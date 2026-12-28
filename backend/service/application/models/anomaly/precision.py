"""异常模型选轮、标定、评估和部署使用相同的 FP32 前向精度。"""

from contextlib import AbstractContextManager, nullcontext

from backend.service.application.errors import InvalidRequestError
from backend.service.domain.models.anomaly_model_spec import anomaly_runtime_precisions


def require_anomaly_precision(model_type: str, model_scale: str, backend: str, precision: str) -> None:
    """未经验证的精度在创建任务、发布构建及启动历史实例前均拒绝，不自动回退。"""
    allowed = anomaly_runtime_precisions(model_type, model_scale).get(backend.strip().lower(), [])
    if precision.strip().lower() not in allowed:
        raise InvalidRequestError(
            f"{model_type} {model_scale} 暂未通过 {backend} {precision.upper()} 精度验收，请选择已验证的运行配置",
            details={"model_type": model_type, "model_scale": model_scale, "runtime_backend": backend,
                     "runtime_precision": precision, "allowed_precisions": allowed},
        )


def anomaly_inference_precision(device_type: str) -> AbstractContextManager[None]:
    """CUDA 禁用 TF32 舍入，离开前向作用域时恢复调用进程的原设置。"""
    if device_type != "cuda":
        return nullcontext()

    # 与 PatchCore 共用同一个可重入锁，防止并发会话交错恢复进程级设置。
    from backend.service.application.models.anomalib_core.models.image.patchcore_precision import (
        patchcore_precision,
    )

    return patchcore_precision()
