"""视觉模型 torch device 解析和 CUDA 推理设置。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .values import NodeError


def resolve_execution_device_name(
    *, torch_module: Any, requested_device_name: str
) -> str:
    """解析 视觉模型 PyTorch 执行使用的 device 名称。

    参数：
    - torch_module：当前导入的 torch 模块。
    - requested_device_name：外部请求的 device 名称。

    返回：
    - str：规范化后的 device 名称。
    """

    if requested_device_name == "cpu":
        return "cpu"
    if requested_device_name == "cuda":
        requested_device_name = "cuda:0"
    if requested_device_name.startswith("cuda:"):
        if not torch_module.cuda.is_available():
            raise NodeError(
                "当前环境没有可用 CUDA device",
                details={"device_name": requested_device_name},
            )
        raw_index = requested_device_name.split(":", 1)[1]
        if not raw_index.isdigit():
            raise NodeError(
                "device_name 必须是 cpu、cuda 或 cuda:<index>",
                details={"device_name": requested_device_name},
            )
        device_index = int(raw_index)
        available_count = int(torch_module.cuda.device_count())
        if device_index >= available_count:
            raise NodeError(
                "请求的 CUDA device 不存在",
                details={
                    "device_name": requested_device_name,
                    "available_gpu_count": available_count,
                },
            )
        return requested_device_name
    raise NodeError(
        "device_name 必须是 cpu、cuda 或 cuda:<index>",
        details={"device_name": requested_device_name},
    )


def enable_pytorch_cuda_inference_fast_path(
    *, torch_module: Any, device_name: str
) -> None:
    """按需打开 视觉模型 CUDA 推理常用加速设置。"""

    if not device_name.startswith("cuda"):
        return
    cudnn_module = getattr(torch_module.backends, "cudnn", None)
    if cudnn_module is not None:
        cudnn_module.benchmark = True
    if hasattr(torch_module, "set_float32_matmul_precision"):
        torch_module.set_float32_matmul_precision("high")


def pretrained_root() -> Path:
    """使用同目录宿主的预训练资源目录，独立包不能按自身安装深度猜测。"""
    import os

    root = os.environ.get("AMVAR_PRETRAINED_ROOT")
    if not root:
        raise NodeError("请由宿主指定 AMVAR_PRETRAINED_ROOT")
    return Path(root)


def decode_image_bytes_to_matrix(
    *,
    cv2_module,
    np_module,
    image_bytes,
    image_payload,
    imdecode_flags,
    error_message,
    copy_raw=False,
):
    """将宿主签发的编码图片或紧密排列的原始像素转换为模型 BGR 输入。"""
    buffer = np_module.frombuffer(image_bytes, dtype=np_module.uint8)
    if (
        not isinstance(image_payload, dict)
        or image_payload.get("media_type") != "image/raw"
    ):
        matrix = cv2_module.imdecode(buffer, imdecode_flags)
        if matrix is None:
            raise NodeError(error_message)
        return matrix
    fmt = image_payload.get("pixel_format")
    shape = tuple(image_payload.get("shape", ()))
    if (
        image_payload.get("dtype") != "uint8"
        or not shape
        or any(type(v) is not int or v <= 0 for v in shape)
    ):
        raise NodeError(error_message)
    if fmt == "gray8" and len(shape) == 2 and image_payload.get("layout") == "HW":
        return cv2_module.cvtColor(buffer.reshape(shape), cv2_module.COLOR_GRAY2BGR)
    if (
        fmt in ("rgb24", "bgr24")
        and len(shape) == 3
        and shape[2] == 3
        and image_payload.get("layout") == "HWC"
    ):
        pixels = buffer.reshape(shape)
        if copy_raw:
            pixels = pixels.copy()
        return (
            cv2_module.cvtColor(pixels, cv2_module.COLOR_RGB2BGR)
            if fmt == "rgb24"
            else pixels
        )
    raise NodeError(error_message)
