"""受管设备持有进程。只加载当前发行引用的受信任节点包，协议实现留在包内。"""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from time import monotonic, perf_counter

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


def _load_provider(pack_dir, installation_root, stack, spec, timings: dict[str, object], reserved_core_ids=None):
    """按包和版本复核登记的节点，仅加载目标设备包及传递依赖闭包，不加载无关包和核心节点。"""
    import sys

    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from backend.nodes.node_catalog_registry import NodeCatalogRegistry
    from backend.nodes.node_pack_leases import pack_usage
    from backend.service.application.workflows.node_pack_execution import require_selected
    from backend.service.application.workflows.runtime_registry_loader import WorkflowNodeRuntimeRegistryLoader

    stage_started = perf_counter()
    if installation_root:
        sys.dont_write_bytecode = True
        locked = spec["digests"]
        if spec["pack_id"] not in locked:
            raise DeviceConflict("设备节点缺少发布凭据")
        stack.enter_context(pack_usage(Path(installation_root), locked))
        require_selected(Path(installation_root), locked)
    required_packs = set(spec["digests"]) if spec.get("digests") else {spec["pack_id"]}
    loader = LocalNodePackLoader(
        pack_dir,
        required_node_pack_ids=required_packs,
        dependency_scan={},
        reserved_core_ids=reserved_core_ids,
    )
    loader.refresh()
    catalog = NodeCatalogRegistry(node_pack_loader=loader, include_core_nodes=False)
    timings["pack_catalog_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)

    stage_started = perf_counter()
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_catalog_registry=catalog,
        node_pack_loader=loader,
        required_node_type_ids={spec["type_id"]},
        register_core_handlers=False,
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
    timings["driver_register_ms"] = round((perf_counter() - stage_started) * 1000.0, 3)
    timings["loaded_node_packs"] = list(runtime.loaded_node_pack_ids)
    return provider, approved


def run_device_owner(
    *, pipe, spec, pack_dir: str, installation_root: str | None, broker, buffer_generation: str,
    spawn_started_perf: float | None = None, reserved_core_ids=None,
):
    """由 Workflow 监督器建立的有界驱动进程，不监听外部端口。"""
    import sys

    child_entered = perf_counter()
    timings: dict[str, object] = {
        "spawn_and_import_ms": (
            round(max(0.0, (child_entered - float(spawn_started_perf)) * 1000.0), 3)
            if isinstance(spawn_started_perf, (int, float))
            else 0.0
        ),
    }

    from backend.service.application.local_buffers import LocalBufferBrokerClient
    from backend.service.application.workflows.process_threads import configure_workflow_process_threads

    configure_managed_child_signals()
    configure_workflow_process_threads(1)
    with ExitStack() as stack:
        stack.callback(pipe.close)
        if spec is None:
            # 预热只导入通用模块。未取得经校验的配置，禁止注册驱动或连接设备。
            import json
            from backend.nodes import node_sdk_validation  # noqa: F401
            from backend.service.application.workflows import runtime_registry_loader  # noqa: F401

            try:
                spec = json.loads(pipe.recv_bytes(1024 * 1024))
            except EOFError:
                return
        load_started = perf_counter()
        provider, approved = _load_provider(pack_dir, installation_root, stack, spec, timings, reserved_core_ids)
        timings["provider_load_ms"] = round((perf_counter() - load_started) * 1000, 3)
        timings["core_modules_loaded"] = sum(
            name.startswith("backend.nodes.core_nodes.") and ".support" not in name for name in sys.modules
        )
        broker_started = perf_counter()
        buffers = LocalBufferBrokerClient(broker) if broker else None
        if buffers is not None:
            stack.callback(buffers.close)
        connections = ProjectConnections(spec["project_id"], Path(spec["root"]), provider)
        stack.callback(connections.close)
        timings["broker_pipe_ms"] = round((perf_counter() - broker_started) * 1000.0, 3)
        timings["child_total_ms"] = round((perf_counter() - child_entered) * 1000.0, 3)
        timings["loaded_heavy_modules"] = sorted(
            mod
            for mod in ("torch", "cv2", "onnxruntime", "openvino", "scipy", "trimesh", "PIL")
            if mod in sys.modules
        )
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
                    attach_started = perf_counter()
                    generation = connections.attach(lease, cancelled)
                    timings.setdefault("first_device_attach_ms", round((perf_counter() - attach_started) * 1000, 3))
                    return generation
                except ResourceConflictError as exc:
                    raise DeviceConflict("物理目标已占用") from exc
            if kind == "detach":
                connections.detach(message["worker_id"])
                return True
            if kind == "status":
                return {
                    "pid": os.getpid(),
                    "connections": connections.maintain(message.get("reconnect", ())),
                    "startup_timings_ms": dict(timings),
                }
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
                "image": _publish(observation.reading, buffers, f"{buffer_generation}:{message['worker_id']}"),
                "sequence": observation.sequence,
                "timestamp": observation.timestamp,
                "age_ms": max(0, round((monotonic() - observation.acquired) * 1000)),
                "unit": observation.unit,
                "connection_id": observation.generation,
            }

        serve(pipe, handle, stop)
