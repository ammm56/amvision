"""核对海康正式单拍的刷盘次数、保护范围和失败后的准入。"""

import errno
import json
import os

import pytest

from tests.test_hikrobot_mvs_controls import INPUT
from tests.test_hikrobot_mvs_controls import industrial as industrial  # noqa: PLC0414 - 数字 IO 夹具
from tests.test_hikrobot_mvs_nodes import SESSION, ServiceConfigurationError
from tests.test_hikrobot_mvs_nodes import rig as rig  # noqa: PLC0414 - 模拟 SDK
from tests.test_hikrobot_mvs_runtime import RUNTIME, shot
from tests.test_hikrobot_mvs_runtime import worker as worker  # noqa: PLC0414 - 正式身份


@pytest.mark.parametrize("fallback", [False, True])
def test_guard_sync_before_trigger(rig, worker, tmp_path, monkeypatch, fallback):
    """文件系统支持时合并一次刷盘，不支持时仍须独立刷盘两次。"""
    shot(rig, worker)
    marker = next(tmp_path.glob("*.lock")).with_suffix(".pending")
    settings = marker.with_suffix(".settings")
    sync = os.fsync
    event = rig.fake.event
    calls = []
    guards = []

    def unsupported(*args):
        """模拟不支持硬链接的卷。"""
        raise OSError(errno.ENOSYS, "unsupported")

    def trace(fd):
        """只记录完成刷盘后的文件状态。"""
        sync(fd)
        calls.append((settings.exists(), marker.exists()))

    def inspect(stage):
        """进入 SDK 软件触发时两种保护都已就绪。"""
        if stage == "trigger":
            expected = [(True, False), (True, True)] if fallback else [(True, True)]
            assert calls == expected
            assert marker.samefile(settings) is not fallback
            guards.append(json.loads(marker.read_text(encoding="utf-8")))
        return event(stage)

    if fallback:
        monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(os, "fsync", trace)
    rig.fake.event = inspect
    for _ in range(2):
        calls.clear()
        result = shot(rig, worker)
        assert guards[-1]["capture_id"] == result["capture_id"]
        assert guards[-1]["generation"] == result["generation"]
        assert not marker.exists() and not settings.exists()
    assert guards[0]["capture_id"] != guards[1]["capture_id"]


@pytest.mark.parametrize("failure", ["occupied", "io", "sync"])
def test_failed_guard_does_not_arm(rig, worker, tmp_path, monkeypatch, failure):
    """占用、硬链接写错和刷盘失败都不得降级或清理残片。"""
    opened = rig.run("open-device", params=RUNTIME, runtime_context=worker)
    marker = next(tmp_path.glob("*.lock")).with_suffix(".pending")
    settings = marker.with_suffix(".settings")

    def fail(*args):
        """模拟存储错误。"""
        raise OSError(errno.EIO, "disk")

    if failure == "occupied":
        marker.write_bytes(b"other")
    else:
        monkeypatch.setattr(os, "link" if failure == "io" else "fsync", fail)
    with pytest.raises(ServiceConfigurationError, match="未决记录"):
        rig.run("capture-frame", opened["session"], SESSION)
    assert settings.exists() and "start" not in rig.fake.events
    assert not rig.fake.shots
    if failure == "occupied":
        assert marker.read_bytes() == b"other"
    elif failure == "sync":
        assert settings.samefile(marker)
    else:
        assert not marker.exists()


def test_external_keeps_separate_guards(industrial, worker, monkeypatch):
    """硬件触发仍在启流前单独登记。"""

    def unexpected(*args):
        """外部触发不应尝试合并保护。"""
        raise AssertionError("external link")

    monkeypatch.setattr(os, "link", unexpected)
    assert shot(industrial, worker, **INPUT)["shot_index"] == 1
