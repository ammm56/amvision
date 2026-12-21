"""工作台专用的有界多帧预览，不向工作流图像注册表累积帧。"""

from contextlib import ExitStack, contextmanager, nullcontext
from math import isfinite
from time import monotonic
from uuid import uuid4

from jsonschema import Draft202012Validator

from amvar_node_sdk.devices import (
    DeviceCancelled,
    DeviceFault,
    DeviceInputError,
)
from amvar_node_sdk.values import build_value_payload

from ..spec import EXPOSURE, NODE_SPECS, QUALITY, ROI_KEYS, WHITE, schema
from .capture import capture_record, clear_pending, convert_output, trigger_frame
from .controls import CHANNELS, MODES, TIMINGS, validate_controls
from .guard import mark_pending
from .sessions import consume, open_session


def publish_frame(display, request, image, metadata, index):
    """按原始宽高保留坐标系，向固定显示端口推送限长边的 JPEG。"""
    import cv2

    height, width = image.shape[:2]
    scale = min(1, 1280 / max(width, height))
    if scale < 1:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    if image.ndim == 3 and image.shape[2] == 4:
        image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise DeviceFault("MVS 预览图编码失败")
    display.publish(
        encoded.tobytes(),
        "海康相机实时预览",
        {**metadata, "index": index},
        {
            "width": image.shape[1],
            "height": image.shape[0],
            "source_width": width,
            "source_height": height,
            "display_scale": scale,
        },
    )


TUNABLE = {
    *EXPOSURE,
    *WHITE,
    *QUALITY,
    *(TIMINGS.keys() - {"strobe_invert"}),
    "roi_mode",
    *ROI_KEYS,
    "pixel_format",
    "output_format",
    "interval_ms",
}
LIVE_SCHEMA = Draft202012Validator(
    schema(
        {
            key: NODE_SPECS["preview-stream"].parameters["properties"][key]
            for key in TUNABLE
        }
    )
)
MANUAL = {
    "exposure_us": ("ExposureTime", "ExposureAuto"),
    "gain_db": ("Gain", "GainAuto"),
}


def desired_settings(initial: dict, changes: dict) -> dict:
    """每个版本均相对启动参数给出完整覆盖，不依赖可能被合并的中间版本。"""
    if not LIVE_SCHEMA.is_valid(changes) or any(
        isinstance(v, float)
        and (not isfinite(v) or k in (*ROI_KEYS, "interval_ms", *TIMINGS))
        for k, v in changes.items()
    ):
        raise DeviceInputError("预览调节包含不支持的参数或数值")
    base = dict(initial)
    if "roi_mode" in changes:
        for key in ROI_KEYS:
            base.pop(key, None)
    if changes.keys() & TIMINGS.keys() and not initial.get("strobe_enabled"):
        raise DeviceInputError("未在启动前确认频闪，禁止在线启用输出")
    for mode, manual, prefix in (
        ("exposure_mode", ("exposure_us",), "auto_exposure_"),
        ("gain_mode", ("gain_db",), "auto_gain_"),
        ("white_balance_mode", tuple(CHANNELS), "balance_"),
    ):
        if mode in changes:
            if changes[mode] != "manual":
                for name in manual:
                    base.pop(name, None)
            if prefix.startswith("auto_") and changes[mode] not in MODES:
                for name in list(base):
                    if name.startswith(prefix):
                        base.pop(name)
        elif changes.keys() & set(manual) and base.get(mode) in MODES:
            base[mode] = "manual"
            if prefix.startswith("auto_"):
                for name in list(base):
                    if name.startswith(prefix):
                        base.pop(name)
    for field in ("gamma", "black_level"):
        if changes.get(field + "_enabled") is False:
            base.pop(field, None)
            if field == "gamma":
                base.pop("gamma_selector", None)
    if changes.get("gamma_selector") == "sRGB":
        base.pop("gamma", None)
    desired = {**base, **changes}
    validate_controls(desired)
    return desired


@contextmanager
def preview_grabbing(s, external: bool):
    """外部预览在整次布防期间维持未决保护，正常停止确认停流才清除。"""
    if not external:
        with s.device.stream():
            yield
        return
    mark_pending(s.marker, uuid4().hex, s.generation)
    try:
        with s.device.stream(external=True):
            yield
    except DeviceCancelled as error:
        if not error.details.get("cleanup_failures"):
            clear_pending(s)
        raise
    else:
        clear_pending(s)


class LiveSettings:
    """在同一次打开中管理流和生效参数。仅配置错误可退回上一组，SDK 异常终止。"""

    def __init__(self, session, streams: ExitStack, initial: dict):
        """streams 负责退出前停流，session 随后逆序恢复设备。"""
        self.s = session
        self.streams = streams
        self.initial = self.current = initial
        self.continuous = (
            session.settings.require("AcquisitionMode").value == "Continuous"
        )
        self.revision = self.applied = 0
        self.error = ""
        self.external = initial.get("trigger_source") == "hardware"
        self.start(initial)

    def start(self, p: dict):
        """按停流状态回读能力，避免取流锁定导致窗口控件始终只读。"""
        self.actual = self.s.settings.prepare(p)
        self.features = self.s.settings.query(
            {
                "groups": [
                    "roi",
                    "exposure",
                    "format",
                    "quality",
                    "white_balance",
                    "io",
                    "trigger",
                ]
            },
            inspect=True,
        )
        self.streaming = False

    def arm(self):
        """订阅和取消检查完成后才允许布防。启流失败直接退出。"""
        if self.continuous and not self.streaming:
            self.streams.enter_context(preview_grabbing(self.s, self.external))
            self.streaming = True

    def can_write(self, changed: set, desired: dict) -> bool:
        """只有流中可写且已处于手动模式的字段才能原位调节。"""
        for key in changed - {"interval_ms", "output_format"}:
            # 外部边沿可能已产生排队帧，停流清缓存后才能把新帧关联到新版本。
            if self.external:
                return False
            if key not in MANUAL or key not in desired:
                return False
            name, auto = MANUAL[key]
            mode = self.s.device.read(auto)
            if (
                mode.access != "unsupported" and mode.value != "Off"
            ) or self.s.device.read(name).access != "rw":
                return False
        return True

    def adjust(self, changes: dict):
        """一组曝光与增益全部核对通过后才生效，历史只保留各字段首次写入前的值。"""
        settings = self.s.settings
        checkpoint = len(settings.history)
        try:
            settings.exposure(changes)
            confirmed = {
                MANUAL[key][0]: settings.require(MANUAL[key][0]).value
                for key in changes
            }
        except DeviceInputError:
            settings.restore(checkpoint)
            raise
        previous = {name for name, _ in settings.history[:checkpoint]}
        settings.history[checkpoint:] = [
            item for item in settings.history[checkpoint:] if item[0] not in previous
        ]
        self.actual.update(confirmed)
        for name, value in confirmed.items():
            self.features[name] = {**self.features[name], "value": value}

    def update(self, command: dict):
        """在两次触发之间串行处理最新请求，窗口或设备格式变化时停流并清队列。"""
        self.revision = command["revision"]
        try:
            desired = desired_settings(self.initial, command["parameters"])
            changed = {k for k in TUNABLE if self.current.get(k) != desired.get(k)}
            if self.can_write(changed, desired):
                self.adjust({k: desired[k] for k in changed & MANUAL.keys()})
            else:
                self.streams.close()
                self.s.settings.restore()
                try:
                    self.start(desired)
                except DeviceInputError:
                    self.s.settings.restore()
                    try:
                        self.start(self.current)
                    except DeviceInputError as recovery_error:
                        raise DeviceFault(
                            "无法恢复上一组预览参数，已停止取图"
                        ) from recovery_error
                    raise
        except DeviceInputError as error:
            self.error = str(error) + " " + str(error.details.get("feature", ""))
            return
        self.current = desired
        self.applied = self.revision
        self.error = ""

    def feedback(self):
        """帧携带已处理和实际生效的版本，允许跳帧、合并请求和识别拒写。"""
        for name, auto in (*MANUAL.values(), ("BalanceRatio", "BalanceWhiteAuto")):
            if self.actual.get(auto) not in (None, "Off"):
                mode = self.s.device.read(auto)
                if mode.access in ("ro", "rw"):
                    self.actual[auto] = mode.value
                    self.features[auto] = {**self.features[auto], "value": mode.value}
                value = self.s.device.read(name)
                if value.access in ("ro", "rw"):
                    self.actual[name] = value.value
                    self.features[name] = {**self.features[name], "value": value.value}
        return {
            "revision": self.revision,
            "applied_revision": self.applied,
            "parameter_error": self.error,
            "settings": dict(self.actual),
            "features": dict(self.features),
            "interval_ms": self.current.get("interval_ms", 200),
        }


def preview_stream(request, scope, sdk_factory, p, control, record):
    """普通图按帧数执行，调试页保持同一次调用，直到停止、失去订阅或到达总时限。"""
    display = request.devices.preview
    if display is None:
        raise DeviceInputError("海康连续预览仅可在工作台预览中执行")
    interactive = p.get("interactive", False)
    session = open_session(scope, sdk_factory, p, {}, control)
    with consume(scope, session.reference(), closing=True) as s, ExitStack() as streams:
        live = LiveSettings(s, streams, p)
        next_frame = monotonic()
        next_display = 0.0
        displayed_revision = -1
        while interactive or s.shots < p.get("frame_limit", 100):
            if s.shots:
                delay = 0 if live.external else max(0, next_frame - monotonic())
                if (
                    control.remaining_seconds()
                    <= delay + p.get("frame_timeout_ms", 2000) / 1000 + 0.25
                ):
                    break
                control.wait_interruptibly(delay)
            control.checkpoint()
            if interactive:
                command = display.poll(live.revision)
                if command.get("stop"):
                    raise DeviceCancelled("交互预览已断开")
                if command:
                    live.update(command)
            control.checkpoint()
            live.arm()
            next_frame = monotonic() + live.current.get("interval_ms", 200) / 1000
            record.update(capture_record(request), **s.identity)
            with (
                nullcontext() if live.continuous else preview_grabbing(s, live.external)
            ):
                image, received = trigger_frame(
                    request, s, live.current, live.actual, control, record, drain=True
                )
            if not live.external:
                clear_pending(s)
            control.checkpoint()
            # 外部信号决定取帧节奏。持续归还相机缓冲，只限制向工作台编码和推送的次数。
            # 新版本（包括拒写）的第一帧必须送达，防止界面等待已被合并的反馈。
            if interactive and live.external:
                now = monotonic()
                if now < next_display and displayed_revision == live.revision:
                    del image
                    continue
                next_display = now + live.current.get("interval_ms", 200) / 1000
                displayed_revision = live.revision
            image, metadata = convert_output(
                image, received, live.current.get("output_format", "auto")
            )
            if interactive:
                metadata.update(live.feedback())
            publish_frame(display, request, image, metadata, s.shots)
            del image
        control.checkpoint()
        return {
            "summary": build_value_payload(
                {
                    **s.identity,
                    **metadata,
                    "frame_count": s.shots,
                    "settings": live.actual,
                    "features": live.features,
                }
            )
        }
