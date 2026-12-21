"""将 MVS 设备断线消息按句柄代次分发，不传递 Python 对象地址。"""

import ctypes
from collections.abc import Callable
from itertools import count
from threading import Lock

# 与厂商 x64 MvImport 的 get_platform_functype() 一致。pUser 为不解引用的整数令牌。
_EXCEPTION_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_uint, ctypes.c_void_p)


class DisconnectListener:
    """单次打开独有的通知。设备线程撤销时须等待正在执行的置位动作返回。"""

    def __init__(self, notify: Callable[[int], None]):
        """notify 只可置位和唤醒所属设备，不在回调线程访问 SDK。"""
        self._lock = Lock()
        self._notify = notify
        self.disconnected = False

    def signal(self, code: int) -> None:
        """同一代次只通知一次，清理或重复消息不触发额外的重连。"""
        with self._lock:
            if self._notify is None or self.disconnected:
                return
            self.disconnected = True
            try:
                self._notify(code)
            except Exception:  # noqa: BLE001 - 异常不得逃出 ctypes，后续探测仍拒绝旧句柄
                return

    def detach(self) -> None:
        """等待本设备已在执行的通知结束，并切断对管理器的引用。"""
        with self._lock:
            self._notify = None


class DisconnectCallbacks:
    """每个厂商绑定只持有一个原生入口，迟到消息依据不可复用的整数令牌丢弃。"""

    def __init__(self, mv):
        """mv 为厂商模块，原生函数和令牌表随该模块存活，独立于句柄寿命。"""
        self._disconnect_code = getattr(mv, "MV_EXCEPTION_DEV_DISCONNECT", 0x8001)
        self._tokens = count(1)
        self._lock = Lock()
        self._listeners: dict[int, DisconnectListener] = {}
        self.native = _EXCEPTION_CALLBACK(self._dispatch)

    def _dispatch(self, code: int, token: int) -> None:
        """pUser 只作为索引使用，不解引用。版本告警等其他消息不会误判为掉线。"""
        if code == self._disconnect_code:
            with self._lock:
                listener = self._listeners.get(token)
            if listener is not None:
                listener.signal(code)

    def attach(self, listener: DisconnectListener) -> int:
        """在原生注册前分配令牌，以接收注册期间同步到达的通知。"""
        with self._lock:
            token = next(self._tokens)
            self._listeners[token] = listener
            return token

    def detach(self, token: int) -> None:
        """先从表中摘除，再单独等待，不影响其他设备的通知。"""
        with self._lock:
            listener = self._listeners.pop(token, None)
        if listener is not None:
            listener.detach()
