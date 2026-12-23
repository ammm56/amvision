"""PLC Modbus TCP client 生命周期和错误翻译。"""

from __future__ import annotations

from .....backend.modbus import (
    modbus_resource,
    ModbusBitsReadResponse,
    ModbusRegistersReadResponse,
    ModbusTcpConnectionError,
    ModbusTcpDeviceError,
    ModbusTcpError,
    ModbusTcpProtocolError,
    ModbusTcpTimeoutError,
    ModbusTcpWriteUnconfirmed,
    ModbusWriteResponse,
    ProjectModbusTcpClient,
)

from .errors import DeviceError, ModbusTimeout
from .types import (
    ModbusConnectionConfig,
)


def _open_modbus_client(
    connection: ModbusConnectionConfig,
    *,
    request,
    node_name: str,
) -> _ModbusClientContext:
    """创建并连接一个同步 Modbus TCP client。"""

    if request.reserve_device is None:
        raise DeviceError("调用上下文缺少设备互斥能力", code="device_scope_required", details={})
    request.reserve_device(modbus_resource(connection.host, connection.port))
    client = ProjectModbusTcpClient(
        connection.host,
        port=connection.port,
        timeout=connection.timeout_seconds,
        retries=connection.retries,
    )
    try:
        if not client.connect():
            raise DeviceError(
                "Modbus TCP 连接失败",
                code="modbus_connection_failed",
                details={
                    "node_name": node_name,
                    "host": connection.host,
                    "port": connection.port,
                    "unit_id": connection.unit_id,
                },
            )
    except Exception as exc:  # pragma: no cover - 由统一错误翻译兜底
        try:
            _raise_as_service_error(exc=exc, node_name=node_name, connection=connection)
        finally:
            client.close()
    return _ModbusClientContext(client)


def _build_response_meta(
    response: ModbusBitsReadResponse
    | ModbusRegistersReadResponse
    | ModbusWriteResponse,
) -> dict[str, object]:
    """提取统一响应元数据。"""

    return {
        "dev_id": response.dev_id,
        "transaction_id": response.transaction_id,
        "function_code": response.function_code,
        "exception_code": response.exception_code,
        "retries": response.retries,
    }


def _raise_as_service_error(
    *,
    exc: Exception,
    node_name: str,
    connection: ModbusConnectionConfig,
) -> None:
    """把底层异常翻译为项目内错误。"""

    message = str(exc).strip() or exc.__class__.__name__
    if isinstance(exc, ModbusTcpWriteUnconfirmed):
        raise DeviceError(
            message,
            code="modbus_write_unconfirmed",
            details={
                "node_name": node_name,
                "unit_id": connection.unit_id,
                "transaction_id": exc.transaction_id,
                "function_code": exc.function_code,
                "write_status": "unknown",
            },
        ) from exc
    if isinstance(exc, ModbusTcpTimeoutError):
        raise ModbusTimeout(
            "Modbus TCP 设备响应超时",
            details={
                "node_name": node_name,
                "host": connection.host,
                "port": connection.port,
                "unit_id": connection.unit_id,
                "error_message": message,
            },
        ) from exc
    if isinstance(exc, ModbusTcpConnectionError):
        raise DeviceError(
            "Modbus TCP 连接失败",
            code="modbus_connection_failed",
            details={
                "node_name": node_name,
                "host": connection.host,
                "port": connection.port,
                "unit_id": connection.unit_id,
                "error_message": message,
            },
        ) from exc
    if isinstance(exc, ModbusTcpDeviceError):
        raise DeviceError(
            "Modbus TCP 设备返回异常响应",
            code="modbus_device_exception",
            details={
                "node_name": node_name,
                "host": connection.host,
                "port": connection.port,
                "unit_id": connection.unit_id,
                "function_code": exc.function_code,
                "exception_code": exc.exception_code,
                "error_message": message,
            },
        ) from exc
    if isinstance(exc, ModbusTcpProtocolError):
        raise DeviceError(
            "Modbus TCP 响应报文非法",
            code="modbus_protocol_error",
            details={
                "node_name": node_name,
                "host": connection.host,
                "port": connection.port,
                "unit_id": connection.unit_id,
                "error_message": message,
            },
        ) from exc
    if isinstance(exc, ModbusTcpError):
        raise DeviceError(
            "Modbus TCP 请求失败",
            code="modbus_request_failed",
            details={
                "node_name": node_name,
                "host": connection.host,
                "port": connection.port,
                "unit_id": connection.unit_id,
                "error_message": message,
            },
        ) from exc
    if isinstance(exc, OSError):
        raise DeviceError(
            "Modbus TCP 套接字访问失败",
            code="modbus_socket_error",
            details={
                "node_name": node_name,
                "host": connection.host,
                "port": connection.port,
                "unit_id": connection.unit_id,
                "error_message": message,
            },
        ) from exc
    raise DeviceError(
        "Modbus TCP 节点执行失败",
        code="modbus_runtime_failed",
        details={
            "node_name": node_name,
            "host": connection.host,
            "port": connection.port,
            "unit_id": connection.unit_id,
            "error_type": exc.__class__.__name__,
            "error_message": message,
        },
    ) from exc


class _ModbusClientContext:
    """为 ProjectModbusTcpClient 提供统一 close 包装。"""

    def __init__(self, client: ProjectModbusTcpClient) -> None:
        self._client = client

    def __enter__(self) -> ProjectModbusTcpClient:
        return self._client

    def __exit__(self, exc_type, exc, traceback) -> None:
        self._client.close()
