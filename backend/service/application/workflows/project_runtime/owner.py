"""受管设备持有进程。只加载当前发行引用的受信任节点包，协议实现留在包内。"""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from time import monotonic

from amvar_node_sdk.devices import DeviceConflict, DeviceFault
from backend.contracts.workflows.devices import DeviceLease
from backend.runtime.processes import configure_managed_child_signals
from backend.service.application.errors import ResourceConflictError

from .channel import serve
from .connections import ProjectConnections


def _publish(reading, buffers, worker_id):
    """每次交付单独的短租约，消息只传元数据，退出或超时能按归属清理。"""
    image = reading.image
    if image is None:
        return None
    if buffers is None:
        raise DeviceFault("采集图像需要本机缓冲服务")
    import numpy as np

    if (
        type(image) is not np.ndarray or image.dtype != np.uint8 or image.ndim not in (2, 3)
        or image.ndim == 3 and image.shape[2] not in (1, 3, 4)
    ):
        raise DeviceFault("相机帧格式无效")
    result = buffers.write_bytes(
        content=memoryview(np.ascontiguousarray(image)).cast("B"),
        owner_kind="workflow-device", owner_id=worker_id, ttl_seconds=30,
        media_type="application/octet-stream", shape=tuple(image.shape), dtype="uint8",
    )
    return result.buffer_ref.model_dump(mode="json")


def _load_provider(settings, stack, spec):
    """按包和版本复核登记的节点，不允许操作层传模块名、类名或方法名。"""
    import sys

    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from backend.nodes.node_catalog_registry import NodeCatalogRegistry
    from backend.nodes.node_pack_leases import pack_usage
    from backend.service.application.workflows.node_pack_execution import require_selected
    from backend.service.application.workflows.runtime_registry_loader import WorkflowNodeRuntimeRegistryLoader

    root = settings.custom_nodes.installation_root
    if root:
        sys.dont_write_bytecode = True
        locked = spec["digests"]
        if spec["pack_id"] not in locked:
            raise DeviceConflict("设备节点缺少发布凭据")
        stack.enter_context(pack_usage(Path(root), locked))
        require_selected(Path(root), locked)
    loader = LocalNodePackLoader(settings.custom_nodes.root_dir)
    loader.refresh()
    catalog = NodeCatalogRegistry(node_pack_loader=loader)
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=catalog, node_pack_loader=loader, required_node_type_ids={spec["type_id"]},
    )
    runtime.refresh()
    registry = runtime.get_runtime_registry()
    pack, version, provider = registry.get_device_provider(spec["driver"])
    if (pack, version) != (spec["pack_id"], spec["version"]):
        raise DeviceConflict("设备驱动与发布版本不一致")
    approved = {
        node.node_type_id: node.metadata["device_operation_v1"]["action"]
        for node in registry.list_node_definitions()
        if node.node_pack_id == pack and node.metadata.get("device_operation_v1", {}).get("driver") == spec["driver"]
    }
    return provider, approved


def run_device_owner(*, pipe, spec, settings_payload, broker):
    """由 Workflow 监督器建立的有界驱动进程，不监听外部端口。"""
    from backend.service.application.local_buffers import LocalBufferBrokerClient
    from backend.service.application.workflows.process_threads import configure_workflow_process_threads
    from backend.service.settings import BackendServiceSettings

    configure_managed_child_signals()
    settings = BackendServiceSettings.model_validate(settings_payload)
    configure_workflow_process_threads(1)
    with ExitStack() as stack:
        stack.callback(pipe.close)
        provider, approved = _load_provider(settings, stack, spec)
        buffers = LocalBufferBrokerClient(broker) if broker else None
        if buffers is not None:
            stack.callback(buffers.close)
        connections = ProjectConnections(spec["project_id"], Path(spec["root"]), provider)
        stack.callback(connections.close)
        stop = Event()

        def handle(message, deadline, cancelled):
            """受理已冻结的使用权和固定动作，不允许调用方选择设备连接或协议地址。"""
            kind = message["kind"]
            if kind == "attach":
                lease = DeviceLease.model_validate(message["lease"])
                if lease.settings.driver != spec["driver"] or any(
                    approved.get(op.node_type_id) != op.action for op in lease.operations
                ):
                    raise DeviceConflict("动作与节点声明不符")
                try:
                    return connections.attach(lease, cancelled)
                except ResourceConflictError as exc:
                    raise DeviceConflict("物理目标已占用") from exc
            if kind == "detach":
                connections.detach(message["worker_id"])
                return True
            if kind == "status":
                return {"pid": os.getpid(), "connections": connections.maintain(message.get("reconnect", ()))}
            if kind == "stop":
                stop.set()
                return True
            if kind != "action":
                raise DeviceConflict("未知设备操作")
            observation = connections.invoke(
                message["worker_id"], message["node_id"], message["generation"],
                message.get("value"), deadline, cancelled,
            )
            return {
                "value": observation.reading.value,
                "image": _publish(observation.reading, buffers, message["worker_id"]),
                "sequence": observation.sequence,
                "timestamp": observation.timestamp,
                "age_ms": max(0, round((monotonic() - observation.acquired) * 1000)),
                "unit": observation.unit,
                "connection_id": observation.generation,
            }

        serve(pipe, handle, stop)
