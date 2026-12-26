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
    names.clear()
    assert validation._distribution_owners({"sample"}) == {"sample": ["first", "second"]}
    assert names == ["sample/missing.py", "sample/a,b.py"]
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


def test_worker_reuses_only_matching_static_checks(tmp_path, monkeypatch):
    """只带入成功摘要。子进程仍要按本地内容和当前权限核对，不能跳过引用图。"""
    monkeypatch.setattr(validation, "_checked", set())
    path = tmp_path / "main.py"
    path.write_text("import example", encoding="utf8")
    manifest = SimpleNamespace(files=[SimpleNamespace(file=path.name)], imports={"example": "sample"})
    schema = {"$defs": {"item": {"type": "integer"}}, "$ref": "#/$defs/item"}
    validation.validate_sources(manifest, tmp_path)
    validation._validate_schema(schema)
    checked = validation.static_validation_snapshot()
    assert len(checked) == 3
    validation.inherit_static_validation(frozenset())
    assert not validation.static_validation_snapshot()
    validation.inherit_static_validation(checked)
    with monkeypatch.context() as patch:
        def unexpected(*args, **kwargs):
            pytest.fail("相同输入不应重复解析")

        patch.setattr(validation, "_check_source", unexpected)
        patch.setattr(validation.Draft202012Validator, "check_schema", unexpected)
        validation.validate_sources(manifest, tmp_path)
        validation._validate_schema(schema)
        with pytest.raises(ValueError, match="定义不存在"):
            validation._validate_schema({"$defs": {"other": {"type": "integer"}}, "$ref": "#/$defs/item"})

    manifest.imports.clear()
    with pytest.raises(ValueError, match="未授权"):
        validation.validate_sources(manifest, tmp_path)
    manifest.imports["example"] = "sample"
    path.write_text("import backend", encoding="utf8")
    with pytest.raises(ValueError, match="未授权"):
        validation.validate_sources(manifest, tmp_path)
    with pytest.raises(ValueError, match="schema 无效"):
        validation._validate_schema({"$defs": {"item": {"type": "wrong"}}, "$ref": "#/$defs/item"})
    assert validation.static_validation_snapshot() == checked


def test_workflow_worker_import_does_not_load_management_services():
    """在独立解释器中检查 Worker 导入边界和触发管理服务的公开名称。"""
    import subprocess
    import sys

    subprocess.run([sys.executable, "-B", "-c", """
import sys
from backend.service.application.workflows.worker import process
from backend.nodes.core_catalog import get_core_workflow_node_definitions
assert get_core_workflow_node_definitions()
assert 'backend.service.infrastructure.db.unit_of_work' not in sys.modules
assert 'backend.service.application.workflows.trigger_sources.trigger_source_service' not in sys.modules
from backend.service.application.workflows.trigger_sources import WorkflowTriggerSourceService
from backend.service.application.workflows.trigger_sources.trigger_source_service import WorkflowTriggerSourceService as real
assert WorkflowTriggerSourceService is real
"""], check=True)


def test_provider_metadata_read_only_for_requested_modules(monkeypatch):
    """仅按需读名称，同名分发不合并，新一轮检查重新读取。"""
    reads = []

    class Distribution:
        def __init__(self, name, module):
            self.name = name
            self.read_text = {"top_level.txt": module}.get

        @property
        def metadata(self):
            reads.append(self.name)
            return {"Name": self.name}

    items = [Distribution("one", "sample"), Distribution("two", "sample"), Distribution("other", "unused")]
    monkeypatch.setattr(validation.metadata, "distributions", lambda: items)
    owners = validation._distribution_owners()
    assert reads == []
    assert owners.get("sample") == owners["sample"] == ["one", "two"]
    assert reads == ["one", "two"]
    items.pop(0)
    assert validation._distribution_owners()["sample"] == ["two"]
