"""按设备当前能力读写参数。每次写入都记录逆操作，包含依赖字段。"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from math import isclose
from typing import Protocol

from amvar_node_sdk.devices import (
    DeviceFault,
    DeviceInputError,
)

from ..spec import PIXEL_ALIASES, PIXELS, ROI_KEYS
from . import controls

# 仅允许访问列出的 GenICam 特性，字段名不从业务请求拼接。
GROUPS = {
    "exposure": {
        "ExposureAuto": "enum",
        "ExposureTime": "float",
        "GainAuto": "enum",
        "Gain": "float",
        "AutoExposureTimeLowerLimit": "numeric",
        "AutoExposureTimeUpperLimit": "numeric",
        "AutoGainLowerLimit": "numeric",
        "AutoGainUpperLimit": "numeric",
    },
    "roi": {
        "Width": "int",
        "Height": "int",
        "OffsetX": "int",
        "OffsetY": "int",
        "PayloadSize": "int",
    },
    "format": {"PixelFormat": "enum", "ReverseX": "bool", "ReverseY": "bool"},
    "white_balance": {
        "BalanceWhiteAuto": "enum",
        "BalanceRatioSelector": "enum",
        "BalanceRatio": "numeric",
    },
    "quality": {
        "GammaEnable": "bool",
        "GammaSelector": "enum",
        "Gamma": "numeric",
        "BlackLevelEnable": "bool",
        "BlackLevel": "numeric",
    },
    "io": {
        "LineSelector": "enum",
        "LineMode": "enum",
        "LineSource": "enum",
        "LineInverter": "bool",
        "LineDebouncerTime": "int",
        "StrobeEnable": "bool",
        "StrobeLineDuration": "int",
        "StrobeLineDelay": "int",
        "StrobeLinePreDelay": "int",
    },
    "trigger": {
        "TriggerActivation": "enum",
        "TriggerSelector": "enum",
        "TriggerMode": "enum",
        "TriggerSource": "enum",
        "TriggerDelay": "float",
        "TriggerCacheEnable": "bool",
        "AcquisitionMode": "enum",
        "AcquisitionFrameRateEnable": "bool",
        "AcquisitionFrameRate": "float",
    },
}
KINDS = {k: v for group in GROUPS.values() for k, v in group.items()}
MAX_PIXELS = 33_554_432


@dataclass(frozen=True)
class Feature:
    """当前值、访问权限、动态范围、整数步进和枚举符号。"""

    value: object = None
    access: str = "rw"
    minimum: int | float | None = None
    maximum: int | float | None = None
    increment: int | None = None
    options: tuple[str, ...] = ()


class FeatureDevice(Protocol):
    """真实设备和测试设备的参数接口，name 只取 KINDS 的键。"""

    def read(self, name: str) -> Feature:
        """读取特性及当前能力。"""
        ...

    def write(self, name: str, value: object) -> None:
        """按特性类型写入值。"""
        ...


def equivalent(a: object, b: object) -> bool:
    """浮点回读允许单精度转换误差，其余类型精确比较。"""
    if isinstance(a, float) or isinstance(b, float):
        return isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
    return a == b


def source_bytes(width: int, height: int, pixel: str) -> int:
    """校验图像尺寸和格式，计算紧密排列时的有效字节数。"""
    pixel = PIXEL_ALIASES.get(pixel, pixel)
    if min(width, height) <= 0 or width * height > MAX_PIXELS or pixel not in PIXELS:
        raise DeviceInputError("MVS 图像尺寸或像素格式超出支持范围")
    if pixel.endswith("Packed"):
        return width * height * (4 if "A8" in pixel else 3)
    return width * height * (1 if pixel.endswith("8") else 2)


class Settings:
    """管理一个设备的参数回读、写入历史和恢复点。"""

    def __init__(
        self,
        device: FeatureDevice,
        reserve_output: Callable[[str], None],
        reserve_settings: Callable[[str], None] | None = None,
    ):
        """保存设备及首次配置输出前的保护回调，history 按真实写入顺序记录原值。"""
        self.device = device
        self.reserve_output = reserve_output
        self.reserve_settings = reserve_settings
        self.restore_failed = False
        self.history: list[tuple[str, object]] = []
        # 带选择器的特性须在原通道恢复，不能把失败的通道切换带到下一次写入。
        self.selectors: dict[int, tuple[str, object]] = {}
        self.trigger_profile: dict = {}
        self.output_line: str | None = None
        self.configured_groups: set[str] = set()

    def remember(self, name: str, value: object):
        """登记恢复点及当时的依赖选择器，自动控制也可能间接改变手动量。"""
        if self.reserve_settings is not None:
            self.reserve_settings(name)
        selector = None
        if name == "BalanceRatio":
            selector = "BalanceRatioSelector"
        elif name in GROUPS["io"] and name != "LineSelector":
            selector = "LineSelector"
        elif name in (
            "TriggerSource",
            "TriggerActivation",
            "TriggerDelay",
            "TriggerMode",
            "TriggerCacheEnable",
        ):
            selector = "TriggerSelector"
        if selector:
            self.selectors[len(self.history)] = (selector, self.require(selector).value)
        self.history.append((name, value))

    def query(self, parameters: dict, *, inspect: bool) -> dict:
        """按分组及字段筛选，inspect 决定是否同时返回范围和步进。"""
        fields = parameters.get("fields") or []
        if set(fields) - KINDS.keys():
            raise DeviceInputError("查询包含未开放的 MVS 字段")
        result = {}
        for group in parameters.get("groups") or GROUPS:
            for name, kind in GROUPS[group].items():
                if fields and name not in fields:
                    continue
                f = self.device.read(name)
                if inspect:
                    result[name] = {
                        "type": ("int" if f.increment is not None else "float")
                        if kind == "numeric"
                        else kind,
                        **asdict(f),
                        "options": list(f.options),
                    }
                else:
                    result[name] = (
                        f.value if f.access in ("ro", "rw") else {"access": f.access}
                    )
        return result

    def require(self, name: str) -> Feature:
        """拒绝不支持、不可读或不能恢复的字段。"""
        f = self.device.read(name)
        if f.access not in ("ro", "rw") or f.value is None:
            raise DeviceInputError(
                "MVS 特性当前不可读", details={"feature": name, "access": f.access}
            )
        return f

    def set(self, name: str, value: object, *, restoring: bool = False) -> None:
        """按当前范围写入 value 并核对回读。恢复时不再记录历史。"""
        f = self.require(name)
        if equivalent(f.value, value):
            return
        if (
            f.access != "rw"
            or (KINDS[name] == "enum" and value not in f.options)
            or (f.minimum is not None and value < f.minimum)
            or (f.maximum is not None and value > f.maximum)
            or (f.increment and (value - f.minimum) % f.increment)
        ):
            raise DeviceInputError(
                "MVS 参数不满足权限、范围、步进或枚举约束",
                details={"feature": name, "requested": value},
            )
        if not restoring:
            # 写入失败也可能已改变设备，先登记恢复动作。
            self.remember(name, f.value)
        self.device.write(name, value)
        actual = self.require(name).value
        if (
            name in ("ExposureAuto", "GainAuto", "BalanceWhiteAuto")
            and value == "Once"
            and actual == "Off"
        ):
            return
        if not equivalent(actual, value):
            raise DeviceFault(
                "MVS 参数回读不一致",
                details={"feature": name, "requested": value, "actual": actual},
            )

    def restore(self, checkpoint: int = 0) -> None:
        """逆序恢复到指定写入位置，一个字段失败仍尝试其余字段。"""
        failed = []
        while len(self.history) > checkpoint:
            name, old = self.history.pop()
            expected = self.selectors.pop(len(self.history), None)
            try:
                if expected and self.require(expected[0]).value != expected[1]:
                    failed.append(name)
                    continue
                self.set(name, old, restoring=True)
            except Exception:  # noqa: BLE001 - 单个原生调用失败不能跳过其余恢复动作
                failed.append(name)
        if failed:
            self.restore_failed = True
            raise DeviceFault(
                "MVS 参数恢复失败，需核对设备状态", details={"features": failed}
            )

    def exposure(self, p: dict) -> None:
        """处理手动曝光和增益，以及设备端自动控制。"""
        controls.exposure(self, p)

    def roi(self, p: dict) -> None:
        """先退回最小偏移，再改尺寸和偏移，每一步重新查询设备约束。"""
        mode = p.get("roi_mode", "keep")
        if mode != "rect" and any(k in p for k in ROI_KEYS):
            raise DeviceInputError("矩形参数要求 roi_mode=rect")
        if mode == "keep":
            return
        if mode == "rect" and not {"width", "height"} <= p.keys():
            raise DeviceInputError("拍摄 ROI 缺少宽度或高度")
        for name in ("OffsetX", "OffsetY"):
            self.set(name, self.require(name).minimum)
        for name in ("Width", "Height"):
            self.set(
                name, self.require(name).maximum if mode == "full" else p[name.lower()]
            )
        for name, key in (("OffsetX", "offset_x"), ("OffsetY", "offset_y")):
            if key in p:
                self.set(name, p[key])
        self.require("PayloadSize")

    def trigger(self, p: dict) -> None:
        """只允许已核对的单帧触发源，禁止混合源、缓存与多帧模式。"""
        hardware = p.get("trigger_source") == "hardware"
        desired = p["trigger_line"] if hardware else "Software"
        if hardware:
            controls.input_line(self, p)
        if self.require("AcquisitionMode").value not in ("SingleFrame", "Continuous"):
            raise DeviceInputError("不支持当前 AcquisitionMode")
        selector = self.require("TriggerSelector")
        if "FrameStart" not in selector.options:
            raise DeviceInputError("相机未提供 FrameStart")
        for option in selector.options:
            if option != "FrameStart":
                self.set("TriggerSelector", option)
                if self.require("TriggerMode").value != "Off":
                    raise DeviceInputError(
                        "其他触发选择器仍然启用", details={"selector": option}
                    )
        self.set("TriggerSelector", "FrameStart")
        # 部分机型只在触发开启时开放源选择，另一些机型要求关闭后才能写。
        # 在未启动取流时根据当前访问权限选择顺序，不盲目重发失败的写操作。
        source = self.device.read("TriggerSource")
        if source.value != desired and source.access != "rw":
            mode = self.require("TriggerMode").value
            self.set("TriggerMode", "On" if mode == "Off" else "Off")
        if source.value != desired:
            self.set("TriggerSource", desired)
        self.set("TriggerMode", "On")
        if hardware:
            self.set("TriggerActivation", p.get("trigger_activation", "RisingEdge"))
        if (
            "trigger_cache" in p
            or self.device.read("TriggerCacheEnable").access != "unsupported"
        ):
            self.set("TriggerCacheEnable", False)
        if "trigger_delay_us" in p:
            self.set("TriggerDelay", p["trigger_delay_us"])
        if "frame_rate_fps" in p and p.get("frame_rate_enabled") is False:
            raise DeviceInputError("设置帧率时不能禁用帧率限制")
        if "frame_rate_enabled" in p or "frame_rate_fps" in p:
            self.set("AcquisitionFrameRateEnable", p.get("frame_rate_enabled", True))
        if "frame_rate_fps" in p:
            self.set("AcquisitionFrameRate", p["frame_rate_fps"])
        for name, value in (
            ("TriggerSelector", "FrameStart"),
            ("TriggerMode", "On"),
            ("TriggerSource", desired),
        ):
            if self.require(name).value != value:
                raise DeviceFault("未能确认单帧触发配置", details={"feature": name})

    def configure(self, key: str, p: dict) -> dict:
        """按节点白名单执行改参，返回本组实际读值。"""
        extra = {}
        if key == "set-exposure-gain":
            self.exposure(p)
            group = "exposure"
        elif key == "set-roi":
            self.roi(p)
            group = "roi"
        elif key == "set-image-format":
            for param, name in (
                ("pixel_format", "PixelFormat"),
                ("reverse_x", "ReverseX"),
                ("reverse_y", "ReverseY"),
            ):
                if param in p:
                    self.set(name, p[param])
            group = "format"
        elif key == "set-trigger":
            self.trigger(p)
            group = "trigger"
            self.trigger_profile = dict(p)
            if p.get("trigger_line"):
                extra = self.query(
                    {
                        "groups": ["io"],
                        "fields": ["LineSelector", "LineDebouncerTime", "LineMode"],
                    },
                    inspect=False,
                )
        elif key == "set-strobe":
            controls.strobe(self, p, self.trigger_profile.get("trigger_line"))
            self.output_line = p["strobe_line"] if p["strobe_enabled"] else None
            group = "io"
        elif key == "set-white-balance":
            extra = controls.white_balance(self, p)
            group = "white_balance"
        elif key == "set-image-quality":
            controls.quality(self, p)
            group = "quality"
        else:
            raise DeviceInputError("未知配置节点")
        self.configured_groups.add(group)
        return {**self.query({"groups": [group]}, inspect=False), **extra}

    def prepare(self, p: dict, *, single=False) -> dict:
        """应用本拍设置，按实际回读校验取流前的载荷与触发参数。"""
        if "pixel_format" in p:
            self.set("PixelFormat", p["pixel_format"])
        self.roi(p)
        self.exposure(p)
        ratios = controls.white_balance(self, p)
        controls.quality(self, p)
        trigger = (
            self.trigger_profile
            if self.trigger_profile and p.get("trigger_source", "inherit") == "inherit"
            else p
        )
        if (
            self.trigger_profile.get("trigger_source") == "hardware"
            and trigger.get("trigger_source") != "hardware"
        ):
            raise DeviceInputError("会话已指定硬件触发，不能隐式改为软件触发")
        if trigger.get("trigger_source") == "hardware" and single:
            # 单拍优先使用设备的单帧模式。仅支持 Continuous 时仍依赖外部单脉冲门控。
            acquisition = self.require("AcquisitionMode")
            if acquisition.access == "rw" and "SingleFrame" in acquisition.options:
                self.set("AcquisitionMode", "SingleFrame")
        self.trigger(trigger)
        controls.strobe(self, p, trigger.get("trigger_line"))
        if self.output_line and "strobe_line" not in p:
            self.set("LineSelector", self.output_line)
            if self.require("StrobeEnable").value is not True or self.require(
                "LineSource"
            ).value not in ("ExposureStartActive", "ExposureActive"):
                raise DeviceFault("会话频闪输出不符合已确认配置")
        values = {
            k: self.require(k).value
            for k in (
                "Width",
                "Height",
                "PixelFormat",
                "PayloadSize",
                "TriggerSelector",
                "TriggerMode",
                "TriggerSource",
            )
        }
        for k in (
            "OffsetX",
            "OffsetY",
            "ReverseX",
            "ReverseY",
            "ExposureTime",
            "Gain",
            "TriggerDelay",
            "ExposureAuto",
            "GainAuto",
        ):
            f = self.device.read(k)
            if f.access in ("ro", "rw"):
                values[k] = f.value
        for param, name in (
            ("exposure_us", "ExposureTime"),
            ("pixel_format", "PixelFormat"),
            ("gain_db", "Gain"),
            ("width", "Width"),
            ("height", "Height"),
            ("offset_x", "OffsetX"),
            ("offset_y", "OffsetY"),
        ):
            if param in p and (
                name not in values or not equivalent(values[name], p[param])
            ):
                raise DeviceFault("MVS 布防后配置发生变化", details={"feature": name})
        if (
            source_bytes(values["Width"], values["Height"], values["PixelFormat"])
            != values["PayloadSize"]
        ):
            raise DeviceInputError("仅支持紧密排列且不带附加数据的图像")
        values.update(ratios)
        # 普通软件触发不逐拍遍历未使用的可选算法，避免 GigE 往返开销。
        groups = set(self.configured_groups)
        if any(key.startswith("auto_") for key in p):
            groups.add("exposure")
        if p.keys() & controls.WHITE.keys():
            groups.add("white_balance")
        if p.keys() & {
            "gamma",
            "gamma_selector",
            "gamma_enabled",
            "black_level",
            "black_level_enabled",
        }:
            groups.add("quality")
        if "strobe_line" in p or self.output_line or trigger.get("trigger_line"):
            groups.add("io")
        for name in ("TriggerActivation", "AcquisitionMode", "TriggerCacheEnable"):
            f = self.device.read(name)
            if f.access in ("ro", "rw"):
                values[name] = f.value
        for group in ("exposure", "quality", "white_balance", "io", "trigger"):
            if group not in groups:
                continue
            # 选择器字段仅表示当前选中的通道。
            for name in GROUPS[group]:
                if name not in values:
                    f = self.device.read(name)
                    if f.access in ("ro", "rw"):
                        values[name] = f.value
        for mode, name in (
            ("exposure_mode", "ExposureAuto"),
            ("gain_mode", "GainAuto"),
            ("white_balance_mode", "BalanceWhiteAuto"),
        ):
            if p.get(mode) == "continuous" and values.get(name) != "Continuous":
                raise DeviceFault("布防后自动控制状态变化", details={"feature": name})
        if trigger.get("trigger_source") == "hardware" and values.get(
            "TriggerActivation"
        ) != trigger.get("trigger_activation", "RisingEdge"):
            raise DeviceFault("触发边沿回读异常")
        if (
            values["TriggerSource"] != trigger.get("trigger_line", "Software")
            or values.get("TriggerCacheEnable") is True
        ):
            raise DeviceFault("触发源或触发缓存校验失败")
        return values
