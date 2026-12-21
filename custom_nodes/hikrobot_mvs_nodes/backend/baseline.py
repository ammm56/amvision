"""只在停流建连时读取相机基线，不切换选择器，也不把历史值写回设备。"""

from math import isfinite

from amvar_node_sdk.devices import (
    DeviceFault,
    DeviceInputError,
)

from ..spec import PIXEL_ALIASES, PIXELS
from .features import KINDS, FeatureDevice, equivalent, source_bytes

# TriggerMode 关闭时部分型号会隐藏触发源，实际布防前仍需按本拍配置核验。
_REQUIRED = (
    "Width",
    "Height",
    "PixelFormat",
    "PayloadSize",
    "AcquisitionMode",
    "TriggerSelector",
    "TriggerMode",
)
# 自动算法可随每帧改变这些量。只核对模式、选择器和自动调节上下限。
_AUTO_TARGETS = {
    "ExposureTime": "ExposureAuto",
    "Gain": "GainAuto",
    "BalanceRatio": "BalanceWhiteAuto",
}


class BaselineError(DeviceFault):
    """设备基线不可信，禁止把错误按瞬时通信故障重试。"""

    def __init__(self, feature: str, reason: str):
        """feature 为包内特性名，reason 说明需要现场确认的原因。"""
        super().__init__(
            f"相机基线异常，{feature} {reason}，需现场核对",
            details={"feature": feature},
        )


def _normalize(name: str, value: object) -> str | bool | int | float:
    """按 XML 特性类型检查回读值，保留整数精度并排除非法 JSON 数值。"""
    kind = KINDS[name]
    if kind == "enum" and isinstance(value, str) and value.strip():
        return value
    if kind == "bool" and type(value) is bool:
        return value
    if kind in ("int", "numeric") and type(value) is int:
        return value
    if kind in ("numeric", "float") and type(value) in (int, float) and isfinite(value):
        return float(value)
    raise BaselineError(name, "回读值无效")


def read_baseline(device: FeatureDevice) -> dict:
    """采集当前句柄可读配置。保留 SDK 错误码，由连接管理器决定是否退避。"""
    snapshot = {}
    # 优先读取控制模式，再判断是否跳过动态量，不依赖特性目录的排列顺序。
    for name in dict.fromkeys((*_AUTO_TARGETS.values(), *KINDS)):
        auto = _AUTO_TARGETS.get(name)
        if auto and snapshot.get(auto, {}).get("value") in ("Continuous", "Once"):
            continue
        try:
            feature = device.read(name)
        except DeviceInputError as exc:
            raise BaselineError(name, "特性类型不匹配") from exc
        if feature.access in ("rw", "ro"):
            snapshot[name] = {
                "access": feature.access,
                "value": _normalize(name, feature.value),
            }
        elif name in _REQUIRED:
            raise BaselineError(name, "缺少可读值")

    if snapshot["TriggerMode"]["value"] == "On" and "TriggerSource" not in snapshot:
        raise BaselineError("TriggerSource", "触发已开启但无法确认触发源")
    for name in ("Width", "Height", "PayloadSize"):
        if snapshot[name]["value"] <= 0:
            raise BaselineError(name, "必须大于零")

    # 首次连接后仍可由节点切换格式或裁切 ROI。这里只拒绝已知布局下的截短载荷，
    # 在实际布防前由 Settings.prepare 按该拍格式严格检查像素上限及紧密排列。
    pixel = snapshot["PixelFormat"]["value"]
    if PIXEL_ALIASES.get(pixel, pixel) in PIXELS:
        pixels = snapshot["Width"]["value"] * snapshot["Height"]["value"]
        if snapshot["PayloadSize"]["value"] < pixels * source_bytes(1, 1, pixel):
            raise BaselineError("PayloadSize", "不足以容纳当前图像")
    return snapshot


def verify_baseline(device: FeatureDevice, baseline: dict) -> None:
    """用新句柄独立回读，对照本机基线核验字段集合、访问权限及静态值。"""
    if not isinstance(baseline, dict) or not baseline.keys() <= KINDS.keys():
        raise BaselineError("baseline", "记录格式不正确")
    for name in _REQUIRED:
        if name not in baseline:
            raise BaselineError(name, "记录缺失")

    actual = read_baseline(device)
    for name in KINDS:
        if (name in baseline) != (name in actual):
            raise BaselineError(name, "可读特性与原连接不一致")
        if name not in actual:
            continue
        expected = baseline[name]
        current = actual[name]
        if not isinstance(expected, dict) or expected.keys() != current.keys():
            raise BaselineError(name, "记录格式不正确")
        if expected["access"] != current["access"]:
            raise BaselineError(name, "访问权限发生变化")
        previous, value = expected["value"], current["value"]
        if type(previous) is not type(value) or not equivalent(previous, value):
            raise BaselineError(name, "与原连接的参数不一致")
