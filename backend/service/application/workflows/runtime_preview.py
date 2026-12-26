"""Runtime 预览的单次显示交接；独立于业务响应，无历史和待发送队列。"""

from __future__ import annotations

import asyncio
import math
import socket
import struct
from collections.abc import Callable
from threading import Event, Lock, Thread
from typing import Any

from pydantic_core import to_json

from backend.contracts.errors import ErrorContract
from amvar_node_sdk.cloud.contracts.point_cloud_preview import (
    CLOUD_PREVIEW_FAILURE_REASONS,
)
from backend.contracts.workflows.workflow_graph import NodeDefinition
from backend.service.application.public_errors import build_error_contract
from backend.service.application.workflows.preview_priority import (
    preview_thread_priority,
)

PREVIEW_CAPTURE_KEY = "_runtime_preview_capture"
RUNTIME_PREVIEW_IDLE = object()
PREVIEW_FORMAT = "amvision.workflow-runtime-preview.v1"
MAX_PREVIEW_BYTES = 64 * 1024 * 1024
MAX_PREVIEW_VALUES = 100_000
PREVIEW_TYPES = frozenset(
    {
        "image-preview",
        "value-preview",
        "table-preview",
        "gallery-preview",
        "value-display",
        "point-cloud-preview",
    }
)


class RuntimePreviewUnavailableError(ValueError):
    """当前 Worker 的预览通道不可用。"""


class RuntimePreviewCapacityError(ValueError):
    """当前 Worker 的预览连接已经达到固定上限。"""


class _DisplayLimit(ValueError):
    """显示副本超过限制，不影响业务执行。"""

    def __init__(self, code: str, **details: int) -> None:
        """只保留容量诊断，不记录点云或业务内容。"""
        super().__init__(code)
        self.details = details


def cloud_sample_values(value: object) -> int:
    """已声明点云显示的采样数组单独计数，普通元数据仍受原结构上限保护。

    只接纳与显示点数一一对应的有限标量，不把任意嵌套 JSON 当作点数据。
    字节预算、会话内存预算和节点点云策略保持原值。
    """
    if not isinstance(value, dict) or value.get("type") != "point-cloud-preview":
        return 0
    if value.get("format_id") != "amvision.point-cloud-preview.v1":
        raise _DisplayLimit("preview_not_json")
    geometry = value.get("geometry")
    if geometry is None:
        return 0
    if not isinstance(geometry, dict) or not isinstance(
        geometry.get("planes"), (list, tuple)
    ):
        raise _DisplayLimit("preview_not_json")
    count = value.get("display_point_count")
    if type(count) is not int or count < 0:
        raise _DisplayLimit("preview_not_json")
    total = 0
    for plane in geometry["planes"]:
        if not isinstance(plane, dict):
            raise _DisplayLimit("preview_not_json")
        samples = plane.get("samples")
        if samples is None:
            continue
        if not isinstance(samples, dict):
            raise _DisplayLimit("preview_not_json")
        classes, residuals = samples.get("classes"), samples.get("residuals")
        if (
            not isinstance(classes, (list, tuple))
            or not isinstance(residuals, (list, tuple))
            or len(classes) != count
            or len(residuals) != count
        ):
            raise _DisplayLimit("preview_not_json")
        total += 2 * count
        if total * 32 > MAX_PREVIEW_BYTES:
            raise _DisplayLimit("preview_size_limit")
        for kind, residual in zip(classes, residuals):
            if (
                type(kind) is not int
                or kind not in (0, 1, 2)
                or residual is not None
                and (
                    type(residual) not in (int, float)
                    or not math.isfinite(residual)
                    or kind == 0
                )
            ):
                raise _DisplayLimit("preview_not_json")
    return total + _curve_sample_values(
        geometry, available=MAX_PREVIEW_BYTES - total * 32
    )


def _curve_sample_values(geometry: dict, *, available: int) -> int:
    """完整曲线及逐点拟合证据沿用字节预算，不豁免任意嵌套元数据。"""
    curves = geometry.get("curves", ())
    if not isinstance(curves, (list, tuple)):
        raise _DisplayLimit("preview_not_json")
    total = 0
    for curve in curves:
        if not isinstance(curve, dict) or curve.get("kind") not in {
            "boundary",
            "line",
            "circle",
        }:
            raise _DisplayLimit("preview_not_json")
        points = curve.get("points")
        count = curve.get("support_point_count")
        if not isinstance(points, (list, tuple)) or (
            points and (type(count) is not int or len(points) != count)
        ):
            raise _DisplayLimit("preview_not_json")
        # 每点包含一个坐标容器和三个有限标量，与 _copy_json 的计数对应。
        total += 4 * len(points)
        if total * 32 > available:
            raise _DisplayLimit("preview_size_limit")
        for point in points:
            if (
                not isinstance(point, (list, tuple))
                or len(point) != 3
                or any(
                    type(v) not in (int, float) or not math.isfinite(v) for v in point
                )
            ):
                raise _DisplayLimit("preview_not_json")
        for key in (
            "profile_kinds",
            "inlier_flags",
            "radial_residuals",
            "fit_weights",
            "angular_sectors",
        ):
            values = curve.get(key)
            if values is None:
                continue
            if not isinstance(values, (list, tuple)) or len(values) != len(points):
                raise _DisplayLimit("preview_not_json")
            total += len(values)
            if total * 32 > available:
                raise _DisplayLimit("preview_size_limit")
            for value in values:
                if key == "inlier_flags":
                    valid = type(value) is bool
                elif key in {"profile_kinds", "angular_sectors"}:
                    valid = (
                        type(value) is int
                        and value >= 0
                        and (key != "profile_kinds" or value <= 3)
                    )
                else:
                    valid = (
                        type(value) in (int, float)
                        and math.isfinite(value)
                        and (key != "fit_weights" or value > 0)
                    )
                if not valid:
                    raise _DisplayLimit("preview_not_json")
    return total


def _copy_json(value: object, budget: list[int], depth: int = 0) -> object:
    """有界复制 JSON 容器，复用不可变字符串；拒绝矩阵、lease 等运行时对象。"""
    budget[1] -= 1
    if depth > 32 or budget[1] < 0:
        raise _DisplayLimit(
            "preview_structure_limit", depth=depth, remaining_values=budget[1]
        )
    if isinstance(value, str):
        size = len(value) if value.isascii() else len(value.encode("utf-8"))
        budget[0] -= size + 8
        result: object = value
    elif value is None or isinstance(value, bool | int) or isinstance(value, float) and math.isfinite(value):
        budget[0] -= 32
        result = value
    elif isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise _DisplayLimit("preview_not_json")
            result[_copy_json(key, budget, depth + 1)] = _copy_json(
                item, budget, depth + 1
            )
    elif isinstance(value, list | tuple):
        # 大量采样标量逐个递归会阻塞生产调用。先固定快照，再按原规则校验和扣费。
        if (
            type(value) in (list, tuple) and depth < 32
            and 256 <= len(value) <= min(budget[1], budget[0] // 32)
        ):
            samples = list(value)
            if len(samples) <= min(budget[1], budget[0] // 32) and all(
                item is None or type(item) is int
                or (type(item) is float and math.isfinite(item))
                for item in samples
            ):
                budget[0] -= len(samples) * 32
                budget[1] -= len(samples)
                return samples
        result = [_copy_json(item, budget, depth + 1) for item in value]
    else:
        raise _DisplayLimit("preview_not_json")
    if budget[0] < 0:
        raise _DisplayLimit("preview_size_limit")
    return result


def _copy_preview(payload: dict, budget: list[int]) -> dict:
    """三维证据按已声明的逐项契约计数，总字节和单项深度限制不变。"""
    evidence = preview_measurements(payload)
    if evidence is None:
        return _copy_json(payload, budget)
    from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d

    copied = _copy_json(
        {k: v for k, v in payload.items() if k != "measurements"}, budget
    )
    header = _copy_json({k: v for k, v in evidence.items() if k != "items"}, budget, 1)
    items = []
    for item in evidence["items"]:
        item_budget = [budget[0], MAX_PREVIEW_VALUES]
        items.append(_copy_json(item, item_budget, 3))
        budget[0] = item_budget[0]
    header["items"] = items
    # 只接受现有强类型测量，不借此扩大普通 metadata 或其他显示的结构限额。
    try:
        MeasurementEvidence3d.model_validate(header)
    except ValueError as exc:
        raise _DisplayLimit("preview_not_json") from exc
    copied["measurements"] = header
    return copied


def preview_measurements(payload: object) -> dict | None:
    """编辑器预检与 Runtime 复制共用证据分组边界，不豁免普通 JSON。"""
    if not isinstance(payload, dict) or payload.get("type") != "point-cloud-preview" or "measurements" not in payload:
        return None
    evidence = payload["measurements"]
    if (not isinstance(evidence, dict) or not isinstance(evidence.get("items"), (list, tuple))
            or len(evidence["items"]) > 8192):
        raise _DisplayLimit("preview_not_json")
    return evidence


class RuntimePreviewCapture:
    """一次 Run 的预览副本；同节点循环仅保留最后一个明确调用身份。"""

    def __init__(self) -> None:
        """初始化当前 Run 的记录、容量预算和并行节点互斥锁。"""
        self.records: dict[tuple[str, str], dict[str, object]] = {}
        self.budget = [MAX_PREVIEW_BYTES - 16_384, MAX_PREVIEW_VALUES]
        self.error: ErrorContract | None = None
        self.lock = Lock()
        # 单次交接的原始矩阵单独限额，不能把 request、注册表或设备引用传给发送线程。
        self.image_bytes_left = MAX_PREVIEW_BYTES
        self.images: dict[str, tuple[Any, Callable]] = {}

    def defer_image(self, node_id: str, snapshot: Callable, encode: Callable) -> bool:
        """为末端显示保留独立快照。snapshot 接收剩余字节，encode 仅在发送线程调用。"""
        with self.lock:
            if self.error:
                return True
            try:
                matrix = snapshot(self.image_bytes_left)
                if matrix is None:
                    return False
                if matrix.nbytes > self.image_bytes_left:
                    raise OverflowError
                self.image_bytes_left -= matrix.nbytes
                self.images[node_id] = (matrix, encode)
            except (OverflowError, MemoryError):
                self.error = _build_display_error("preview_size_limit")
                self.records.clear()
                self.images.clear()
            return True

    def capture(
        self,
        *,
        node_id: str,
        definition: NodeDefinition,
        outputs: dict[str, object],
        invocation_id: str,
        duration_ms: float,
    ) -> None:
        """仅复制声明 ui.preview 的显示端口，不读取图片源或修改节点输出。"""
        if "ui.preview" not in definition.capability_tags:
            return
        with self.lock:
            if self.error:
                return
            try:
                for port in definition.output_ports:
                    payload = outputs.get(port.name)
                    if (
                        not isinstance(payload, dict)
                        or payload.get("type") not in PREVIEW_TYPES
                    ):
                        continue
                    if (
                        payload.get("type") == "point-cloud-preview"
                        and payload.get("reason") in CLOUD_PREVIEW_FAILURE_REASONS
                    ):
                        raise _DisplayLimit(payload["reason"])
                    budget = [
                        self.budget[0],
                        self.budget[1] + cloud_sample_values(payload),
                    ]
                    copied = _copy_preview(payload, budget)
                    self.budget[:] = budget
                    # 图像交互编辑仅属于编辑画布；运行画布不能改参数。
                    copied.pop("interaction", None)
                    if copied.get("type") == "gallery-preview" and isinstance(
                        copied.get("items"), list
                    ):
                        for item in copied["items"]:
                            if isinstance(item, dict):
                                item.pop("interaction", None)
                    self.records[(node_id, port.name)] = {
                        "node_id": node_id,
                        "node_type_id": definition.node_type_id,
                        "output_port": port.name,
                        "invocation_id": invocation_id,
                        "duration_ms": duration_ms,
                        "payload": copied,
                    }
            except Exception as exc:  # noqa: BLE001 - 单帧显示错误不能改变生产执行结果。
                self.records.clear()
                self.images.clear()
                code = (
                    str(exc)
                    if isinstance(exc, _DisplayLimit)
                    else "preview_copy_failed"
                )
                self.error = _build_display_error(
                    code,
                    details=exc.details if isinstance(exc, _DisplayLimit) else None,
                )


def _render_displays(payload: dict[str, Any]) -> bytes:
    """仅在显示线程生成内联图像，错误、超限均不触发业务调用或关闭后续预览。"""
    images = payload.pop("_images", {})
    try:
        for record in payload["displays"]:
            image = images.pop(record["node_id"], None)
            if image is not None:
                matrix, encode = image
                record["payload"]["image"] = encode(matrix)
                # 编码结束就归还快照，不让最后一张原图跨过 JSON 序列化。
                del image, matrix
        data = to_json(payload)
        if len(data) <= MAX_PREVIEW_BYTES:
            return data
        reason = "preview_size_limit"
    except Exception:  # noqa: BLE001 - 编码器故障只隔离当前显示帧。
        reason = "preview_copy_failed"
    payload["displays"] = []
    payload["display_error"] = _build_display_error(reason).model_dump(mode="json")
    return to_json(payload)


class PreviewDemand:
    """父进程在订阅锁内单写，Worker 仅读取最新一位，不等待也不累计通知。"""

    def __init__(self, context) -> None:
        """只传一字节共享内存，预览采样不依赖跨进程信号量句柄。"""
        self._flag = context.RawValue("b", 0)

    def set(self) -> None:
        """有页面可以接收下一帧。"""
        self._flag.value = 1

    def clear(self) -> None:
        """无订阅或全部页面忙碌，跳过采样。"""
        self._flag.value = 0

    def is_set(self) -> bool:
        """与订阅切换并发时允许略过一帧，不参与业务执行准入。"""
        return bool(self._flag.value)


class RuntimePreviewSender:
    """Worker 独立发送线程，最多一份正在收集/发送的 Run，不等待空位。"""

    def __init__(self, channel: socket.socket, observed: Any) -> None:
        """channel 是专用 socket；observed 是父进程维护的订阅信号。"""
        self.channel = channel
        self.channel.settimeout(2.0)
        self.observed = observed
        self.lock = Lock()
        self.wake = Event()
        self.stopped = Event()
        self.busy = False
        self.payload: dict[str, object] | None = None
        self.thread: Thread | None = None

    def begin(self) -> RuntimePreviewCapture | None:
        """仅观察者存在且当前没有在途数据时捕获本次显示。"""
        if self.stopped.is_set() or not self.observed.is_set():
            return None
        with self.lock:
            if self.busy:
                return None
            self.busy = True
            if self.thread is None:
                self.thread = Thread(
                    target=self._run, name="runtime-preview-send", daemon=True
                )
                try:
                    self.thread.start()
                except RuntimeError:
                    self.thread = None
                    self.stopped.set()
                    self.busy = False
                    return None
        return RuntimePreviewCapture()

    def finish(
        self, capture: RuntimePreviewCapture, identity: dict[str, object]
    ) -> None:
        """业务响应已交接后移交本次副本，不进行 JSON 编码或网络等待。"""
        with self.lock:
            # 独占交接，取消订阅或中途编码失败时也不在采集对象中保留原图。
            images, capture.images = capture.images, {}
            if self.stopped.is_set() or not self.observed.is_set():
                self.busy = False
                return
            self.payload = {
                "format_id": PREVIEW_FORMAT,
                **identity,
                "displays": list(capture.records.values()),
                "_images": images,
                "display_error": (
                    capture.error.model_dump(mode="json")
                    if capture.error is not None
                    else None
                ),
            }
            self.wake.set()

    @preview_thread_priority()
    def _run(self) -> None:
        """在独立通道串行发送当前帧；失败只终止显示通道。"""
        try:
            while not self.stopped.is_set():
                self.wake.wait()
                self.wake.clear()
                with self.lock:
                    payload, self.payload = self.payload, None
                if payload is None:
                    continue
                try:
                    if self.observed.is_set():
                        data = _render_displays(payload)
                        self.channel.sendall(struct.pack("!I", len(data)))
                        self.channel.sendall(data)
                        del data
                finally:
                    payload = None
                    with self.lock:
                        self.busy = False
        except (OSError, ValueError, TypeError):
            self.stopped.set()
        finally:
            self.stopped.set()
            self.channel.close()

    def close(self) -> None:
        """终止显示通道和线程，释放当前副本。"""
        self.stopped.set()
        self.wake.set()
        try:
            self.channel.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.channel.close()
        if self.thread is not None:
            self.thread.join(timeout=3.0)
        self.payload = None


class RuntimePreviewSubscription:
    """单个 WebSocket 的在途交接；发送期间的新帧直接略过。"""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        """on_change 在订阅锁外通知通道更新 Worker 的显示需求。"""
        self.on_change = on_change
        self.loop = asyncio.get_running_loop()
        self.lock = Lock()
        self.waiter: asyncio.Future[str | None] | None = None
        self.busy = False
        self.closed = False

    def ready(self) -> bool:
        """首次订阅可捕获，交付后须等下次接收才恢复。"""
        with self.lock:
            return not self.closed and not self.busy

    async def receive(self) -> str | None:
        """等待下一帧；上次发送完成后才重新允许交接。"""
        with self.lock:
            if self.closed:
                return None
            self.busy = False
            self.waiter = self.loop.create_future()
            waiter = self.waiter
            notify = self.on_change
        if notify is not None:
            notify()
        try:
            return await waiter
        finally:
            # 超时或取消不应让已无接收方的 Worker 一直编码。
            with self.lock:
                if self.waiter is waiter:
                    self.waiter = None
                    self.busy = True
                    notify = self.on_change
                else:
                    notify = None
            if notify is not None:
                notify()

    def offer(self, text: str) -> None:
        """接收线程直接尝试交给一个就绪的 WebSocket，不排队。"""
        with self.lock:
            if self.closed or self.busy:
                return
            self.busy = True
            waiter, self.waiter = self.waiter, None
        if waiter is None:
            return
        try:
            self.loop.call_soon_threadsafe(self._deliver, waiter, text)
        except RuntimeError:
            self.close()

    def _deliver(self, waiter: asyncio.Future[str | None], text: str | None) -> None:
        """只在原事件循环中完成 waiter，关闭后不再交付旧内容。"""
        if not waiter.done():
            waiter.set_result(None if self.closed else text)

    def close(self) -> None:
        """断开时释放等待者；幂等且可由接收线程调用。"""
        with self.lock:
            self.closed = True
            self.on_change = None
            waiter, self.waiter = self.waiter, None
        if waiter is not None:
            try:
                self.loop.call_soon_threadsafe(self._deliver, waiter, None)
            except RuntimeError:
                pass


class RuntimePreviewChannel:
    """父进程专用接收通道；订阅随 worker generation 关闭，不跨版本复用。"""

    def __init__(self, channel: socket.socket, observed: Any) -> None:
        """保存 socket、共享订阅信号和有界客户端集合。"""
        self.channel = channel
        self.observed = observed
        self.lock = Lock()
        self.subscriptions: set[RuntimePreviewSubscription] = set()
        self.closed = False
        self.thread = Thread(
            target=self._run, name="runtime-preview-receive", daemon=True
        )
        try:
            self.thread.start()
        except RuntimeError:
            # 观察线程启动失败只关闭观察能力，不使已启动的业务 worker 失效。
            self._disconnect()
            self.channel.close()

    def subscribe(self) -> RuntimePreviewSubscription:
        """只订阅当前 worker，最多 16 个连接，不启动或重启 Runtime。"""
        with self.lock:
            if self.closed:
                raise RuntimePreviewUnavailableError("runtime_preview_unavailable")
            if len(self.subscriptions) >= 16:
                raise RuntimePreviewCapacityError("runtime_preview_capacity_exceeded")
            subscription = RuntimePreviewSubscription(self._refresh_demand)
            self.subscriptions.add(subscription)
            self.observed.set()
            return subscription

    def unsubscribe(self, subscription: RuntimePreviewSubscription) -> None:
        """移除订阅；最后一个页面关闭后取消 Worker 捕获信号。"""
        subscription.close()
        with self.lock:
            self.subscriptions.discard(subscription)
        self._refresh_demand()

    def _refresh_demand(self) -> None:
        """所有页面都在发送或等待确认时，直接略过后续 Run 的显示快照与编码。"""
        with self.lock:
            if not self.closed and any(s.ready() for s in self.subscriptions):
                self.observed.set()
            else:
                self.observed.clear()

    def _read(self, count: int) -> bytearray:
        """读取一帧的指定长度；EOF 立即退出，不截断后接着读下一帧。"""
        data = bytearray(count)
        view = memoryview(data)
        offset = 0
        while offset < count:
            received = self.channel.recv_into(view[offset:])
            if received == 0:
                raise EOFError
            offset += received
        return data

    def _run(self) -> None:
        """独立线程收帧和扇出，不使用业务响应/超时控制通道。"""
        try:
            while True:
                size = struct.unpack("!I", self._read(4))[0]
                if size > MAX_PREVIEW_BYTES:
                    raise ValueError("preview_size_limit")
                text = self._read(size).decode("utf-8")
                with self.lock:
                    subscriptions = tuple(self.subscriptions)
                for subscription in subscriptions:
                    subscription.offer(text)
                self._refresh_demand()
                del text
                subscriptions = ()
        except (OSError, EOFError, ValueError):
            pass
        finally:
            self._disconnect()
            self.channel.close()

    def _disconnect(self) -> None:
        """只关闭显示订阅，不触及 Runtime 的执行状态。"""
        with self.lock:
            self.closed = True
            self.observed.clear()
            subscriptions = tuple(self.subscriptions)
            self.subscriptions.clear()
        for subscription in subscriptions:
            subscription.close()

    def close(self) -> None:
        """停止专用接收线程，主动关闭 socket 解除阻塞读取。"""
        self._disconnect()
        try:
            self.channel.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.channel.close()
        if self.thread.ident is not None:
            self.thread.join(timeout=3.0)


def _build_display_error(code: str, *, details: dict | None = None) -> ErrorContract:
    """按稳定错误码构造显示通道错误。"""

    messages = {
        "preview_copy_failed": "预览数据复制失败",
        "preview_not_json": "预览数据不是有效 JSON",
        "preview_size_limit": "预览数据超过 64 MB 限制",
        "preview_structure_limit": "预览数据结构超过限制",
    }
    return build_error_contract(
        code=code if code in messages else "preview_copy_failed",
        message=messages.get(code, messages["preview_copy_failed"]),
        details=details or {},
    )
