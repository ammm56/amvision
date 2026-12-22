"""发行环境依赖索引和源码检查的回归测试。"""

from types import SimpleNamespace

import pytest

from backend import host_architecture
from backend.nodes import node_sdk_validation as validation


def test_windows_wmi_unavailable_keeps_execution_identity(monkeypatch):
    """WMI 暂时不可用时仍要生成同样的发布身份，未知架构不能写入发布。"""
    manifest = SimpleNamespace(
        compatibility=SimpleNamespace(
            current_incompatibilities=list,
            distributions_for=lambda system: [],
            platform_python_distributions={},
        ),
        sdk=None,
        imports={},
    )
    monkeypatch.setattr(host_architecture.platform, "system", lambda: "Windows")
    monkeypatch.setattr(host_architecture.platform, "machine", lambda: "AMD64")
    expected = validation.dependency_identity(manifest)
    monkeypatch.setattr(host_architecture.platform, "machine", lambda: "")
    monkeypatch.setattr(
        host_architecture.sysconfig, "get_platform", lambda: "win-amd64"
    )
    assert validation.dependency_identity(manifest) == expected
    monkeypatch.setattr(
        host_architecture.sysconfig, "get_platform", lambda: "win-arm64"
    )
    assert validation.dependency_identity(manifest)["machine"] == "arm64"
    monkeypatch.setattr(host_architecture.sysconfig, "get_platform", lambda: "unknown")
    with pytest.raises(ValueError, match="架构"):
        validation.dependency_identity(manifest)


def test_wheel_owners_check_one_existing_file_per_module(tmp_path, monkeypatch):
    """同名分发都必须保留。失效文件不算提供者，命中后不再检查该模块的子文件。"""
    names = []

    def locate(path):
        """记录探测路径。"""
        names.append(path)
        return tmp_path / path

    (tmp_path / "sample").mkdir()
    (tmp_path / "sample" / "a,b.py").touch()
    (tmp_path / "single.py").touch()
    records = {
        "RECORD": 'sample/missing.py,,\n"./sample/a,b.py",,\nsample/c.py,,\nsingle.py,,\nx.dist-info/METADATA,,\nabsent.py,,\n'
    }
    wheel = SimpleNamespace(
        metadata={"Name": "first"}, read_text=records.get, locate_file=locate
    )
    other = SimpleNamespace(
        metadata={"Name": "second"}, read_text={"top_level.txt": "sample\n"}.get
    )
    monkeypatch.setattr(validation.metadata, "distributions", lambda: [wheel, other])
    assert validation._distribution_owners() == {
        "sample": ["first", "second"],
        "single": ["first"],
    }
    assert names == ["sample/missing.py", "sample/a,b.py", "single.py", "absent.py"]
    (tmp_path / "sample" / "a,b.py").unlink()
    assert validation._distribution_owners()["sample"] == ["second"]


def test_wheel_entrypoint_requires_exact_existing_path(tmp_path):
    """同名文件和失效记录不能冒充已解析的入口，也无需枚举整个 wheel。"""
    origin = tmp_path / "sample" / "__init__.py"
    origin.parent.mkdir()
    origin.touch()
    records = {"RECORD": "other/__init__.py,,\n"}
    dist = SimpleNamespace(read_text=records.get, locate_file=tmp_path.joinpath)
    assert not validation._owns_entrypoint(dist, origin)
    records["RECORD"] += "sample/__init__.py,,\n"
    assert validation._owns_entrypoint(dist, origin)
    origin.unlink()
    assert not validation._owns_entrypoint(dist, origin)


@pytest.mark.parametrize("padding", [0, 33 * 1024])
def test_source_validation_keys_on_bytes_permissions_and_depth(tmp_path, padding):
    """权限缩减、同名文件替换及路径深度变化都需要重新检查。"""
    path = tmp_path / "pkg" / "main.py"
    path.parent.mkdir()
    path.write_bytes(b"import sample\nfrom .. import helper\n#" + b"x" * padding)
    manifest = SimpleNamespace(
        files=[SimpleNamespace(file="pkg/main.py")], imports={"sample": "distribution"}
    )
    validation.validate_sources(manifest, tmp_path)
    validation.validate_sources(manifest, tmp_path)
    manifest.imports.clear()
    with pytest.raises(ValueError, match="未授权"):
        validation.validate_sources(manifest, tmp_path)
    manifest.imports["sample"] = "distribution"
    manifest.files[0].file = "main.py"
    with pytest.raises(ValueError, match="跨包相对"):
        validation.validate_sources(manifest, path.parent)
    manifest.files[0].file = "pkg/main.py"
    path.write_bytes(b"import backend\n#" + b"x" * padding)
    with pytest.raises(ValueError, match="未授权"):
        validation.validate_sources(manifest, tmp_path)
