"""Workflow Worker 与项目持有进程间的本机控制通道。消息只包含有界 JSON 和缓冲引用。"""

from __future__ import annotations

import json
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from contextlib import suppress
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from amvar_node_sdk.devices import (
    DeviceBusy, DeviceCancelled, DeviceConflict, DeviceError, DeviceFault, DeviceInputError,
    DeviceOutcomeUnknown, DeviceTimeout,
)

class FrameUnavailable(DeviceInputError):
    """最近帧不存在或已过期。只传错误类型，不转发第三方消息。"""

    description = "尚无有效帧或最近帧已过期，请核对采集状态和通道有效期"


_MAX_MESSAGE = 2 * 1024 * 1024
_ERRORS = {kind.__name__: kind for kind in (
    DeviceBusy, DeviceCancelled, DeviceConflict, DeviceFault, DeviceInputError, DeviceOutcomeUnknown, DeviceTimeout,
    FrameUnavailable,
)}
_MESSAGES = {
    "DeviceBusy": "设备忙，请稍后重试",
    "DeviceCancelled": "原操作已取消",
    "DeviceConflict": "设备被占用或使用权已失效",
    "DeviceFault": "项目设备不可用，请核对连接和驱动",
    "DeviceInputError": "设备绑定、通道权限或参数无效",
    "FrameUnavailable": FrameUnavailable.description,
    "DeviceOutcomeUnknown": "设备动作结果未知，请核对设备状态，禁止直接重复执行",
    "DeviceTimeout": "设备操作等待超时，未发送",
}


def _send(pipe, lock, message):
    """同一端点只有一个写入者；控制通道绝不接受 Python 对象反序列化。"""
    content = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(content) > _MAX_MESSAGE:
        raise DeviceInputError("项目资源控制消息过大")
    with lock:
        pipe.send_bytes(content)


def _receive(pipe):
    """读取一帧控制消息。"""
    return json.loads(pipe.recv_bytes(_MAX_MESSAGE))


def _error(kind):
    """驱动的原始异常内容不穿透进程。"""
    return _ERRORS.get(kind, DeviceFault)(_MESSAGES.get(kind, _MESSAGES["DeviceFault"]))


class Client:
    """允许多个执行组分别等待自己的应答，迟到应答不能完成新请求。"""

    def __init__(self, pipe):
        self.pipe = pipe
        self._lock = Lock()
        self._write = Lock()
        self._pending = {}
        self.closed = Event()
        self._reader = Thread(target=self._read, name="workflow-resource-replies", daemon=True)
        self._reader.start()

    def _read(self):
        """按操作号归还回执，连接中断时唤醒所有调用者。"""
        try:
            while not self.closed.is_set():
                if not self.pipe.poll(0.2):
                    continue
                reply = _receive(self.pipe)
                with self._lock:
                    future = self._pending.pop(reply["id"], None)
                if future is not None:
                    future.set_result(reply)
        except (OSError, EOFError, TypeError, KeyError, ValueError):
            pass
        finally:
            self.closed.set()
            with self._lock:
                pending, self._pending = self._pending, {}
            for future in pending.values():
                future.set_result(None)

    def call(self, payload, deadline, cancelled=lambda: False, *, irreversible=False):
        """转交原时限，不为跨进程请求重置超时，不在丢失回执后重发。"""
        if cancelled():
            raise DeviceCancelled("操作已取消")
        if deadline <= monotonic():
            raise DeviceTimeout("调用时限已到")
        operation = uuid4().hex
        future = Future()
        with self._lock:
            if self.closed.is_set():
                raise DeviceFault("项目资源通道已关闭")
            self._pending[operation] = future
        try:
            _send(self.pipe, self._write, {"id": operation, "payload": payload, "deadline": deadline})
            while True:
                try:
                    result = future.result(timeout=min(0.025, max(0, deadline - monotonic())))
                    break
                except TimeoutError:
                    if cancelled() or monotonic() >= deadline:
                        with suppress(OSError, ValueError):
                            _send(self.pipe, self._write, {"cancel": operation})
                        if irreversible:
                            raise _error("DeviceOutcomeUnknown") from None
                        raise _error("DeviceCancelled" if cancelled() else "DeviceTimeout") from None
        except (OSError, ValueError) as exc:
            if isinstance(exc, DeviceError):
                raise
            result = None
        finally:
            with self._lock:
                self._pending.pop(operation, None)
        if result is None:
            raise _error("DeviceOutcomeUnknown" if irreversible else "DeviceFault")
        if result.get("error"):
            raise _error(result["error"])
        return result["value"]

    def close(self):
        """停止接收并唤醒等待者。"""
        self.closed.set()
        self._reader.join(timeout=1)
        self.pipe.close()


def serve(pipe, handler, stop: Event, *, workers=16):
    """有界分发控制消息。取消只撤销未发送的动作，已发动作由持有方结算。"""
    write = Lock()
    lock = Lock()
    pending = {}
    capacity = BoundedSemaphore(workers)

    def respond(message):
        try:
            _send(pipe, write, message)
        except (OSError, ValueError, TypeError):
            stop.set()

    def execute(request, cancel):
        key = request["id"]
        try:
            if cancel.is_set() or stop.is_set():
                raise DeviceCancelled("设备操作已取消")
            if monotonic() >= request["deadline"]:
                raise DeviceTimeout("设备操作时限已到")
            result = handler(request["payload"], request["deadline"], lambda: stop.is_set() or cancel.is_set())
            respond({"id": key, "value": result})
        except DeviceError as exc:
            respond({"id": key, "error": type(exc).__name__})
        except Exception:
            respond({"id": key, "error": "DeviceFault"})
        finally:
            capacity.release()
            with lock:
                pending.pop(key, None)

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="workflow-resource") as executor:
        try:
            while not stop.is_set():
                if not pipe.poll(0.2):
                    continue
                request = _receive(pipe)
                if "cancel" in request:
                    with lock:
                        event = pending.get(request["cancel"])
                        if event is not None:
                            event.set()
                    continue
                if not capacity.acquire(blocking=False):
                    respond({"id": request["id"], "error": "DeviceBusy"})
                    continue
                event = Event()
                with lock:
                    pending[request["id"]] = event
                executor.submit(execute, request, event)
        except (EOFError, OSError, TypeError, ValueError, KeyError):
            pass
        finally:
            stop.set()
            pipe.close()
