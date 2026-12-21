"""宿主设备授权只接受已核验的厂商模块组，无需工位驱动或真实设备。"""

import sys
from hashlib import sha256

import pytest

from backend.nodes import trusted_bindings

PACK = "hikrobot.mvs.nodes"


def test_driver_authorization_is_host_controlled(tmp_path, monkeypatch):
    """伪造包名得不到驱动入口，目录中同名替代文件不会执行。"""
    assert trusted_bindings.binding_loader(PACK + ".other") is None
    folder = tmp_path / "Samples/Python/MvImport"
    folder.mkdir(parents=True)
    monkeypatch.setenv("MVCAM_COMMON_RUNENV", str(tmp_path))
    monkeypatch.setattr(trusted_bindings, "_LOADED", {})
    (folder / "PixelType_header.py").write_text(
        'raise AssertionError("未批准的绑定不得执行")', encoding="utf8"
    )
    with pytest.raises(ValueError, match="摘要不符"):
        trusted_bindings.binding_loader(PACK)()


def test_approved_binding_group_rechecks_identity_without_module_leaks(
    tmp_path, monkeypatch
):
    """受信组内引用保持隔离，复用前仍校验目录、文件内容和宿主导入冲突。"""
    files = {
        "approved_part": b"version = 4",
        "approved_main": b"from approved_part import version",
    }
    directory = tmp_path / "driver"
    directory.mkdir()
    for name, source in files.items():
        (directory / (name + ".py")).write_bytes(source)
    approved = tuple(
        (name, sha256(source).hexdigest()) for name, source in files.items()
    )
    monkeypatch.setenv("TEST_DRIVER_ROOT", str(tmp_path))
    monkeypatch.setattr(trusted_bindings, "_LOADED", {})
    monkeypatch.setitem(
        trusted_bindings._TRUSTED, PACK, ("TEST_DRIVER_ROOT", "driver", approved)
    )
    load = trusted_bindings.binding_loader(PACK)
    paths = sys.path.copy()
    result = load()
    assert result.version == 4 and load() is result
    assert sys.path == paths and not files.keys() & sys.modules.keys()
    with monkeypatch.context() as local:
        local.setitem(sys.modules, "approved_part", result)
        with pytest.raises(ValueError, match="冲突"):
            load()
    (directory / "approved_main.py").write_bytes(b"version = 99")
    with pytest.raises(ValueError, match="摘要不符"):
        load()
