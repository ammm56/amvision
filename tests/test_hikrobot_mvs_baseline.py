"""以模拟 MVS 绑定核对重连基线，测试全程禁止向相机写参数或发令。"""

import json

import pytest

from amvar_node_sdk.devices import DeviceFault
from tests.hikrobot_mvs_package import (
    BaselineError,
    MvsDevice,
    read_baseline,
    verify_baseline,
)
from tests.test_hikrobot_mvs_controls import industrial as industrial  # noqa: PLC0414 - 复用数字 IO 夹具
from tests.test_hikrobot_mvs_nodes import FakeCamera
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 提供上游夹具


@pytest.fixture
def camera():
    """相机使用最小模拟绑定，任意写入和取流都会记录在 events。"""
    fake = FakeCamera()
    yield fake
    assert not fake.events and not fake.shots


def test_baseline_is_read_only_and_json_stable(industrial):
    """增加可选控制项后仍可跨进程序列化，读回当前选择器且不切换线路或颜色。"""
    fake = industrial.fake
    baseline = read_baseline(MvsDevice(fake.binding, fake))
    assert set(fake.values) <= baseline.keys()
    assert baseline["LineSelector"]["value"] == "Line0"
    assert baseline["BalanceRatioSelector"]["value"] == "Green"
    persisted = json.loads(json.dumps(baseline, allow_nan=False))
    verify_baseline(MvsDevice(fake.binding, fake), persisted)
    assert not fake.events and not fake.shots


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("Width", 10),
        ("PixelFormat", "BayerRG8"),
        ("ReverseX", True),
        ("ExposureAuto", "Continuous"),
        ("ExposureTime", 900),
        ("Gain", 3),
        ("AutoGainUpperLimit", 12),
        ("BalanceRatio", 1060),
        ("BalanceRatioSelector", "Red"),
        ("Gamma", 0.8),
        ("BlackLevel", 6),
        ("TriggerSource", "Software"),
        ("TriggerCacheEnable", False),
        ("LineSelector", "Line1"),
        ("StrobeEnable", True),
        ("StrobeLineDuration", 120),
    ],
)
def test_drift_blocks_reconnection(industrial, monkeypatch, name, value):
    """模拟断电恢复出厂值或其他客户端改参，只报出变化，不能尝试自动写回。"""
    fake = industrial.fake
    device = MvsDevice(fake.binding, fake)
    baseline = read_baseline(device)
    with monkeypatch.context() as patch:
        patch.setitem(fake.values, name, value)
        with pytest.raises(BaselineError) as error:
            verify_baseline(device, baseline)
        assert error.value.details["feature"] == name
        assert fake.values[name] == value
    assert not fake.events


@pytest.mark.parametrize("mode", ["Continuous", "Once"])
def test_auto_values_are_not_a_recovery_recipe(industrial, monkeypatch, mode):
    """自动量允许变化，自动范围和控制模式仍须一致。"""
    fake = industrial.fake
    device = MvsDevice(fake.binding, fake)
    with monkeypatch.context() as patch:
        for name in ("ExposureAuto", "GainAuto", "BalanceWhiteAuto"):
            patch.setitem(fake.values, name, mode)
        baseline = read_baseline(device)
        for name in ("ExposureTime", "Gain", "BalanceRatio"):
            assert name not in baseline
            patch.setitem(fake.values, name, fake.values[name] + 1)
        verify_baseline(device, baseline)
        patch.setitem(fake.values, "AutoExposureTimeLowerLimit", 30)
        with pytest.raises(BaselineError, match="AutoExposureTimeLowerLimit"):
            verify_baseline(device, baseline)
    assert not fake.events


def test_hidden_trigger_source_is_only_allowed_when_disabled(camera):
    """未开启触发时允许隐藏源，已有触发模式时必须确认来源。"""
    device = MvsDevice(camera.binding, camera)
    camera.fault = "source_hidden"
    baseline = read_baseline(device)
    assert "TriggerSource" not in baseline
    verify_baseline(device, baseline)
    camera.values["TriggerMode"] = "On"
    camera.unsupported.add("TriggerSource")
    with pytest.raises(BaselineError, match="TriggerSource"):
        read_baseline(device)


def test_missing_optional_feature_and_changed_access(camera):
    """机型可不支持可选项，但重连前后已知可读字段及权限不得改变。"""
    device = MvsDevice(camera.binding, camera)
    baseline = read_baseline(device)
    assert "Gamma" not in baseline
    camera.unsupported.add("OffsetX")
    with pytest.raises(BaselineError, match="OffsetX"):
        verify_baseline(device, baseline)
    camera.unsupported.clear()
    camera.readonly.add("OffsetX")
    with pytest.raises(BaselineError, match="OffsetX"):
        verify_baseline(device, baseline)


def test_missing_required_feature_invalid_data_and_sdk_error(camera):
    """缺少关键参数和非法读值要求核验，SDK 断线错误仍保留原操作及错误码。"""
    device = MvsDevice(camera.binding, camera)
    baseline = read_baseline(device)
    camera.unsupported.add("TriggerMode")
    with pytest.raises(BaselineError, match="TriggerMode"):
        read_baseline(device)
    camera.unsupported.clear()
    camera.values["PayloadSize"] = 16
    with pytest.raises(BaselineError, match="PayloadSize"):
        read_baseline(device)
    camera.values.pop("PayloadSize")
    camera.values["TriggerDelay"] = float("nan")
    with pytest.raises(BaselineError, match="TriggerDelay"):
        read_baseline(device)
    camera.MV_XML_GetNodeAccessMode = lambda *_: 0x80000211
    with pytest.raises(DeviceFault) as error:
        verify_baseline(device, baseline)
    assert not isinstance(error.value, BaselineError)
    assert error.value.details["sdk_code"] == "0x80000211"


def test_corrupted_baseline_never_arms(camera):
    """落盘记录缺项、损坏、额外字段和布尔冒充整数均不得默认为一致。"""
    device = MvsDevice(camera.binding, camera)
    baseline = read_baseline(device)
    for bad in (
        {},
        {**baseline, "unknown": {}},
        {**baseline, "ReverseX": {"access": "rw", "value": 0}},
        {**baseline, "TriggerDelay": {"access": "rw", "value": float("inf")}},
        {**baseline, "Width": None},
        {**baseline, "Width": {**baseline["Width"], "extra": 1}},
    ):
        with pytest.raises(BaselineError):
            verify_baseline(device, bad)
