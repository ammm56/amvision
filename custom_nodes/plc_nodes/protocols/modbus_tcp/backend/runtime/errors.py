"""节点内部故障分类，不包含宿主 HTTP 状态和接口异常。"""

from amvar_node_sdk.values import NodeError

__all__ = ["NodeError", "ModbusTimeout", "DeviceError"]


class DeviceError(NodeError):
    """设备错误码供多信号写入选择是否继续使用。"""

    def __init__(self, message, *, code, details):
        super().__init__(message, details=details)
        self.code = code


class ModbusTimeout(TimeoutError):
    """等待超时记录最后一次设备观测值。"""

    def __init__(self, message, *, details):
        super().__init__(message)
        self.details = details
