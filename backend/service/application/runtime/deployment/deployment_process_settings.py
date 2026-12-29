"""deployment 进程监督器共享配置。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from backend.service.application.runtime.device_leases import (
    DeviceLeaseProviderConfig,
)


class DeploymentProcessSupervisorConfig(BaseModel):
    """描述 deployment 进程监督器配置。

    字段：
    - auto_restart：deployment 进程异常退出后是否自动拉起。
    - monitor_interval_seconds：监督线程巡检 deployment 进程状态的间隔秒数。
    - startup_timeout_seconds：启动 deployment 子进程后等待 runtime 加载完成并返回 ready 响应的最长秒数。
    - request_timeout_seconds：父进程等待推理、reset 等普通业务操作返回的最长秒数。
    - shutdown_timeout_seconds：停止 deployment 进程时等待优雅退出的最长秒数。
    - max_running_process_count：当前 backend-service 进程内允许同时运行的独立 deployment 子进程总数。
    - operator_thread_count：部署算子线程数。auto 按模型、设备与实例数选择，整数为显式配置。
    - warmup_dummy_inference_count：部署未指定时的预热次数。留空按设备和实例数选择。
    - warmup_dummy_image_size：dummy infer 使用的最小图片尺寸，格式为 width、height 二元组。
    - keep_warm_enabled：是否默认启用 keep-warm 后台线程。
    - keep_warm_interval_seconds：keep-warm 连续 dummy infer 的最小间隔秒数。
    - keep_warm_yield_timeout_seconds：真实请求等待 keep-warm 当前一轮 dummy infer 让出的最长秒数。
    - tensorrt_pinned_output_buffer_enabled：TensorRT 输出 host buffer 是否默认启用 pinned memory。
    - tensorrt_pinned_output_buffer_max_bytes：允许使用 pinned output host buffer 的最大字节数；超过后自动回退 pageable memory。
    - device_leases：PyTorch/TensorRT CUDA deployment 常驻 shared reservation 配置。
    """

    auto_restart: bool = True
    monitor_interval_seconds: float = 0.5
    startup_timeout_seconds: float = Field(default=180.0, gt=0.0)
    request_timeout_seconds: float = 30.0
    shutdown_timeout_seconds: float = 5.0
    max_running_process_count: int = Field(default=32, ge=1)
    operator_thread_count: int | Literal["auto"] = "auto"
    warmup_dummy_inference_count: int | None = Field(default=None, ge=0)
    warmup_dummy_image_size: tuple[int, int] = (64, 64)
    keep_warm_enabled: bool = False
    keep_warm_interval_seconds: float = Field(default=0.1, gt=0.0)
    keep_warm_yield_timeout_seconds: float = Field(default=1.0, gt=0.0)
    tensorrt_pinned_output_buffer_enabled: bool = True
    tensorrt_pinned_output_buffer_max_bytes: int = Field(default=8 * 1024 * 1024, ge=0)
    device_leases: DeviceLeaseProviderConfig = Field(
        default_factory=DeviceLeaseProviderConfig
    )
