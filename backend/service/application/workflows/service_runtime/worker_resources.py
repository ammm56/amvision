"""正式 Workflow Worker 的不可变所有权和长驻资源操作的超期监测。"""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import isfinite
from threading import Lock
from time import monotonic

from pydantic import ValidationError

from backend.contracts.workflows.device_status import (
    RuntimeDeviceAction,
    RuntimeDeviceStatus,
)
from backend.service.application.errors import (
    ResourceConflictError,
    ServiceConfigurationError,
)

# 仅保存每台设备最近一份快照，限制 Worker 心跳和数据库健康摘要体积。
# 每个连接一条状态。逻辑通道及使用者明细走项目设备接口，不向心跳复制每个点位。
MAX_DEVICE_STATUSES = 256


@dataclass(frozen=True, slots=True)
class WorkflowWorkerIdentity:
    """正式进程完成快照校验后构造，不从工作流输入读取。

    workflow_runtime_id 和 workflow_runtime_revision_id 固定运行实例和版本。
    runtime_generation 是部署代次，snapshot_fingerprint 是实际校验通过的快照指纹。
    worker_instance_id 在进程重启时更换，防止同一版本的旧资源被再次使用。
    """

    workflow_runtime_id: str
    workflow_runtime_revision_id: str
    runtime_generation: int
    snapshot_fingerprint: str
    worker_instance_id: str


@dataclass(frozen=True, slots=True)
class _DeviceRegistration:
    """handler 只在本次登记期间有效，重新登记同一回调也会产生新的身份。"""

    handler: Callable[[dict], dict]


@dataclass
class WorkerResourceWatch:
    """跟踪有界操作和本实例发布的状态。心跳不调用资源，也不持有设备锁。"""

    _lock: Lock = field(default_factory=Lock, init=False)
    _active: dict[object, tuple[str, float]] = field(default_factory=dict, init=False)
    _expired: str | None = field(default=None, init=False)
    _failed: bool = field(default=False, init=False)
    _devices: dict[tuple[str, str], RuntimeDeviceStatus] = field(
        default_factory=dict, init=False
    )
    _device_handlers: dict[str, _DeviceRegistration] = field(
        default_factory=dict, init=False, repr=False
    )

    def register_device_handler(
        self, provider: str, handler: Callable[[dict], dict]
    ) -> None:
        """由受信任的资源所有者按提供方登记操作入口，禁止覆盖其他所有者。"""
        if not provider.strip() or len(provider) > 128 or not callable(handler):
            raise ValueError("设备提供方或处理器无效")
        with self._lock:
            if provider in self._device_handlers:
                raise ResourceConflictError("设备提供方已登记")
            self._device_handlers[provider] = _DeviceRegistration(handler)

    def unregister_device_handler(self, provider: str) -> None:
        """注销入口并撤下对应快照，避免新登记的提供方接收旧命令。"""
        with self._lock:
            self._device_handlers.pop(provider, None)
            self._devices = {
                key: value
                for key, value in self._devices.items()
                if value.provider != provider
            }

    def apply_device_action(self, action: dict) -> dict:
        """按状态令牌匹配唯一设备，提供方在自身锁内复核令牌并发布新状态。"""
        request = RuntimeDeviceAction.model_validate(action)
        with self._lock:
            self._require_available(monotonic())
            registration = self._device_handlers.get(request.provider)
            matches = [
                (key, device)
                for key, device in self._devices.items()
                if device.provider == request.provider
                and device.serial_number == request.serial_number
            ]
            if registration is None or len(matches) != 1:
                raise ResourceConflictError("未匹配到唯一设备或提供方已注销")
            key, previous = matches[0]
            if not previous.allows_action(request):
                raise ResourceConflictError("设备状态已变化或当前不允许该操作")

        # 设备线程可能同步发布快照，不能在心跳锁内调用。
        raw = registration.handler(request.model_dump())
        try:
            result = RuntimeDeviceStatus.model_validate(raw)
        except ValidationError as exc:
            raise ServiceConfigurationError("设备维护返回了无效状态") from exc
        if not result.matches_action_result(request):
            raise ServiceConfigurationError("设备操作返回了错误设备或过期状态")
        with self._lock:
            self._require_available(monotonic())
            current = self._devices.get(key)
            if (
                self._device_handlers.get(request.provider) is not registration
                or current is None
                or current.serial_number != request.serial_number
            ):
                raise ResourceConflictError("设备或提供方已撤销或替换")
            # 仅补发尚未发布的结果，不能覆盖后台线程已更新的状态。
            if current is previous:
                self._devices[key] = result
        return result.model_dump(mode="json")

    def publish(
        self, key: str, status: dict[str, object], *, provider: str | None = None
    ) -> bool:
        """按提供方和包内键替换快照。非法状态只撤销已知来源的旧快照。"""
        if not isinstance(key, str) or not 1 <= len(key) <= 256:
            return False
        try:
            value = RuntimeDeviceStatus.model_validate(status)
            if provider is not None and provider != value.provider:
                self.remove(key, provider=provider)
                return False
        except ValidationError:
            source = provider
            if source is None and isinstance(status, dict):
                source = status.get("provider")
            if isinstance(source, str):
                self.remove(key, provider=source)
            return False
        slot = (value.provider, key)
        with self._lock:
            if slot not in self._devices and len(self._devices) >= MAX_DEVICE_STATUSES:
                return False
            self._devices[slot] = value
        return True

    def remove(self, key: str, *, provider: str | None = None) -> None:
        """仅撤下指定提供方的快照。旧调用省略提供方时，键必须唯一。"""
        with self._lock:
            if provider is None:
                matches = [slot for slot in self._devices if slot[1] == key]
                if len(matches) != 1:
                    return
                (provider, _) = matches[0]
            self._devices.pop((provider, key), None)

    def fail(self, name: str) -> None:
        """后台清理失败时沿用超期隔离通道，首个失败保持到进程退出。"""
        with self._lock:
            self._check_deadline(monotonic())
            if self._expired is None:
                self._expired = name[:128] or "resource_cleanup"
                self._failed = True

    def check_available(self) -> None:
        """在业务路径检查资源是否允许复用，不复制设备快照。"""
        with self._lock:
            self._require_available(monotonic())

    def _require_available(self, now: float) -> None:
        """在锁内检查期限和不可恢复的资源错误。"""
        self._check_deadline(now)
        if self._expired is not None:
            raise ServiceConfigurationError(
                "Worker 资源操作超期或清理失败，禁止继续复用"
            )

    @contextmanager
    def operation(self, name: str, timeout_seconds: float):
        """登记操作名及相对期限。心跳已确认超期的实例不再允许新的资源操作。"""
        if not name or not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("资源操作须指定名称和有效时限")
        token = object()
        with self._lock:
            now = monotonic()
            self._require_available(now)
            self._active[token] = (name, now + timeout_seconds)
        try:
            yield
        finally:
            with self._lock:
                # 操作可能在两次心跳之间超期后才返回，移除前也必须检查。
                self._check_deadline(monotonic())
                self._active.pop(token, None)

    def _check_deadline(self, now: float) -> None:
        """在锁内记录最早过期的操作名，now 为单调时钟读数。"""
        if self._active and self._expired is None:
            name, deadline = min(self._active.values(), key=lambda item: item[1])
            if now >= deadline:
                self._expired = name

    def snapshot(self) -> dict[str, object]:
        """超期状态保持到进程退出，避免迟到的正常响应覆盖已观察到的异常。"""
        with self._lock:
            self._check_deadline(monotonic())
            result: dict[str, object] = {
                "active_count": len(self._active),
                "expired_operation": self._expired,
            }
            if self._failed:
                result["failure_kind"] = "resource_failure"
            if self._devices:
                devices = [
                    device.model_dump(mode="json") for device in self._devices.values()
                ]
                if self._expired is not None:
                    for device in devices:
                        device.update(available=False, actions=[], state_token=None)
                result["devices"] = devices
            return result
