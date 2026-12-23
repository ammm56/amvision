"""在 amvar 注册海康相机节点，注册和目录检查均不加载厂商 SDK。"""

from math import isfinite
from time import monotonic

from jsonschema import Draft202012Validator

from amvar_node_sdk import Invocation
from amvar_node_sdk.devices import (
    DeviceError,
    DeviceFault,
    DeviceInputError,
)
from amvar_node_sdk.values import build_value_payload, plain_json

from ..spec import NODE_SPECS, PREFIX
from .baseline import BaselineError
from .capture import capture, capture_record, elapsed_ms, identifiers
from .connections import manager_for, runtime_manager
from .controls import validate_controls
from .live import preview_stream
from .mvs import MvsSdk, load_binding
from .sessions import consume, open_session
from .startup import startup_devices
from .timing import DeviceBudget


def parameters(key: str, raw: dict) -> dict:
    """同时校验静态配置和工作流动态绑定，避免非有限值与浮点 ROI 进入 SDK。"""
    raw = plain_json(raw)
    spec = NODE_SPECS[key].parameters
    error = next(Draft202012Validator(spec).iter_errors(raw), None)
    if error:
        raise DeviceInputError(
            "MVS 节点配置不符合约束",
            details={"path": list(error.path), "rule": error.validator},
        )
    p = dict(raw)
    overrides = p.pop("overrides", {})
    if p.keys() & overrides.keys():
        raise DeviceInputError("本拍设置重复指定")
    p.update(overrides)
    for name, item in p.items():
        if isinstance(item, float) and (
            not isfinite(item) or spec["properties"][name]["type"] == "integer"
        ):
            raise DeviceInputError(f"MVS 参数 {name} 数值无效")
    if "preconnect_on_start" in p and (
        p.get("connection_scope") != "runtime"
        or p.get("device_mode", "standalone") != "standalone"
    ):
        raise DeviceInputError("只有常连接的打开或独立采集节点可设置预连接")
    validate_controls(p)
    return p


class Handlers:
    """注册时注入 SDK 工厂。工作流无法切换为模拟设备或加载外部模块。"""

    def __init__(self, sdk_factory):
        """sdk_factory 只在诊断、枚举和打开设备时调用。"""
        self.sdk_factory = sdk_factory

    def prepare_worker(self, nodes, runtime_context) -> None:
        """只传递经核验的静态设备描述，不执行设置、灯控、放行或采集节点。"""
        devices = startup_devices(nodes, parameters)
        if devices:
            runtime_manager(runtime_context).preconnect(devices, self.sdk_factory)

    def __call__(self, request: Invocation) -> dict:
        """按声明的类型分发，并在失败时保留拍摄状态。"""
        key = request.definition.node_type_id.removeprefix(PREFIX)
        record = (
            capture_record(request)
            if key in ("capture-frame", "preview-stream")
            else {}
        )
        started = monotonic()
        try:
            result = self.execute(key, request, record)
        except DeviceError as error:
            if record:
                error.details.update(record, elapsed_ms=elapsed_ms(started))
            if isinstance(error, BaselineError):
                raise DeviceFault("相机基线异常，需现场核对", details=error.details) from error
            raise
        except Exception as error:
            raise DeviceFault(
                "MVS 节点执行异常",
                details={
                    **record,
                    "elapsed_ms": elapsed_ms(started),
                    "exception": type(error).__name__,
                },
            ) from error
        if record:
            result["summary"]["value"]["elapsed_ms"] = elapsed_ms(started)
        return result

    def execute(self, key: str, request: Invocation, record: dict) -> dict:
        """区分独立拍摄和显式会话，拒绝静默改换设备。"""
        interactive = key == "preview-stream" and interactive_preview(
            request.parameters
        )
        control = DeviceBudget.start(request, 1800 if interactive else 30)
        control.checkpoint()
        p = parameters(key, request.parameters)
        if key == "diagnose":
            return {"summary": build_value_payload(self.sdk_factory().diagnose())}
        if key == "enumerate":
            sdk = self.sdk_factory()
            with sdk.runtime():
                devices = [
                    candidate.identity
                    for candidate in sdk.devices(p.get("transport", "all"))
                ]
            return {
                "devices": build_value_payload(devices),
                "summary": build_value_payload({"count": len(devices)}),
            }
        scope = request
        if key == "preview-stream":
            return preview_stream(request, scope, self.sdk_factory, p, control, record)
        ref = request.vision.inputs.get("session")
        ids = identifiers(request)
        standalone = (
            key == "capture-frame"
            and p.get("device_mode", "standalone") == "standalone"
        )
        if key == "open-device" or standalone:
            if ref is not None or not p.get("serial_number"):
                raise DeviceInputError("独立打开设备须填写序列号，且不能接入会话")
            manager = manager_for(request, scope, p)
            session = open_session(
                scope,
                self.sdk_factory,
                p,
                ids,
                control,
                manager=manager,
                production=request.devices.worker is not None,
            )
            if key == "open-device":
                return {
                    "session": session.reference(),
                    "summary": build_value_payload(
                        {
                            **session.identity,
                            **ids,
                            "generation": session.generation,
                            **session.connection_summary(),
                        }
                    ),
                }
            ref = session.reference()
        elif key == "capture-frame" and (
            "serial_number" in p
            or "expected_model" in p
            or "connection_scope" in p
            or p.get("transport", "all") != "all"
        ):
            raise DeviceInputError("会话拍摄不能指定设备身份、接口或连接方式")
        closing = standalone or key == "close-device"
        with consume(scope, ref, closing=closing) as s:
            control.checkpoint()
            if key == "capture-frame":
                result = capture(request, s, p, ids, control, record)
            elif key == "close-device":
                result = {
                    "summary": build_value_payload(
                        {**s.identity, "closed": True, "shot_count": s.shots}
                    )
                }
            else:
                result = s.call(_settings_result, s, key, p, control)
            control.checkpoint()
        if key in ("capture-frame", "close-device") and s.slot is not None:
            result["summary"]["value"].update(s.connection_summary(closing=closing))
        if not closing:
            result["session"] = s.reference()
        return result


def _settings_result(s, key, p, control):
    """在会话所在线程检查取消，再执行查询或写入并生成本次配置回读。"""
    control.checkpoint()
    if key in ("inspect-features", "read-settings"):
        inspect = key == "inspect-features"
        values = s.settings.query(p, inspect=inspect)
        result = {"features" if inspect else "settings": build_value_payload(values)}
    else:
        before = len(s.settings.history)
        actual = s.settings.configure(key, p)
        # ROI 临时移动偏移量、切换选择器不会单独增加配置版本。
        original = dict(reversed(s.settings.history[before:]))
        if "BalanceRatio" in original or any(
            actual.get(name) != old for name, old in original.items()
        ):
            s.revision += 1
        result = {
            "summary": build_value_payload(
                {
                    "config_revision": s.revision,
                    "requested": p,
                    "settings": actual,
                }
            )
        }
    return result


def interactive_preview(parameters: dict[str, object]) -> bool:
    """仅实时调参模式需要轮询预览控制和扩展超时。"""
    return parameters.get("interactive") is True


def register(context) -> None:
    """向节点包加载器注册目录内全部 handler。"""
    load_driver = context.load_driver
    handler = Handlers(lambda: MvsSdk(load_binding(load_driver)))
    register_handlers(context, handler)


def register_handlers(context, handler):
    """正式入口与模拟设备共用 SDK 注册校验。"""
    for key in NODE_SPECS:
        context.register_python_callable(PREFIX + key, handler)
    context.register_interactive_preview(PREFIX + "preview-stream", interactive_preview)
    context.register_worker_startup(
        (PREFIX + "open-device", PREFIX + "capture-frame"), handler.prepare_worker
    )
    from .project_device import register_project_camera

    register_project_camera(context, handler.sdk_factory, parameters)
