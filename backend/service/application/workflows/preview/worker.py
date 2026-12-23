"""常驻 Preview Worker 的内存执行入口，重任务不进入 HTTP loop。"""

from __future__ import annotations

from contextlib import ExitStack
from base64 import b64encode
from queue import Empty
from time import perf_counter
from multiprocessing.shared_memory import SharedMemory

from backend.service.application.workflows.worker import process as runtime_process
from backend.service.application.workflows.preview.events import PreviewNodeEvents
from backend.service.application.workflows.preview.execution import (
    PreviewMemoryExecutionRequest,
    PreviewMemoryExecutionService,
)
from backend.service.application.workflows.preview.bridge import PreviewMemoryBridge
from backend.service.application.workflows.preview.display import PreviewDisplayCapture
from backend.service.application.workflows.preview.inputs import PreviewInputStore
from backend.service.application.workflows.preview.lifetime import PreviewLifetimes


def _enabled_pack_signature(loader):
    """按有效节点来源刷新，避免增删禁用包回收其他预览工作流的模型和图像缓存。"""
    active = {
        (node.node_pack_id, node.node_pack_version)
        for node in loader.get_workflow_node_definitions()
    }
    return tuple(
        item.model_dump_json()
        for item in loader.get_node_pack_manifests()
        if item.enabled_by_default
        and ((item.node_pack_id, item.version) in active or not item.custom_node_catalog_path)
    )


def refresh_node_resources(loader, catalog, registry_loader, models, cache, signature):
    """只在空闲边界一致刷新，沿用上一轮已经验证的目录失效逻辑。"""
    loader.refresh()
    next_signature = _enabled_pack_signature(loader)
    if next_signature != signature:
        models.close_all()
        cache.clear()
        catalog.invalidate_cache()
        registry_loader.refresh()
    return next_signature


def run_preview_worker(
    settings_payload,
    requests,
    responses,
    cancellation,
    replies,
    gateway_channel=None,
    local_buffer_channel=None,
    core_type="auto",
):
    """只消费内存请求和发送控制事件；进程数、退出及超时由父进程监督。"""
    from backend.contracts.workflows.workflow_graph import (
        FlowApplication,
        WorkflowGraphTemplate,
    )
    from backend.service.application.errors import (
        OperationCancelledError,
        OperationTimeoutError,
    )

    runtime_process.configure_managed_child_signals()
    from backend.runtime.processes.cpu_cores import bind_workflow_cpu_cores

    try:
        bind_workflow_cpu_cores(core_type)
    except (ValueError, OSError, RuntimeError) as error:
        responses.put(("start-failed", {"message": str(error)}), timeout=2)
        return
    parent = runtime_process.multiprocessing.parent_process()
    with ExitStack() as resources:
        watch_stop = runtime_process.Event()
        watch = runtime_process.Thread(
            target=runtime_process._run_supervisor_watchdog,
            kwargs={
                "supervisor_process": parent,
                "stop_event": watch_stop,
                "supervisor_lost_event": runtime_process.Event(),
                "run_cancellation_event": cancellation,
            },
            name="preview-session-parent-watchdog",
            daemon=True,
        )
        watch.start()

        def stop_watch():
            """模型与上下文退出后才停止父进程监视。"""
            watch_stop.set()
            watch.join(1)

        resources.callback(stop_watch)
        settings = runtime_process.BackendServiceSettings.model_validate(
            settings_payload
        )
        runtime_process.configure_workflow_process_threads(
            settings.workflow_runtime.operator_thread_count
        )
        sessions = runtime_process.SessionFactory(settings.to_database_settings())
        resources.callback(sessions.engine.dispose)
        storage = runtime_process.LocalDatasetStorage(
            settings.to_dataset_storage_settings()
        )
        import sys
        from pathlib import Path

        root = settings.custom_nodes.installation_root
        if root:
            sys.dont_write_bytecode = True
        loader = runtime_process.LocalNodePackLoader(settings.custom_nodes.root_dir)
        loader.refresh()
        catalog = runtime_process.NodeCatalogRegistry(node_pack_loader=loader)
        registry_loader = runtime_process.WorkflowNodeRuntimeRegistryLoader(
            node_catalog_registry=catalog, node_pack_loader=loader,
            required_node_type_ids=set() if root else None,
        )
        registry_loader.refresh()
        registry = registry_loader.get_runtime_registry()
        signature = None if root else _enabled_pack_signature(loader)
        models = runtime_process.WorkflowModelSessionManager(
            runtime_registry=registry,
            max_parallel_loads=settings.workflow_runtime.model_startup_parallelism,
        )
        cache = runtime_process.ExecutionImageRegistry(
            decoded_cache_max_entries=settings.workflow_runtime.storage_image_cache_max_entries,
            decoded_cache_max_bytes=settings.workflow_runtime.storage_image_cache_max_bytes,
        )
        resources.callback(cache.clear)
        gateway = runtime_process.build_published_inference_gateway(gateway_channel)
        local_buffers = runtime_process.build_local_buffer_reader(local_buffer_channel)
        if gateway is not None:
            resources.callback(gateway.close)
        if local_buffers is not None:
            resources.callback(local_buffers.close)
        context = runtime_process.WorkflowServiceNodeRuntimeContext(
            session_factory=sessions,
            node_pack_root=Path(root) if root else None,
            dataset_storage=storage,
            published_inference_gateway=gateway,
            local_buffer_reader=local_buffers,
            workflow_model_session_manager=models,
            workflow_storage_image_cache=cache,
            point_cloud_policy=settings.workflow_runtime.point_cloud,
        )
        resources.callback(context.close)
        resources.callback(models.close_all)
        responses.put(("ready", {}), timeout=2)
        while parent is None or parent.is_alive():
            try:
                message = requests.get(timeout=0.5)
            except Empty:
                continue
            if message is None:
                return
            refreshing = True
            run_started = perf_counter()
            business_finished = False
            worker_reusable = True
            completion = None
            displays = None
            bridge = None
            images = runtime_process.ExecutionImageRegistry()
            lifetimes = PreviewLifetimes(images)
            input_store = PreviewInputStore(
                storage, message["project_id"], message["session_id"]
            )
            package_scope = ExitStack()
            try:
                if root:
                    from backend.service.application.workflows.preview.package_access import (
                        prepare_worker,
                    )

                    signature = prepare_worker(
                        message, Path(root), catalog, loader, registry_loader, models, cache, signature, package_scope,
                    )
                else:
                    signature = refresh_node_resources(
                        loader, catalog, registry_loader, models, cache, signature
                    )
                models.enforce_scope_limit(
                    scope_prefix="preview-session:",
                    current_scope_id=f"preview-session:{message['session_id']}",
                    max_scope_count=settings.workflow_runtime.preview_model_session_scope_limit,
                )
                refreshing = False

                def emit(kind, payload):
                    """有界控制交接；通道损坏需使当前执行失败而非静默丢消息。"""
                    responses.put(
                        ("event", {"type": kind, "payload": payload}), timeout=2
                    )

                emit("run.started", {})
                body = message["request"]
                from backend.nodes.runtime_support import build_memory_image_payload

                bindings = dict(body.get("input_bindings", {}))
                application = FlowApplication.model_validate(body["application"])
                template = WorkflowGraphTemplate.model_validate(body["template"])
                if template.cpu_core_policy().core_type != core_type:
                    raise ValueError("Preview 快照 CPU 核心策略与执行进程不一致")
                ports = {
                    port.input_id: port.payload_type_id
                    for port in template.template_inputs
                }
                input_types = {
                    binding.binding_id: ports.get(binding.template_port_id)
                    for binding in application.bindings
                    if binding.direction == "input"
                }
                bridge = PreviewMemoryBridge(responses, replies)
                for binding, descriptors in message.get("inputs", {}).items():
                    payload_type = input_types.get(binding)
                    if payload_type not in {
                        "image-ref.v1",
                        "image-base64.v1",
                        "file-ref.v1",
                        "file-refs.v1",
                    }:
                        raise ValueError("preview_input_type_invalid")
                    if payload_type != "file-refs.v1" and len(descriptors) != 1:
                        raise ValueError("preview_input_file_count_invalid")
                    payloads = []
                    for descriptor in descriptors:
                        if descriptor.get("storage_kind") == "temporary-file":
                            if payload_type not in {"file-ref.v1", "file-refs.v1"}:
                                raise ValueError("preview_file_input_type_invalid")
                            payloads.append(input_store.register_snapshot(descriptor))
                            continue
                        memory = SharedMemory(name=descriptor["name"])
                        try:
                            content = bytes(memory.buf[: descriptor["byte_length"]])
                        finally:
                            memory.close()
                        if payload_type == "image-ref.v1":
                            entry = images.register_image_bytes(
                                content=content, media_type=descriptor["media_type"]
                            )
                            payload = build_memory_image_payload(
                                image_handle=entry.image_handle,
                                media_type=entry.media_type,
                            )
                        elif payload_type == "image-base64.v1":
                            payload = {
                                "image_base64": b64encode(content).decode("ascii"),
                                "media_type": descriptor["media_type"],
                            }
                        else:
                            payload = input_store.register(
                                content,
                                media_type=descriptor["media_type"],
                                file_name=descriptor["file_name"],
                            )
                        payloads.append(payload)
                        retained_bytes = (
                            len(payload["image_base64"])
                            if payload_type == "image-base64.v1"
                            else len(content)
                        )
                        del content
                        bridge.call(
                            "input-consumed",
                            blob_id=descriptor["blob_id"],
                            byte_length=retained_bytes,
                        )
                        del payload
                    bindings[binding] = (
                        {"items": payloads, "count": len(payloads)}
                        if payload_type == "file-refs.v1"
                        else payloads[0]
                    )
                    del payloads
                events = PreviewNodeEvents(
                    emit, (node.node_id for node in template.nodes)
                )
                displays = PreviewDisplayCapture(bridge, emit, events)
                scope = body.get("execution_scope", {})
                execution = PreviewMemoryExecutionRequest(
                    project_id=message["project_id"],
                    application_id=message["application_id"],
                    application=application,
                    template=template,
                    session_id=message["session_id"],
                    input_bindings=bindings,
                    entry_id=scope.get("entry_id") if scope.get("kind") == "entry-v1" else None,
                    execution_metadata={
                        "workflow_run_id": message["run_id"],
                        "retain_node_records_enabled": False,
                        "debug_image_panels_enabled": True,
                        "execution_image_registry": images,
                        "_runtime_preview_capture": displays,
                        "_preview_lifetime": lifetimes,
                        "_editor_preview_image_sink": displays.image,
                        "_editor_preview_video_sink": displays.video,
                        "_editor_preview_observer": events,
                    },
                    target_node_id=scope.get("target_node_id")
                    if scope.get("kind") in {"node", "node-input"}
                    else None,
                    input_port=scope.get("input_port")
                    if scope.get("kind") == "node-input"
                    else None,
                    input_display=scope.get("input_display"),
                )
                graph_started = perf_counter()
                result = PreviewMemoryExecutionService(
                    dataset_storage=input_store,
                    node_catalog_registry=catalog,
                    runtime_registry=registry,
                    runtime_context=context,
                    event_sink=events,
                    node_cancellation_event=cancellation,
                    node_lifecycle_sink=lambda payload: responses.put(
                        ("lifecycle", payload), timeout=2
                    ),
                    decoded_image_cache_max_entries=settings.workflow_runtime.decoded_image_cache_max_entries,
                    decoded_image_cache_max_bytes=settings.workflow_runtime.decoded_image_cache_max_bytes,
                ).execute(execution)
                graph_ms = (perf_counter() - graph_started) * 1000
                # 业务结果可以包含待交付的显示引用，不等待原图编码或客户端 ACK。
                output_value = displays.values.describe(result.outputs)
                outputs = (
                    output_value["value"]
                    if output_value["kind"] == "inline"
                    else {"preview_value": output_value}
                )
                emit(
                    "run.finished",
                    {
                        "status": "succeeded",
                        "outputs": outputs,
                        "delivery_state": "pending",
                        "timings": {
                            "prepare_ms": (graph_started - run_started) * 1000,
                            "graph_ms": graph_ms,
                        },
                    },
                )
                business_finished = True
                displays.close()
                output_value = displays.values.describe(
                    displays.resolve_outputs(result.outputs)
                )
                outputs = (
                    output_value["value"]
                    if output_value["kind"] == "inline"
                    else {"preview_value": output_value}
                )
                emit(
                    "run.outputs",
                    {
                        "outputs": outputs,
                        "delivery_state": "ready",
                        "timings": {
                            "worker_total_ms": (perf_counter() - run_started) * 1000,
                            "display_drain_ms": (perf_counter() - graph_started) * 1000
                            - graph_ms,
                        },
                    },
                )
                completion = {"status": "succeeded", "outputs": outputs}
            except Exception as error:
                from backend.service.application.workflows.resource_finalization import (
                    WorkflowResourceCleanupError,
                )

                worker_reusable = not isinstance(error, WorkflowResourceCleanupError)
                if business_finished:
                    emit(
                        "run.outputs",
                        {
                            "delivery_state": "unavailable",
                            "delivery_error": str(error)[:1024],
                        },
                    )
                if displays is not None:
                    try:
                        displays.close()
                    except Exception:
                        # 原始业务异常优先；父进程仍能收到终态并回收所有权。
                        pass
                status = (
                    "cancelled"
                    if isinstance(error, OperationCancelledError)
                    else "timed_out"
                    if isinstance(error, OperationTimeoutError)
                    else "failed"
                )
                completion = {
                    "status": status,
                    "error": {
                        "message": str(error)[:1024],
                        "type": type(error).__name__,
                        "details": str(getattr(error, "details", {}))[:2048],
                        "node_id": getattr(error, "details", {}).get("node_id"),
                    },
                }
                if refreshing or not worker_reusable:
                    return
            finally:
                if worker_reusable:
                    images.clear()
                    input_store.clear()
                package_scope.close()
                # 只有本次借用真正释放后，父进程才能归还 Worker 槽位和预算。
                if completion is not None:
                    completion["worker_reusable"] = worker_reusable and not refreshing and not (
                        bridge is not None and bridge.failed
                    )
                    responses.put(("finished", completion), timeout=2)
