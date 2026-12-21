"""海康面阵相机的自动控制、色彩和数字 IO，所有操作经 Settings 校验、回读并记录逆操作。"""

from amvar_node_sdk.devices import (
    DeviceFault,
    DeviceInputError,
)

from ..spec import STROBE, WHITE

MODES = {"once": "Once", "continuous": "Continuous"}
CHANNELS = {"balance_red": "Red", "balance_green": "Green", "balance_blue": "Blue"}
AUTO = (
    (
        "exposure",
        "exposure_us",
        "ExposureAuto",
        "ExposureTime",
        "AutoExposureTime",
        "us",
    ),
    ("gain", "gain_db", "GainAuto", "Gain", "AutoGain", "db"),
)
TIMINGS = {
    "strobe_duration_us": "StrobeLineDuration",
    "strobe_delay_us": "StrobeLineDelay",
    "strobe_pre_delay_us": "StrobeLinePreDelay",
    "strobe_invert": "LineInverter",
}


def validate_controls(p: dict) -> None:
    """同时约束节点静态配置、动态输入及在线快照，禁止隐式发令或改变接线。"""
    hardware = p.get("trigger_source") == "hardware"
    if hardware and not p.get("trigger_line"):
        raise DeviceInputError("硬件触发必须指定输入线")
    if not hardware and p.keys() & {
        "trigger_line",
        "trigger_activation",
        "line_debouncer_us",
    }:
        raise DeviceInputError("输入线、边沿与去抖仅适用于硬件触发")
    if p.keys() & STROBE.keys():
        if not {"strobe_enabled", "strobe_line"} <= p.keys():
            raise DeviceInputError("频闪必须明确指定输出线及开关")
        if p.get("trigger_line") == p["strobe_line"]:
            raise DeviceInputError("触发输入与频闪输出不能共用一条线")
        if not p["strobe_enabled"] and p.keys() & TIMINGS.keys():
            raise DeviceInputError("关闭频闪时不能指定输出时序或极性")
        if p.get("strobe_delay_us") and p.get("strobe_pre_delay_us"):
            raise DeviceInputError("频闪延迟与预延迟不能同时非零")
    for key, field, _, _, _, unit in AUTO:
        mode = p.get(key + "_mode")
        low, high = (p.get(f"auto_{key}_{side}_{unit}") for side in ("min", "max"))
        if mode in MODES and field in p:
            raise DeviceInputError(f"自动控制不能与手动 {field} 或动态输入并用")
        if mode == "manual" and field not in p:
            raise DeviceInputError(f"手动控制缺少 {field}")
        if mode not in MODES and (low is not None or high is not None):
            raise DeviceInputError("自动范围必须与自动模式一同设置")
        if low is not None and high is not None and low > high:
            raise DeviceInputError("自动下限不能大于上限")
    ratios = p.keys() & CHANNELS.keys()
    if p.get("white_balance_mode") in MODES and ratios:
        raise DeviceInputError("自动白平衡不能指定通道比值")
    if p.get("white_balance_mode") == "manual" and not ratios:
        raise DeviceInputError("手动白平衡至少需要一个通道比值")
    if p.get("gamma_enabled") is False and p.keys() & {"gamma", "gamma_selector"}:
        raise DeviceInputError("关闭 Gamma 时不能设置曲线或数值")
    if "gamma" in p and p.get("gamma_selector") == "sRGB":
        raise DeviceInputError("sRGB 曲线不能指定 Gamma 值")
    if p.get("black_level_enabled") is False and "black_level" in p:
        raise DeviceInputError("关闭黑电平时不能指定黑电平值")


def exposure(settings, p: dict) -> None:
    """先保存自动调节可能改变的手动值。跨越旧范围时先扩大区间再缩小。"""
    for key, field, auto, target, prefix, unit in AUTO:
        mode = p.get(key + "_mode")
        if mode not in MODES:
            if field in p:
                if settings.device.read(auto).access != "unsupported":
                    settings.set(auto, "Off")
                settings.set(target, p[field])
            continue
        low, high = (p.get(f"auto_{key}_{side}_{unit}") for side in ("min", "max"))
        if (
            settings.require(auto).value == "Continuous"
            and mode == "continuous"
            and low is None
            and high is None
        ):
            continue
        settings.set(auto, "Off")
        settings.remember(target, settings.require(target).value)
        if low is not None or high is not None:
            lower, upper = prefix + "LowerLimit", prefix + "UpperLimit"
            # 部分固件在 Off 状态锁定上下限。停流时按权限先解锁，恢复时逆序写回。
            limits = (settings.device.read(lower), settings.device.read(upper))
            if (
                any(item.access in ("ro", "unavailable") for item in limits)
                and "Continuous" in settings.require(auto).options
            ):
                settings.set(auto, "Continuous")
            old_low, old_high = (
                settings.require(lower).value,
                settings.require(upper).value,
            )
            a, b = old_low if low is None else low, old_high if high is None else high
            if a > b:
                raise DeviceInputError("自动范围与设备当前另一侧限值冲突")
            ordered = [(lower, a), (upper, b)]
            for name, value in reversed(ordered) if a > old_high else ordered:
                settings.set(name, value)
        settings.set(auto, MODES[mode])


def white_balance(settings, p: dict) -> dict:
    """按颜色选择器分通道写入，自动模式前保存原比值，最后恢复原选择器。"""
    if not p.keys() & WHITE.keys() or (
        not p.keys() & CHANNELS.keys() and p.get("white_balance_mode") not in MODES
    ):
        return {}
    mode = p.get("white_balance_mode")
    auto = "BalanceWhiteAuto"
    if mode == "continuous" and settings.require(auto).value == "Continuous":
        return {}
    if mode in MODES or settings.device.read(auto).access != "unsupported":
        settings.set(auto, "Off")
    selector = settings.require("BalanceRatioSelector")
    values = {}
    for field, color in CHANNELS.items():
        if field not in p and (mode not in MODES or color not in selector.options):
            continue
        settings.set("BalanceRatioSelector", color)
        if mode in MODES:
            settings.remember("BalanceRatio", settings.require("BalanceRatio").value)
        else:
            settings.set("BalanceRatio", p[field])
            values["BalanceRatio" + color] = settings.require("BalanceRatio").value
    settings.set("BalanceRatioSelector", selector.value)
    if mode in MODES:
        settings.set(auto, MODES[mode])
    return values


def quality(settings, p: dict) -> None:
    """数值配置按需开启对应功能，未提供开关的机型允许直接设置数值。"""
    for key, feature in (("gamma", "Gamma"), ("black_level", "BlackLevel")):
        enable = feature + "Enable"
        if key + "_enabled" in p:
            settings.set(enable, p[key + "_enabled"])
        elif (
            key in p or key == "gamma" and "gamma_selector" in p
        ) and settings.device.read(enable).access != "unsupported":
            settings.set(enable, True)
        if key == "gamma":
            if "gamma_selector" in p:
                settings.set("GammaSelector", p["gamma_selector"])
            elif (
                key in p
                and settings.device.read("GammaSelector").access != "unsupported"
            ):
                settings.set("GammaSelector", "User")
        if key in p:
            settings.set(feature, p[key])


def input_line(settings, p: dict) -> None:
    """只接收指定物理线的边沿，禁止把正在输出的引脚改为输入。"""
    line = p["trigger_line"]
    if line == settings.output_line:
        raise DeviceInputError("输入线与会话频闪输出冲突")
    settings.set("LineSelector", line)
    mode = settings.device.read("LineMode")
    if mode.access != "unsupported" and mode.value != "Input":
        raise DeviceInputError("触发线未配置为输入，请先核对现场接线与 LineMode")
    if "line_debouncer_us" in p:
        settings.set("LineDebouncerTime", p["line_debouncer_us"])


def strobe(settings, p: dict, trigger_line=None) -> None:
    """停流配置曝光同步输出，不调用 LineTriggerSoftware，不自动切换其他输出线。"""
    if "strobe_line" not in p:
        return
    line = p["strobe_line"]
    if line == trigger_line or settings.output_line not in (None, line):
        raise DeviceInputError("频闪线与触发输入或已启用的频闪线冲突")
    settings.reserve_output(line)
    settings.set("LineSelector", line)
    mode = settings.device.read("LineMode")
    if mode.access != "unsupported" and mode.value not in ("Strobe", "Output"):
        if not p["strobe_enabled"] or "Strobe" not in mode.options:
            raise DeviceInputError("该线路未提供频闪输出模式")
        settings.set("LineMode", "Strobe")
    settings.set("StrobeEnable", False)
    if not p["strobe_enabled"]:
        return
    source = settings.require("LineSource")
    symbol = next(
        (v for v in ("ExposureStartActive", "ExposureActive") if v in source.options),
        None,
    )
    if not symbol:
        raise DeviceInputError("当前输出线不支持曝光同步频闪")
    settings.set("LineSource", symbol)
    # 调整极性时保持频闪关闭。对侧延迟已经生效时先归零，禁止叠加歧义。
    if "strobe_invert" in p:
        settings.set("LineInverter", p["strobe_invert"])
    # 部分固件只能在开启频闪后设置时序。此时尚未启动采集。
    settings.set("StrobeEnable", True)
    for key, other in (
        ("strobe_delay_us", "StrobeLinePreDelay"),
        ("strobe_pre_delay_us", "StrobeLineDelay"),
    ):
        if p.get(key) and settings.device.read(other).access != "unsupported":
            settings.set(other, 0)
    for field, name in TIMINGS.items():
        if field in p and field != "strobe_invert":
            settings.set(name, p[field])
    if (
        settings.require("LineSource").value != symbol
        or settings.require("StrobeEnable").value is not True
    ):
        raise DeviceFault("频闪输出回读异常")
