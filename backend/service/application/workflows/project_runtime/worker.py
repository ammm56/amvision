"""正式执行进程使用的受限项目设备接口。未启动、预览和普通编辑均不持有设备。"""

from __future__ import annotations

from time import monotonic

from amvar_node_sdk.devices import DeviceError, DeviceFault, DeviceInputError, DeviceReading
from backend.contracts.workflows.devices import DEVICE_MARKER, device_operations
from backend.service.application.errors import ServiceConfigurationError

from .channel import Client


class ProjectWorker:
    """宿主创建，业务节点仅获得本次操作的闭包。"""

    def __init__(self, pipe, buffers):
        self._client = Client(pipe)
        self._buffers = buffers
        self._actions = {}

    def close(self):
        """进程退出时回收控制通道。"""
        self._client.close()

    def prepare(self, template, registry, project_id, identity):
        """先核对整个图，再申请设备，绝不在包加载和编辑阶段连接。"""
        definitions = {item.node_type_id: item for item in registry.list_node_definitions()}
        _, operations = device_operations(template, definitions)
        self._actions = {op.node_id: op for op in operations}
        actions = {}
        for op in operations:
            definition = definitions[op.node_type_id]
            actions[op.node_type_id] = {
                **definition.metadata[DEVICE_MARKER],
                "pack_id": definition.node_pack_id, "version": definition.node_pack_version,
            }
        try:
            self._client.call({
                "kind": "attach", "fingerprint": identity.snapshot_fingerprint, "project_id": project_id,
                "worker_id": identity.worker_instance_id, "actions": actions,
            }, monotonic() + 60)
        except DeviceError as exc:
            raise ServiceConfigurationError(
                exc.message, details={"resource": "project-device", "reason": type(exc).__name__}
            ) from exc

    def invoke_app(self, request, inputs, timeout):
        """沿用当前调用的取消和截止时间，回执丢失后不得重发。"""
        from backend.service.application.errors import ResourceConflictError
        from backend.service.application.workflows.execution.execution_control import build_node_execution_control

        control = build_node_execution_control(request, operation_timeout_seconds=timeout)
        control.raise_if_cancelled_or_expired()
        event = request.node_cancellation_event
        try:
            reply = self._client.call({
                "kind": "workflow.invoke", "node_id": request.node_id,
                "run": request.execution_metadata["workflow_run_id"], "inputs": inputs,
            }, control.deadline_monotonic, getattr(event, "is_set", lambda: False), irreversible=True)
        except DeviceError as exc:
            raise ResourceConflictError("应用调用未取得回执，请核对目标执行记录，勿重复提交") from exc
        if reply.get("error"):
            raise ResourceConflictError(reply["error"])
        return reply

    def bind(self, node_id, values, control):
        """校验静态图连线和实际接收的资源引用。"""
        operation = self._actions.get(node_id)
        if operation is None or values.get("device") != {"resource_id": operation.resource_id}:
            raise DeviceInputError("设备引用与发布声明不一致")

        def invoke(value):
            """只允许传写入值，剩余时间包含资源竞争和跨进程等待。"""
            control.checkpoint()
            reply = self._client.call({
                "kind": "action", "node_id": node_id, "resource_id": operation.resource_id, "value": value,
            }, monotonic() + control.remaining_seconds(), control.cancelled,
                irreversible=operation.action in ("write", "capture"))
            ref = reply.pop("image")
            reading = reply.pop("value")
            if not isinstance(reading, dict):
                reading = {"value": reading}
            image = self._read_image(ref) if ref else None
            control.checkpoint()
            return DeviceReading({**reading, **reply, "channel": operation.channel}, image)

        return invoke

    def _read_image(self, descriptor):
        """按真实字节数检查灰度、BGR 和 BGRA 原始帧，立即归还跨进程租约。"""
        import numpy as np

        from backend.contracts.buffers import BufferRef

        ref = BufferRef.model_validate(descriptor)
        try:
            if ref.dtype != "uint8" or len(ref.shape) not in (2, 3) or len(ref.shape) == 3 and ref.shape[2] not in (1, 3, 4):
                raise DeviceFault("设备图像格式无效")
            data = self._buffers.read_buffer_ref(ref)
            return np.frombuffer(data, dtype=np.uint8).reshape(ref.shape)
        finally:
            self._buffers.release(ref.lease_id)
