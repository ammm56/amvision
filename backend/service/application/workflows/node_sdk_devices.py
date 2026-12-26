"""设备授权只绑定当前包版本、运行和已验证的正式 Worker。"""

import re
from contextlib import contextmanager
from dataclasses import asdict
from math import isfinite

from amvar_node_sdk.devices import (
    DeviceAccess,
    DeviceBusy,
    DeviceCancelled,
    DeviceConflict,
    DeviceError,
    DeviceFault,
    DeviceInputError,
    DeviceOwner,
    DevicePreview,
    DeviceTimeout,
    DeviceWatch,
    DeviceWorker,
    StartupNode,
)
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
    OperationTimeoutError,
    ResourceConflictError,
    ResourceInUseError,
    ServiceConfigurationError,
)
from backend.service.application.runtime.resource_scope import (
    get_or_create_workflow_resource_scope,
)

from .node_sdk_adapter import _json_value, _readonly
from .preview.display import PreviewDisplayCapture
from .service_runtime.context import WorkflowServiceNodeRuntimeContext
from .service_runtime.worker_resources import WorkflowWorkerIdentity


def device_failure(manifest, error, node_type_id=None, invocation_id=None):
    """只转发预声明文案、受限状态和标识，过滤设备参数、路径及第三方异常。"""
    kind = ServiceConfigurationError
    details = {"node_pack_id": manifest.node_pack_id}
    if node_type_id:
        details.update(node_type_id=node_type_id, invocation_id=invocation_id)
    message = "受管设备操作失败，请核对设备状态"
    from amvar_node_sdk.devices import DeviceOutcomeUnknown
    from .project_runtime.channel import FrameUnavailable

    if isinstance(error, FrameUnavailable):
        return InvalidRequestError(FrameUnavailable.description, details={**details, "reason": "frame_unavailable"})
    if isinstance(error, DeviceOutcomeUnknown):
        return kind("设备动作结果未知，请核对设备状态，禁止直接重复执行",
                    details={**details, "action_status": "unknown"})
    if "device.runtime" in manifest.capabilities:
        for cls, mapped in (
            (DeviceInputError, InvalidRequestError),
            (DeviceConflict, ResourceConflictError),
            (DeviceBusy, ResourceInUseError),
            (DeviceCancelled, OperationCancelledError),
            (DeviceTimeout, OperationTimeoutError),
        ):
            if isinstance(error, cls):
                kind = mapped
                break
        allowed = manifest.metadata.get("deviceMessages")
        if (
            isinstance(allowed, list)
            and type(error.message) is str
            and 0 < len(error.message) <= 256
            and error.message in allowed
        ):
            message = error.message
        if type(error.details) is dict:
            for name, pattern in (
                ("capture_id", r"[0-9a-f]{32}"),
                ("sdk_code", r"0x[A-F0-9]{8}"),
                (
                    "trigger_status",
                    r"not_issued|arming_external|waiting_external|issued_unknown|acknowledged|frame_received",
                ),
            ):
                value = error.details.get(name)
                if type(value) is str and re.fullmatch(pattern, value):
                    details[name] = value
    return kind(message, details=details)


def bind_worker(manifest, context, check):
    """只向经身份核验的正式进程分配单个包版本的管理器。"""
    if not isinstance(context, WorkflowServiceNodeRuntimeContext) or not isinstance(
        context.worker_identity, WorkflowWorkerIdentity
    ):
        return None
    owner = DeviceOwner(**asdict(context.worker_identity))
    provider = manifest.display_name
    watch = context.resource_watch
    scope = context.process_resource_scope
    key = ("sdk.devices", manifest.node_pack_id, manifest.version)

    def acquire(factory, closer):
        """登记管理器，关闭和撤销状态不依赖已过期的调用。"""
        check()
        if not callable(factory) or not callable(closer):
            raise ValueError("设备资源工厂无效")

        def create():
            """监督入口与管理器同寿命，注销不能影响其他提供方。"""
            registered = False

            def register(handler):
                """维护只接收宿主已核验的请求。"""
                nonlocal registered

                def apply(command):
                    """宿主会再次校验返回的设备状态与状态令牌。"""
                    try:
                        return _json_value(handler(_json_value(command)))
                    except DeviceError as error:
                        raise device_failure(manifest, error) from None
                    except Exception:  # noqa: BLE001 - 第三方维护异常不对外透传
                        raise ServiceConfigurationError("设备维护失败") from None

                watch.register_device_handler(provider, apply)
                registered = True

            def unregister():
                """仅撤销本管理器实际登记的维护入口。"""
                nonlocal registered
                if registered:
                    watch.unregister_device_handler(provider)
                    registered = False

            def publish(name, status):
                """仅更新本提供方的快照。"""
                return registered and watch.publish(
                    name, _json_value(status), provider=provider
                )

            def available():
                """超期实例禁止继续提供设备。"""
                try:
                    watch.check_available()
                except ServiceConfigurationError:
                    raise DeviceFault(
                        "Worker 资源操作超期或清理失败，禁止继续复用"
                    ) from None

            @contextmanager
            def operation(name, seconds):
                """限制后台单次维护操作的时长。"""
                if (
                    type(name) is not str
                    or not isfinite(seconds)
                    or not 0 < seconds <= manifest.timeout.max_seconds
                ):
                    raise ValueError("设备操作时限无效")
                with watch.operation(name[:128], seconds):
                    yield

            binding = DeviceWatch(
                available,
                operation,
                watch.fail,
                publish,
                lambda name: registered and watch.remove(name, provider=provider),
                register,
                unregister,
            )
            try:
                return factory(binding), unregister
            except BaseException:
                unregister()
                raise

        def close(pair):
            """关闭异常交由 Worker 隔离，仍须注销维护入口。"""
            manager, unregister = pair
            try:
                closer(manager)
            finally:
                unregister()

        manager, _ = scope.get_or_create(key, create, close)
        return manager

    return DeviceWorker(owner, acquire)


def bind_startup(manifest, callback, definitions):
    """只复制允许预连接的静态配置。"""

    def prepare(nodes, context):
        """启动回调退出后禁止继续登记新资源。"""
        active = True

        def check():
            """核对启动回调有效期。"""
            if not active:
                raise RuntimeError("启动登记已结束")

        from .node_resources import reserve_worker_resources

        reserve_worker_resources(context, nodes, definitions)
        worker = bind_worker(manifest, context, check)
        if worker is None:
            raise ServiceConfigurationError("设备预连接缺少正式 Worker 身份")
        try:
            specs = tuple(
                StartupNode(
                    node.node_id,
                    node.node_type_id,
                    _readonly(_json_value(node.parameters)),
                )
                for node in nodes
                if node.enabled
            )
            callback(specs, worker)
        except DeviceError as error:
            raise device_failure(manifest, error) from None
        except Exception:  # noqa: BLE001 - 不泄露设备配置
            raise ServiceConfigurationError("设备预连接失败") from None
        finally:
            active = False

    return prepare


def preview_selector(callback):
    """参数副本不得影响正式执行。"""

    def select(parameters):
        """仅明确返回 True 才启用交互预览。"""
        try:
            return callback(_readonly(_json_value(parameters))) is True
        except Exception:  # noqa: BLE001 - 作者异常不得延长执行期限
            return False

    return select


def bind_devices(request, control, leases, manifest, invocation_id):
    """绑定会话资源、受限预览和取消信号。取消后仍允许显式归还设备。"""
    active = True
    scope = get_or_create_workflow_resource_scope(request.execution_metadata)
    prefix = ("sdk.device", manifest.node_pack_id, manifest.version)

    def invalidate():
        """退出调用时禁止继续使用提前回收入口。"""
        nonlocal active
        active = False

    leases.callback(invalidate)

    def checkpoint():
        """以 SDK 异常区分取消、超时和未知故障。"""
        try:
            control.checkpoint()
        except OperationCancelledError:
            raise DeviceCancelled("设备操作已取消") from None
        except OperationTimeoutError:
            raise DeviceTimeout("设备操作超时") from None

    def key(name):
        """禁止跨包或跨版本操作其他运行资源。"""
        if not active or type(name) is not str or not 0 < len(name) <= 256:
            raise ValueError("无效的设备会话键")
        return (*prefix, name)

    def register(name, value, closer):
        """在获取实际设备前登记清理方法。"""
        checkpoint()
        if not callable(closer):
            raise ValueError("无效的设备会话清理方法")
        scope.register(key(name), value, closer)

    display = request.execution_metadata.get("_runtime_preview_capture")
    preview = None
    if (
        "device.preview" in manifest.capabilities
        and request.node_definition.metadata.get("interactive_preview") is True
        and isinstance(display, PreviewDisplayCapture)
    ):

        def poll(revision):
            """工作台仅返回当前调用比指定版本更新的参数。"""
            checkpoint()
            if type(revision) is not int or revision < 0:
                raise ValueError("预览版本无效")
            return _json_value(
                display.bridge.call(
                    "preview-control",
                    invocation_id=invocation_id,
                    after_revision=revision,
                )
            )

        def publish(content, title, frame, dimensions):
            """固定预览类型、输出名和传输方式，资源标识由宿主签发。"""
            checkpoint()
            if (
                type(content) is not bytes
                or not 0 < len(content) <= 4 * 1024**2
                or not content.startswith(b"\xff\xd8")
                or type(title) is not str
                or len(title) > 128
                or type(dimensions) is not dict
                or dimensions.keys()
                != {"width", "height", "source_width", "source_height", "display_scale"}
                or any(
                    type(v) not in (int, float) or not isfinite(v) or v <= 0
                    for v in dimensions.values()
                )
            ):
                raise ValueError("设备预览帧无效")
            frame = _json_value(frame)
            descriptor = display.bridge.publish(content, "image/jpeg")
            display.node_display(
                request,
                "image",
                {
                    "type": "image-preview",
                    "title": title,
                    "frame": frame,
                    "image": {
                        **dimensions,
                        **descriptor,
                        "transport_kind": "preview-memory",
                    },
                },
            )

        preview = DevicePreview(poll, publish)

    return DeviceAccess(
        bind_worker(manifest, request.runtime_context, checkpoint),
        preview,
        checkpoint,
        register,
        lambda name: len(scope.close_resource(key(name))),
    )
