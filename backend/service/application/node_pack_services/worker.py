"""每代实例只创建一个执行进程。数据通道双向仅使用有长度上限的 JSON。"""

from __future__ import annotations

import importlib
import json
import sys
import threading
import time
from multiprocessing.connection import Connection
from pathlib import Path
from types import ModuleType

MAX_FRAME = 4 * 1024 * 1024


def send(channel: Connection, message: dict) -> None:
    """发送单帧请求或响应，拒绝过大或非 JSON 消息。"""
    data = json.dumps(message, ensure_ascii=False, allow_nan=False).encode()
    if len(data) > MAX_FRAME:
        raise ValueError("服务消息超过大小限制")
    channel.send_bytes(data)


def receive(channel: Connection) -> dict:
    """不反序列化子进程发送的 Python 对象。"""
    value = json.loads(channel.recv_bytes(MAX_FRAME))
    if not isinstance(value, dict):
        raise TypeError("服务消息格式无效")
    return value


class Context:
    """实例身份和串行业务通道。"""

    def __init__(self, identity: dict, channel: Connection, cancelled) -> None:
        """绑定本代身份、单一通道和宿主取消信号。"""
        self.project_id = identity["project_id"]
        self.instance_id = identity["instance_id"]
        self.generation = identity["generation"]
        self._channel = channel
        self._cancel = cancelled
        self._lock = threading.Lock()

    def cancelled(self) -> bool:
        """本代是否正在停止。"""
        return bool(self._cancel.value)

    def call(self, capability: str, request_id: str, payload: dict) -> dict:
        """一次只放行一个请求，调用方负责处理忙或未决。"""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("服务已有在途请求")
        try:
            if self.cancelled():
                raise RuntimeError("服务正在停止")
            send(self._channel, {"capability": capability, "request_id": request_id, "payload": payload})
            while not self.cancelled():
                if self._channel.poll(0.1):
                    reply = receive(self._channel)
                    if "result" in reply:
                        return reply["result"]
                    raise RuntimeError("平台调用未获确认")
            raise RuntimeError("服务正在停止")
        finally:
            self._lock.release()


def run_service(
    identity: dict, paths: list[str], entrypoint: str, config: dict,
    channel: Connection, cancel, ready, gate,
) -> None:
    """登记和持久化完成后才装载本包和依赖，不读取工作目录同名模块。"""
    while not gate.value:
        time.sleep(0.01)
    if cancel.value:
        return
    try:
        sys.dont_write_bytecode = True
        for name in tuple(sys.modules):
            if name.startswith("custom_nodes."):
                del sys.modules[name]
        namespace = ModuleType("custom_nodes")
        namespace.__path__ = [str(Path(path).parent) for path in paths]
        sys.modules["custom_nodes"] = namespace
        module, factory = entrypoint.split(":")
        service = getattr(importlib.import_module(module), factory)(
            Context(identity, channel, cancel), config
        )
        try:
            service.start()
            while not cancel.value:
                if service.get_health() is not True:
                    raise RuntimeError("服务未就绪")
                ready.value = (ready.value + 1) % 256
                for _ in range(10):
                    if cancel.value:
                        break
                    time.sleep(0.05)
        finally:
            service.stop()
    except BaseException:  # noqa: BLE001 - 子进程边界统一脱敏，禁止透传包异常
        # 避免异常字符串把实例配置写入宿主日志。
        raise SystemExit(1) from None
    finally:
        channel.close()
