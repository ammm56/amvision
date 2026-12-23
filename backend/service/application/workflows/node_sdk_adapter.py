"""受管节点包的登记和调用适配。包只收到 SDK 定义的值与回调。"""

from __future__ import annotations

import inspect
import json
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from threading import Lock
from time import monotonic
from types import MappingProxyType
from uuid import uuid4

from jsonschema import Draft202012Validator
from jsonschema import ValidationError as SchemaError
from pydantic import ValidationError as ParameterError

from amvar_node_sdk import Control, Definition, Invocation, Registrar
from amvar_node_sdk.devices import DeviceError
from amvar_node_sdk.errors import WorkflowInputError
from amvar_node_sdk.values import NodeError
from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.contracts.nodes.node_resources import resolve_resources
from backend.contracts.workflows.workflow_graph import NodeDefinition
from backend.nodes.trusted_bindings import binding_loader
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    OperationTimeoutError,
    ServiceConfigurationError,
)
from backend.service.application.images.image_matrix import ImageDecodeError
from backend.service.application.workflows.execution.contracts import (
    WorkflowNodeExecutionRequest,
)
from backend.service.application.workflows.execution.execution_control import (
    build_node_execution_control,
)
from backend.service.application.workflows.node_sdk_images import (
    BoundImages,
    borrow_port,
    prepare_image_ports,
    publish_images,
)


def bind_session_pool(request, control, leases, pack_id, version):
    """按包版本绑定进程池；短期预览没有常驻进程时，使用运行作用域。"""
    from backend.service.application.runtime.resource_pool import BoundedResourcePool
    from backend.service.application.runtime.resource_scope import (
        get_or_create_workflow_resource_scope,
    )

    def acquire(key, factory, closer):
        """资源获取和清理均受当前节点调用约束。"""
        control.checkpoint()
        if (
            not isinstance(key, tuple)
            or not key
            or not all(isinstance(v, str) for v in key)
        ):
            raise ValueError("会话键必须由非空字符串元组组成")
        scope = getattr(request.runtime_context, "process_resource_scope", None)
        if scope is None:
            scope = get_or_create_workflow_resource_scope(request.execution_metadata)
        pool = scope.get_or_create(
            ("sdk.sessions", pack_id, version),
            lambda: BoundedResourcePool(max_entries=8, max_idle_seconds=1800.0),
            lambda item: item.close(),
        )
        session = leases.enter_context(pool.acquire(key, factory, closer))
        control.checkpoint()
        return session

    return acquire


def bind_run_resource(request, control, pack_id, version):
    """为单个包版本绑定工作流级资源，节点退出后禁止再登记。"""
    from backend.service.application.runtime.resource_scope import (
        get_or_create_workflow_resource_scope,
    )

    def acquire(key, factory, closer):
        """在运行作用域内原子创建，并在整个工作流结束后自动清理。"""
        control.checkpoint()
        if not isinstance(key, str) or not key.strip() or len(key) > 256:
            raise ValueError("资源名称无效")
        if not callable(factory) or not callable(closer):
            raise TypeError("资源工厂和关闭方法必须可调用")
        scope = get_or_create_workflow_resource_scope(request.execution_metadata)
        return scope.get_or_create(("sdk", pack_id, version, key), factory, closer)

    return acquire


class _JsonCopier:
    """一次复制共用一份剩余项数，递归调用方法避免局部函数循环持有自身。"""

    __slots__ = ("remaining",)

    def __init__(self, max_items=65536) -> None:
        """remaining 统计整棵树还可接受的项数，包含根和各级容器。"""
        self.remaining = max_items

    def copy(self, item: object, depth: int = 0) -> object:
        """按 JSON 类型复制，拒绝私有对象、循环和非字符串键。"""
        self.remaining -= 1
        if depth > 32 or self.remaining < 0:
            raise ValueError("JSON 过深或过大")
        if type(item) in (dict, MappingProxyType) and all(
            type(key) is str for key in item
        ):
            return {key: self.copy(child, depth + 1) for key, child in item.items()}
        if type(item) in (list, tuple):
            # 预览的分类和残差数组可含数十万项。只对纯不可变标量批量计费和复制。
            if len(item) > self.remaining:
                raise ValueError("JSON 过深或过大")
            if len(item) >= 256 and depth < 32:
                item = list(item)
                if len(item) <= self.remaining and all(
                    child is None or type(child) is int or type(child) is float
                    for child in item
                ):
                    self.remaining -= len(item)
                    return item
            return [self.copy(child, depth + 1) for child in item]
        if item is None or type(item) in (str, bool, float, int):
            return item
        raise ValueError("不支持的 JSON 值")


def _json_value(value: object, *, max_bytes: int = 1048576) -> object:
    """验证数量、深度和编码大小，断开调用方的可变对象引用。"""
    # 含多路几何特征和测量证据的预览按显示预算计量，保留独立的项数上限。
    result = _JsonCopier(min(4194304, max(65536, max_bytes // 16))).copy(value)
    if (
        len(json.dumps(result, allow_nan=False, ensure_ascii=False).encode())
        > max_bytes
    ):
        raise ValueError("JSON 超过当前端口的大小限制")
    return result


def _readonly(value):
    """将已经验证的数据递归转换成只读视图。"""
    if isinstance(value, dict):
        return MappingProxyType({key: _readonly(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(map(_readonly, value))
    return value


def _ports(values, ports, schemas, *, max_bytes=1048576):
    """核对本次调用的实际端口、必需项、复数、可空性和数据类型。"""
    data = _json_value(values, max_bytes=max_bytes)
    if not isinstance(data, dict) or data.keys() - {port.name for port in ports}:
        raise ValueError("端口未声明")
    for port in ports:
        if port.name not in data:
            if port.required:
                raise ValueError("缺少必需端口")
            continue
        value = data[port.name]
        if port.multiple and not isinstance(value, list):
            raise ValueError("复数端口需要数组")
        for item in value if port.multiple else (value,):
            if item is None:
                if not port.metadata.get("nullable", False):
                    raise ValueError("端口不可为空")
            else:
                schemas[port.payload_type_id].validate(item)
                if port.payload_type_id in {"result-record.v1", "alarm-record.v1"}:
                    # 在设备写入前沿用核心业务契约，检查状态、放行位、标定条件及关联附件。
                    from backend.nodes.core_nodes.support.inspection_record import (
                        require_alarm_record_payload,
                        require_result_record_payload,
                    )

                    if port.payload_type_id == "result-record.v1":
                        require_result_record_payload(item)
                    else:
                        require_alarm_record_payload(item)
    return data


@contextmanager
def _scope(request, timeout):
    """为一次节点或算法创建有效期边界，回收后拒绝旧句柄。"""
    control = build_node_execution_control(request, operation_timeout_seconds=timeout)
    active = True
    last = float("-inf")
    with ExitStack() as stack:

        def check():
            """取消、超时或已退出的调用不再接受新操作。"""
            if not active:
                raise RuntimeError("节点调用已结束")
            control.raise_if_cancelled_or_expired()

        def cancelled():
            """过期和取消均应结束业务操作。"""
            try:
                check()
            except (OperationCancelledError, OperationTimeoutError, RuntimeError):
                return True
            return False

        def cleanup(callback):
            """按登记的反序收尾。"""
            if not active or not callable(callback):
                raise ValueError("无效的清理登记")
            stack.callback(callback)

        def progress(completed, total, message=""):
            """限制进度上报频率和文本长度。"""
            nonlocal last
            check()
            if (
                type(completed) is not int
                or type(total) is not int
                or not 0 <= completed <= total
                or type(message) is not str
            ):
                raise ValueError("进度字段无效")
            now = monotonic()
            if now - last >= 0.1:
                request.report_progress(
                    completed=completed, total=total, message=message[:256]
                )
                last = now

        check()
        try:
            yield Control(
                check,
                lambda: control.remaining_seconds() if active else 0.0,
                cancelled,
                cleanup,
                progress,
            )
            check()
        finally:
            active = False
    control.raise_if_cancelled_or_expired()


def _algorithm(handler, spec, timeout, lock):
    """纯算法只取得自身输入和受限执行控制，不继承消费方能力。"""
    inputs = Draft202012Validator(spec.input_schema)
    outputs = Draft202012Validator(spec.output_schema)

    def invoke(value, request, parent):
        """子调用继承剩余预算，按提供方上限进一步收紧。"""
        parent.checkpoint()
        child = replace(
            request, node_deadline_monotonic=monotonic() + parent.remaining_seconds()
        )
        with _scope(child, timeout) as control:
            data = _json_value(value)
            inputs.validate(data)
            while not lock.acquire(timeout=min(0.05, control.remaining_seconds())):
                control.checkpoint()
            try:
                control.checkpoint()
                result = _json_value(handler(_readonly(data), control))
                outputs.validate(result)
            finally:
                lock.release()
        parent.checkpoint()
        return _readonly(result)

    return invoke


def _adapt(
    manifest,
    node,
    definition,
    handler,
    schemas,
    allowed,
    model=None,
    *,
    inspecting=False,
):
    """按定义绑定处理器和已经解析的公开算法句柄。"""
    parameters = Draft202012Validator(node.parameter_schema)
    image_types = {"image-ref.v1", "image-refs.v1"}
    image_inputs = tuple(
        p for p in node.input_ports if p.payload_type_id in image_types
    )
    cloud_inputs = tuple(
        p for p in node.input_ports if p.payload_type_id == "point-cloud-ref.v1"
    )
    image_outputs = {
        p.name: p for p in node.output_ports if p.payload_type_id in image_types
    }

    def invoke(request: WorkflowNodeExecutionRequest):
        """绑定本次调用身份、校验输入输出，并在任意异常路径释放资源。"""
        stage = "inputs"
        invocation_id = request.node_invocation_id or uuid4().hex
        try:
            if request.node_definition.node_type_id != node.node_type_id:
                raise ValueError("调用节点不匹配")
            timeout = (
                manifest.timeout.max_seconds
                if request.node_deadline_monotonic is not None
                else manifest.timeout.default_seconds
            )
            with ExitStack() as leases, _scope(request, timeout) as control:
                args = _json_value(request.parameters)
                cloud = None
                preview = (
                    "cloud.preview" in manifest.capabilities
                    and "cloud.process" in manifest.capabilities
                    and (
                        inspecting
                        or any(
                            p.payload_type_id == "response-body.v1"
                            for p in node.output_ports
                        )
                    )
                )
                policy = (
                    getattr(request.runtime_context, "point_cloud_policy", None)
                    if preview
                    else None
                )
                limit = policy.preview.max_body_bytes if policy else 1048576
                if inspecting:
                    if not request.execution_metadata.get("_preview_execution"):
                        raise ValueError("仅允许预览检查")
                    values = _json_value(request.input_values, max_bytes=limit)
                else:
                    parameters.validate(args)
                    values = _ports(
                        request.input_values, node.input_ports, schemas, max_bytes=limit
                    )
                if "cloud.process" in manifest.capabilities:
                    from .node_sdk_metrology import bind_cloud

                    cloud = bind_cloud(
                        request,
                        control,
                        values,
                        args,
                        invocation_id,
                        manifest.capabilities,
                    )
                images = (
                    BoundImages(request, control, leases, manifest.capabilities)
                    if "image.read" in manifest.capabilities
                    else None
                )
                vision = None
                if "image.matrix" in manifest.capabilities:
                    from .node_sdk_vision import VisionSession

                    if images is not None or cloud_inputs:
                        raise ValueError("矩阵节点不能混用其他资源端口")
                    vision = VisionSession(
                        request,
                        control,
                        manifest.capabilities,
                        values,
                        args,
                        node.input_ports,
                    )
                for port in () if vision else image_inputs:
                    if values.get(port.name) is not None:
                        values[port.name] = (
                            images.bind(values[port.name], port)
                            if images
                            else borrow_port(request, values[port.name], port, leases)
                        )
                if cloud_inputs and cloud is None:
                    from .node_sdk_clouds import borrow_cloud

                    for port in cloud_inputs:
                        if values.get(port.name) is not None:
                            if (
                                "cloud.read" not in manifest.capabilities
                                or port.multiple
                            ):
                                raise ValueError(
                                    "点云端口必须是声明 cloud.read 的单值输入"
                                )
                            values[port.name] = borrow_cloud(
                                request, values[port.name], control, leases
                            )
                resources = resolve_resources(node.metadata.get("resources", ()), args)
                if resources or request.node_id in getattr(request.runtime_context, "reserved_node_resources", {}):
                    from backend.service.application.workflows.node_resources import (
                        resource_usage,
                    )

                    stage = "resources"
                    root = getattr(request.runtime_context, "node_pack_root", None)
                    if root is None:
                        raise ValueError("当前上下文没有受管资源权限")
                    reserved = getattr(request.runtime_context, "reserved_node_resources", {}).get(request.node_id)
                    if reserved is None:
                        leases.enter_context(resource_usage(root, resources))
                    elif reserved != resources:
                        raise ValueError("设备资源与启动配置不一致，请停止实例后重新配置")
                    control.checkpoint()

                def call(provider, algorithm, value):
                    """只调用本包直接声明的算法。"""
                    control.checkpoint()
                    return allowed[provider, algorithm](value, request, control)

                stage = "execute"
                if model is not None:
                    output = model.bind(request, values, control)
                    if output is not None:
                        return _ports(output, node.output_ports, schemas)
                devices = None
                if "device.runtime" in manifest.capabilities:
                    from .node_sdk_devices import bind_devices

                    devices = bind_devices(
                        request, control, leases, manifest, invocation_id
                    )
                device_action = None

                def reserve_device(identity):
                    """短连接须在动态参数解析后、真正通信前占用同一物理键。"""
                    from backend.service.application.workflows.node_resources import resource_usage

                    control.checkpoint()
                    context = request.runtime_context
                    root = getattr(context, "node_pack_root", None) or getattr(getattr(context, "dataset_storage", None), "root_dir", None)
                    if not root or not isinstance(identity, str) or not identity.startswith("device:"):
                        raise InvalidRequestError("无法核对设备物理身份")
                    leases.enter_context(resource_usage(root, [identity]))
                    control.checkpoint()

                if "device_operation_v1" in node.metadata:
                    project = getattr(request.runtime_context, "project_worker", None)
                    if project is None or "device.provider" not in manifest.capabilities:
                        raise InvalidRequestError("该设备操作仅允许在已启动的工作流实例中执行")
                    device_action = project.bind(request.node_id, values, control)
                result = handler(
                    Invocation(
                        device_action=device_action,
                        reserve_device=reserve_device if "device.provider" in manifest.capabilities and not inspecting else None,
                        node_pack_id=manifest.node_pack_id,
                        node_pack_version=manifest.version,
                        definition=definition,
                        node_id=request.node_id,
                        invocation_id=invocation_id,
                        run_id=str(
                            request.execution_metadata.get("workflow_run_id") or ""
                        ),
                        purpose="preview"
                        if request.execution_metadata.get("_preview_execution")
                        else "workflow",
                        parameters=_readonly(args),
                        inputs=_readonly(values),
                        control=control,
                        call=call,
                        resources=resources,
                        vision=vision,
                        cloud=cloud,
                        devices=devices,
                        acquire_session=bind_session_pool(
                            request,
                            control,
                            leases,
                            manifest.node_pack_id,
                            manifest.version,
                        )
                        if {"model.pool", "session.pool"}.intersection(manifest.capabilities)
                        else None,
                        run_resource=bind_run_resource(
                            request, control, manifest.node_pack_id, manifest.version
                        )
                        if "run.resources" in manifest.capabilities
                        else None,
                    )
                )
                control.checkpoint()
                stage = "outputs"
                # 点云显示体含有界 Base64 数组，按宿主点云策略单独限额。
                if inspecting:
                    return _json_value(
                        result, max_bytes=cloud.policy.preview.max_body_bytes
                    )
                if preview:
                    return _ports(
                        result, node.output_ports, schemas, max_bytes=limit + 64
                    )
                if vision:
                    outputs = _ports(result, node.output_ports, schemas)
                    vision.verify(outputs, image_outputs)
                    return outputs
                if images:
                    result = images.resolve_sources(result)
                if not image_outputs:
                    return _ports(result, node.output_ports, schemas)
                if type(result) not in (dict, MappingProxyType):
                    raise ValueError("节点输出必须是端口映射")
                plain, matrices = prepare_image_ports(result, image_outputs)
                outputs = _ports(
                    plain,
                    tuple(p for p in node.output_ports if p.name not in matrices),
                    schemas,
                )
            location = (
                args.get("save_location")
                if "image.save" in manifest.capabilities
                else None
            )
            if location and (
                len(matrices) != 1
                or any(isinstance(v, (list, tuple)) for v in matrices.values())
            ):
                raise ValueError("保存到指定文件仅支持单图输出")
            outputs.update(publish_images(request, matrices, save_location=location))
            return outputs
        except (OperationCancelledError, OperationTimeoutError):
            raise
        except ImageDecodeError as exc:
            # 仅保留宿主解码的公开字段，不能透传节点自定义的错误原文或图片路径。
            details = {"node_id": request.node_id}
            if exc.details.get("transport_kind") in ("memory", "storage", "local-path", "local-buffer"):
                details["transport_kind"] = exc.details["transport_kind"]
            if exc.details.get("media_type") in ("image/png", "image/jpeg", "image/bmp", "image/tiff", "image/webp"):
                details["media_type"] = exc.details["media_type"]
            raise InvalidRequestError("图片节点无法读取输入图片", details=details) from None
        except DeviceError as exc:
            from .node_sdk_devices import device_failure

            raise device_failure(
                manifest, exc, node.node_type_id, invocation_id
            ) from None
        except NodeError as exc:
            # 对外仅提供清单声明的固定提示，禁止透传脚本异常、参数和调试上下文。
            messages = manifest.metadata.get("inputErrors")
            message = (
                messages.get(exc.code)
                if type(messages) is dict and type(exc.code) is str
                else None
            )
            raise InvalidRequestError(
                message
                if type(message) is str and 0 < len(message) <= 256
                else "节点输入或配置无效",
                details={
                    "node_type_id": node.node_type_id,
                    "invocation_id": invocation_id,
                    "stage": stage,
                },
            ) from None
        except TimeoutError:
            raise OperationTimeoutError(
                "受管节点执行超时",
                details={
                    "node_type_id": node.node_type_id,
                    "invocation_id": invocation_id,
                },
            ) from None
        except Exception as exc:  # noqa: BLE001 - 第三方异常统一脱敏，不能暴露业务数据。
            if "cloud.process" in manifest.capabilities and isinstance(
                exc, WorkflowInputError
            ):
                from .node_sdk_metrology import cloud_input_error

                raise cloud_input_error(exc) from None
            if (
                "cloud.process" in manifest.capabilities
                and stage != "outputs"
                and isinstance(exc, (InvalidRequestError, SchemaError, ParameterError))
            ):
                raise InvalidRequestError(
                    "三维节点输入、参数或资源引用无效",
                    details={
                        "node_type_id": node.node_type_id,
                        "invocation_id": invocation_id,
                        "stage": stage,
                    },
                ) from None
            if stage == "inputs" and "device.runtime" in manifest.capabilities:
                raise InvalidRequestError(
                    "设备节点输入或配置无效",
                    details={
                        "node_type_id": node.node_type_id,
                        "invocation_id": invocation_id,
                        "stage": stage,
                        "trigger_status": "not_issued",
                    },
                ) from None
            # 错误定位只提供校验类型和规则，避免输出用户数据及节点内部错误原文。
            reason = (
                type(exc).__name__
                if type(exc)
                in (
                    ValueError,
                    TypeError,
                    SchemaError,
                    ParameterError,
                    KeyError,
                    AttributeError,
                    RuntimeError,
                )
                else "node_error"
            )
            raise ServiceConfigurationError(
                "受管节点调用失败",
                details={
                    "reason": reason,
                    "node_type_id": node.node_type_id,
                    "invocation_id": invocation_id,
                    "stage": stage,
                },
            ) from None

    return invoke


def register_sdk(
    manifest: NodePackManifest,
    nodes: tuple[NodeDefinition, ...],
    entrypoint,
    schemas,
    algorithms,
    registry,
) -> None:
    """先收集本包所有声明的回调，再向临时注册表一次提交。"""
    if "cloud.process" in manifest.capabilities:
        from .node_sdk_metrology import cloud_validators

        schemas = cloud_validators(schemas)
    definitions = MappingProxyType(
        {
            node.node_type_id: Definition(
                node.node_type_id,
                node.version,
                MappingProxyType({p.name: p.payload_type_id for p in node.input_ports}),
                MappingProxyType(
                    {p.name: p.payload_type_id for p in node.output_ports}
                ),
            )
            for node in nodes
        }
    )
    handlers = {}
    bound_operations = {}
    models = {}
    by_type = {node.node_type_id: node for node in nodes}

    def register_operation(key, name):
        """操作由宿主执行，节点作者不能获得内部执行请求或直接进入服务层。"""
        from .node_operations import bind_operation

        if not active or key not in definitions or key in handlers:
            raise ValueError("无效的操作登记")
        bound_operations[key] = bind_operation(by_type[key], name, manifest.capabilities)
        handlers[key] = None

    def register_model(key, provider):
        """加载器由宿主生成 model 输出，禁止作者另行登记或冒用其他包的类型。"""
        from amvar_node_sdk import ModelProvider

        from .node_sdk_models import PackageModel

        if (
            not active
            or type(provider) is not ModelProvider
            or "model.loader" not in manifest.capabilities
        ):
            raise ValueError("未声明模型加载能力")
        if (
            key in handlers
            or key in models
            or key in provider.consumers
            or models.keys() & provider.consumers.keys()
        ):
            raise ValueError("模型登记重复")
        for callback, arity in (
            (provider.load, 1),
            (provider.warmup, 2),
            (provider.validate, 3),
            (provider.close, 1),
        ):
            if inspect.iscoroutinefunction(callback):
                raise ValueError("模型生命周期不接受异步回调")
            inspect.signature(callback).bind(*([None] * arity))
        provider_binding = PackageModel(key, provider, by_type)
        handlers[key] = None
        models[key] = provider_binding
        models.update(dict.fromkeys(provider_binding.consumers, provider_binding))

    startups = {}
    previews = {}
    exports = {}
    expected = {a.id for a in manifest.algorithms}
    active = True

    def add(target, names, key, callback, count):
        """禁止未声明、重复、异步或在注册期外登记处理器。"""
        if (
            not active
            or key not in names
            or key in target
            or not callable(callback)
            or inspect.iscoroutinefunction(callback)
        ):
            raise ValueError("无效的回调登记")
        inspect.signature(callback).bind(*([None] * count))
        target[key] = callback

    def register_startup(keys, callback):
        """仅允许声明预连接的本包节点登记一次。"""
        if (
            type(keys) is not tuple
            or not keys
            or len(set(keys)) != len(keys)
            or any(
                key not in by_type
                or by_type[key].metadata.get("worker_startup") is not True
                or any(key in group for group in startups)
                for key in keys
            )
        ):
            raise ValueError("Worker 启动登记无效")
        add(startups, (keys,), keys, callback, 2)

    providers = {}

    def register_device_provider(key, provider):
        """驱动只能登记本包操作节点已经声明的协议，注册过程不得连接设备。"""
        from amvar_node_sdk.devices import DeviceProvider

        if (
            not active or not isinstance(provider, DeviceProvider)
            or key in providers or not any(
                node.metadata.get("device_operation_v1", {}).get("driver") == key for node in nodes
            )
        ):
            raise ValueError("设备提供方无效或未声明")
        for callback, arity in (
            (provider.identity, 1), (provider.channel, 2), (provider.open, 2),
            (provider.execute, 5), (provider.close, 1),
        ):
            if inspect.iscoroutinefunction(callback):
                raise ValueError("设备提供方仅支持同步方法")
            inspect.signature(callback).bind(*([None] * arity))
        providers[key] = provider

    inspectors = {}

    def register_inspector(key, port, callback):
        """仅为本包已声明的输入端口挂载检查器。"""
        if key not in definitions or port not in definitions[key].inputs:
            raise ValueError("预览输入端口未声明")
        add(inspectors, ((key, port),), (key, port), callback, 1)

    def register_preview(key, callback):
        """只登记本包交互预览。"""
        if (
            key not in by_type
            or by_type[key].metadata.get("interactive_preview") is not True
        ):
            raise ValueError("预览登记无效")
        add(previews, definitions, key, callback, 1)

    try:
        result = entrypoint(
            Registrar(
                definitions,
                lambda key, callback: add(handlers, definitions, key, callback, 1),
                lambda key, callback: add(exports, expected, key, callback, 2),
                register_model,
                register_operation=register_operation if "operation.v1" in manifest.capabilities else None,
                register_device_provider=register_device_provider
                if "device.provider" in manifest.capabilities
                else None,
                register_input_inspector=register_inspector
                if {"cloud.process", "cloud.preview"}.issubset(manifest.capabilities)
                else None,
                load_driver=binding_loader(manifest.node_pack_id)
                if "device.driver" in manifest.capabilities
                else None,
                register_worker_startup=register_startup
                if "device.runtime" in manifest.capabilities
                else None,
                register_interactive_preview=register_preview
                if "device.preview" in manifest.capabilities
                else None,
            )
        )
        if (
            result is not None
            or handlers.keys() != definitions.keys()
            or bound_operations.keys() != {
                key for key, node in by_type.items() if "operation_v1" in node.metadata
            }
            or exports.keys() != expected
        ):
            raise ValueError("登记与声明不符")
    except Exception:  # noqa: BLE001 - 注册器不转发作者代码中的异常文本。
        raise ServiceConfigurationError(
            "节点包登记失败", details={"node_pack_id": manifest.node_pack_id}
        ) from None
    finally:
        active = False
    lock = Lock()
    for spec in manifest.algorithms:
        algorithms[manifest.node_pack_id, spec.id] = _algorithm(
            exports[spec.id],
            spec,
            manifest.timeout.max_seconds,
            lock,
        )
    allowed = {
        (dep.node_pack_id, name): algorithms[dep.node_pack_id, name]
        for dep in manifest.dependencies
        for name in dep.algorithms
    }
    for node in nodes:
        key = node.node_type_id
        if key in bound_operations:
            registry.register_python_callable(node, bound_operations[key])
            continue
        registry.register_python_callable(
            node,
            _adapt(
                manifest,
                node,
                definitions[key],
                handlers[key],
                schemas,
                allowed,
                models.get(key),
            ),
        )
        if key in models and models[key].key == key:
            registry.register_model_session_provider(key, models[key])

    for (key, port), callback in inspectors.items():
        registry.register_input_inspector(
            key,
            port,
            _adapt(
                manifest,
                by_type[key],
                definitions[key],
                callback,
                schemas,
                allowed,
                inspecting=True,
            ),
        )

    for driver, provider in providers.items():
        registry.register_device_provider(driver, manifest.node_pack_id, manifest.version, provider)
    if startups or previews:
        from .node_sdk_devices import bind_startup, preview_selector

        for keys, callback in startups.items():
            registry.register_worker_startup(keys, bind_startup(manifest, callback, by_type))
        for key, callback in previews.items():
            registry.register_interactive_preview(key, preview_selector(callback))
