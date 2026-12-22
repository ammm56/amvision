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


@pytest.mark.parametrize("mode", ["linked", "fallback", "separate"])
def test_guard_sync_before_trigger(rig, worker, tmp_path, monkeypatch, mode):
    """独立保护须在启流前刷盘两次，仍保留硬链接和不支持卷路径。"""
    from custom_nodes.hikrobot_mvs_nodes.backend import sessions

    monkeypatch.setattr(sessions, "SEPARATE_GUARDS", mode == "separate")
    shot(rig, worker)
    marker = next(tmp_path.glob("*.lock")).with_suffix(".pending")
    settings = marker.with_suffix(".settings")
    sync = os.fsync
    event = rig.fake.event
    calls = []
    guards = []

    def unsupported(*args):
        """模拟不支持硬链接的卷。"""
        assert mode == "fallback"
        raise OSError(errno.ENOSYS, "unsupported")

    def trace(fd):
        """只记录完成刷盘后的文件状态。"""
        sync(fd)
        calls.append((settings.exists(), marker.exists()))

    def inspect(stage):
        """进入 SDK 软件触发时两种保护都已就绪。"""
        if stage == "start" and mode == "separate":
            assert calls == [(True, False), (True, True)]
            assert settings.read_bytes() == marker.read_bytes()
        if stage == "trigger":
            expected = [(True, True)] if mode == "linked" else [(True, False), (True, True)]
            assert calls == expected
            assert marker.samefile(settings) == (mode == "linked")
            guards.append(json.loads(marker.read_text(encoding="utf-8")))
        return event(stage)

    if mode != "linked":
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


@pytest.mark.parametrize("failure", ["occupied", "io", "sync", "collision", "second_sync"])
def test_failed_guard_does_not_arm(rig, worker, tmp_path, monkeypatch, failure):
    """占用、硬链接写错和刷盘失败都不得降级或清理残片。"""
    from custom_nodes.hikrobot_mvs_nodes.backend import sessions

    monkeypatch.setattr(sessions, "SEPARATE_GUARDS", failure in ("collision", "second_sync"))
    opened = rig.run("open-device", params=RUNTIME, runtime_context=worker)
    marker = next(tmp_path.glob("*.lock")).with_suffix(".pending")
    settings = marker.with_suffix(".settings")

    def fail(*args):
        """模拟存储错误。"""
        raise OSError(errno.EIO, "disk")

    sync = os.fsync

    def fail_second(fd):
        """独立拍摄文件刷盘失败。"""
        if marker.exists():
            fail()
        sync(fd)

    if failure in ("occupied", "collision"):
        marker.write_bytes(b"other")
    elif failure == "second_sync":
        monkeypatch.setattr(os, "fsync", fail_second)
    else:
        monkeypatch.setattr(os, "link" if failure == "io" else "fsync", fail)
    with pytest.raises(ServiceConfigurationError, match="未决记录"):
        rig.run("capture-frame", opened["session"], SESSION)
    assert settings.exists() and "start" not in rig.fake.events
    assert not rig.fake.shots
    if failure in ("occupied", "collision"):
        assert marker.read_bytes() == b"other"
    elif failure == "second_sync":
        assert marker.read_bytes() == settings.read_bytes()
    elif failure == "sync":
        assert settings.samefile(marker)
    else:
        assert not marker.exists()


@pytest.mark.parametrize("suffix", [".settings", ".pending"])
@pytest.mark.parametrize("change", ["replace", "capture_id"])
def test_separate_guards_reject_changes(rig, worker, tmp_path, monkeypatch, suffix, change):
    """同内容换文件或原文件改拍摄编号都必须保留现场并拒绝发令。"""
    from custom_nodes.hikrobot_mvs_nodes.backend import sessions

    monkeypatch.setattr(sessions, "SEPARATE_GUARDS", True)
    opened = rig.run("open-device", params=RUNTIME, runtime_context=worker)
    path = next(tmp_path.glob("*.lock")).with_suffix(suffix)
    event = rig.fake.event

    def tamper(stage):
        """在启流时改动已刷盘记录。"""
        if stage == "start":
            if change == "replace":
                other = tmp_path / "other"
                other.write_bytes(path.read_bytes())
                other.replace(path)
            else:
                payload = json.loads(path.read_bytes())
                payload["capture_id"] = "other"
                path.write_text(json.dumps(payload), encoding="utf-8")
        return event(stage)

    rig.fake.event = tamper
    with pytest.raises(ServiceConfigurationError, match="保护记录"):
        rig.run("capture-frame", opened["session"], SESSION)
    assert "trigger" not in rig.fake.events
    assert path.with_suffix(".pending").exists() and path.with_suffix(".settings").exists()


def test_external_keeps_separate_guards(industrial, worker, monkeypatch):
    """硬件触发仍在启流前单独登记。"""

    def unexpected(*args):
        """外部触发不应尝试合并保护。"""
        raise AssertionError("external link")

    monkeypatch.setattr(os, "link", unexpected)
    assert shot(industrial, worker, **INPUT)["shot_index"] == 1


def test_second_in_session_uses_own_evidence(rig, worker, tmp_path, monkeypatch):
    """同一会话第二拍使用新编号，发令后发生替换时保留未决证据，禁止补拍。"""
    from custom_nodes.hikrobot_mvs_nodes.backend import sessions

    monkeypatch.setattr(sessions, "SEPARATE_GUARDS", True)
    opened = rig.run("open-device", params=RUNTIME, runtime_context=worker)
    first = rig.run("capture-frame", opened["session"], SESSION)
    marker = next(tmp_path.glob("*.lock")).with_suffix(".pending")
    event = rig.fake.event
    seen = []

    def replace_at_trigger(stage):
        """第二拍发令时用相同内容替换文件，模拟其他进程干预。"""
        if stage == "trigger":
            seen.append(json.loads(marker.read_bytes())["capture_id"])
            copy = tmp_path / "copy"
            copy.write_bytes(marker.read_bytes())
            copy.replace(marker)
        return event(stage)

    rig.fake.event = replace_at_trigger
    with pytest.raises(ServiceConfigurationError, match="保护记录"):
        rig.run("capture-frame", first["session"], SESSION)
    assert len(seen) == 1 and seen[0] != first["summary"]["value"]["capture_id"]
    assert marker.exists() and rig.fake.events.count("trigger") == 2
