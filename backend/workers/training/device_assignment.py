"""训练任务设备分配与 task_spec 回写。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from backend.service.application.runtime.device_capabilities import (
    check_torch_cuda_kernel,
)
from backend.service.application.runtime.device_leases import (
    DeviceLease,
    DeviceLeaseMode,
    DeviceLeaseProvider,
    DeviceLeaseProviderConfig,
)
from backend.service.application.tasks.task_service import (
    AppendTaskEventRequest,
    SqlAlchemyTaskService,
    TaskExecutionFence,
)
from backend.service.domain.tasks.task_records import TaskRecord
from backend.service.infrastructure.db.session import SessionFactory


@contextmanager
def assigned_training_device(
    *,
    session_factory: SessionFactory,
    task_id: str,
    device_lease_provider: DeviceLeaseProvider | None = None,
    device_lease_config: DeviceLeaseProviderConfig | None = None,
    execution_fence: TaskExecutionFence | None = None,
) -> Iterator[DeviceLease]:
    """为训练任务分配设备，并把本次实际设备写回 task_spec。

    说明：
    - 该函数只在 worker 训练入口使用。
    - 模型 core 仍只读取 task_spec.extra_options.device，不感知租约实现。
    - `auto` / `cuda` 会被解析成具体 `cuda:n`，避免多个训练同时落到 `cuda:0`。
    """

    task_service = SqlAlchemyTaskService(session_factory=session_factory)
    task_record = task_service.get_task(task_id).task
    requested_device = read_requested_training_device(task_record)
    config = device_lease_config
    if config is None:
        from backend.workers.settings import get_backend_worker_settings

        config = get_backend_worker_settings().device_leases
    provider = device_lease_provider or DeviceLeaseProvider.from_config(config)
    with provider.acquire_cuda(
        requested_device,
        mode=DeviceLeaseMode.EXCLUSIVE,
        purpose="training",
        owner_id=task_id,
        timeout_seconds=config.exclusive_acquire_timeout_seconds,
    ) as lease:
        with activate_training_cuda_device(lease):
            write_resolved_training_device(
                task_service=task_service,
                task_record=task_record,
                requested_device=requested_device,
                lease=lease,
                execution_fence=execution_fence,
            )
            yield lease


def read_requested_training_device(task_record: TaskRecord) -> str | None:
    """从 TaskRecord 中读取用户提交的训练设备。"""

    task_spec = dict(task_record.task_spec or {})
    extra_options = task_spec.get("extra_options")
    if isinstance(extra_options, dict):
        requested_device = extra_options.get("requested_device")
        if isinstance(requested_device, str) and requested_device.strip():
            return requested_device
        raw_device = extra_options.get("device")
        if isinstance(raw_device, str) and raw_device.strip():
            return raw_device
    raw_device = task_spec.get("device")
    if isinstance(raw_device, str) and raw_device.strip():
        return raw_device
    return None


def write_resolved_training_device(
    *,
    task_service: SqlAlchemyTaskService,
    task_record: TaskRecord,
    requested_device: str | None,
    lease: DeviceLease,
    execution_fence: TaskExecutionFence | None = None,
) -> None:
    """把实际训练设备写入任务规格与 metadata。"""

    task_spec = dict(task_record.task_spec or {})
    extra_options = task_spec.get("extra_options")
    if not isinstance(extra_options, dict):
        extra_options = {}
    else:
        extra_options = dict(extra_options)

    if "requested_device" not in extra_options:
        extra_options["requested_device"] = requested_device or "auto"
    extra_options["device"] = lease.info.resolved_device
    extra_options["resolved_device"] = lease.info.resolved_device
    task_spec["extra_options"] = extra_options

    metadata = dict(task_record.metadata or {})
    metadata["training_device_assignment"] = {
        **lease.info.to_dict(),
        "waited_seconds": round(lease.info.waited_seconds, 6),
    }
    task_service.update_task_spec_and_metadata(
        task_record.task_id,
        task_spec=task_spec,
        metadata=metadata,
        expected_states=(task_record.state,),
        expected_current_attempt_no=task_record.current_attempt_no,
        fence=execution_fence,
    )
    assignment_event = AppendTaskEventRequest(
            task_id=task_record.task_id,
            attempt_id=execution_fence.attempt_id if execution_fence is not None else None,
            event_type="log",
            message=f"training device assigned: {lease.info.resolved_device}",
            payload={
                "training_device_assignment": metadata["training_device_assignment"]
            },
        )
    if execution_fence is not None:
        task_service.append_task_attempt_event(
            assignment_event,
            fence=execution_fence,
        )
    else:
        task_service.append_task_event(assignment_event)


@contextmanager
def activate_training_cuda_device(
    lease: DeviceLease,
    *,
    torch_module: Any | None = None,
) -> Iterator[None]:
    """把当前线程的 CUDA 默认设备切到本次训练租约设备。

    说明：
    - 训练代码应优先显式使用 `cuda:n`。
    - 这里额外设置 current device，是为了防止第三方或临时 tensor 使用
      `cuda` 默认设备时落回 `cuda:0`。
    """

    cuda_index = lease.info.cuda_index
    if cuda_index is None:
        yield
        return

    torch = torch_module
    if torch is None:
        import torch as torch  # type: ignore[no-redef]

    cuda = getattr(torch, "cuda", None)
    if cuda is None:
        yield
        return

    current_device = getattr(cuda, "current_device", None)
    set_device = getattr(cuda, "set_device", None)
    previous_index = int(current_device()) if callable(current_device) else None
    if callable(set_device):
        set_device(cuda_index)
    try:
        check_torch_cuda_kernel(torch, cuda_index)
        yield
    finally:
        if previous_index is not None and callable(set_device):
            set_device(previous_index)


__all__ = [
    "activate_training_cuda_device",
    "assigned_training_device",
    "read_requested_training_device",
    "write_resolved_training_device",
]
