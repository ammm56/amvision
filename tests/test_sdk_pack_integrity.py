"""验证节点构建内容、分发归属、视觉资源边界。"""

from base64 import urlsafe_b64encode
from hashlib import sha256
from importlib import metadata
from pathlib import Path
from shutil import copytree
from types import SimpleNamespace

import numpy as np
import pytest

from amvar_node_sdk.build import build_directory
from backend.nodes.node_pack_candidate import _registration_snapshot
from backend.nodes.node_pack_snapshot import Artifact, Package, Selection, Snapshot
from backend.nodes.node_sdk_validation import _validate_schema, _verified_provider
from backend.nodes.runtime_support import ExecutionImageRegistry, register_image_matrix
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.node_sdk_vision import VisionSession


def test_registration_limits_revalidation_to_affected_dependency_closure():
    """涉及升级的使用方还需要其他上游，不能漏检，也不能引入无关的大型目录。"""

    def package(*dependencies):
        """模拟一个已启用的独立制品。"""
        artifact = Artifact(
            digest="a" * 64, archive_sha256="b" * 64, dependencies=list(dependencies)
        )
        return Package(
            backend=Selection(enabled=True, version="1", versions={"1": artifact})
        )

    state = Snapshot(
        generation=7,
        packages={
            "provider": package("base"),
            "consumer": package("provider", "sibling"),
            "base": package(),
            "sibling": package("base"),
            "other": package(),
        },
    )
    affected = state.affected("provider")
    assert affected == {"provider", "consumer"}
    selected = _registration_snapshot(state, affected)
    assert selected.generation == 7 and set(selected.packages) == set(
        state.packages
    ) - {"other"}
    assert "other" in state.packages
    state.packages["base"].backend.enabled = False
    with pytest.raises(InvalidRequestError):
        _registration_snapshot(state, affected)


def test_shared_definitions_do_not_bypass_document_validation():
    """跨节点复用定义时仍检查未引用的错误定义、根规则和本地引用。"""
    schema = {"$defs": {"point": {"type": "integer"}, "optional": True}, "$ref": "#/$defs/point"}
    _validate_schema(schema)
    _validate_schema({**schema, "title": "另一节点"})
    for change in (
        {"$defs": {**schema["$defs"], "unused": {"type": "unknown"}}},
        {"$defs": {"point": None}},
        {"$defs": {"point": {"$ref": "#/$defs/point"}}},
        {"$defs": {"other": {"type": "integer"}}},
        {"$defs": []},
        {"type": "invalid"},
    ):
        with pytest.raises(ValueError):
            _validate_schema({**schema, **change})
    _validate_schema(schema)


def test_shared_properties_do_not_bypass_current_schema_checks(monkeypatch):
    """属性改名可以复用值，但变更、无效兄弟规则、丢失的引用均应拒绝。"""
    from backend.nodes import node_sdk_validation as validation

    monkeypatch.setattr(validation, "_checked", set())
    field = {"type": "integer", "minimum": 0}
    schema = {"properties": {"x": field, "y": field}}
    _validate_schema(schema)
    assert set(schema["properties"]) == {"x", "y"}
    _validate_schema({"properties": {"renamed": field}})
    _validate_schema({"$defs": {"item": field}, "properties": {"x": {"$ref": "#/$defs/item"}}})
    checked = validation.static_validation_snapshot()
    for invalid in (
        {"properties": []},
        {"properties": {"x": field}, "required": False},
        {"properties": {"x": field, "y": {"type": "integer", "minimum": "bad"}}},
        {"properties": {"x": {"$ref": "#/$defs/item"}}},
        {"properties": {"x": {"type": "unknown"}, "y": {"type": "unknown"}}},
    ):
        with pytest.raises(ValueError):
            _validate_schema(invalid)
    assert validation.static_validation_snapshot() == checked


def test_property_meta_checks_preserve_constraints_and_actual_values(monkeypatch):
    """元模式规则可以复用，字段的注解、常量、必填条件和嵌套属性不能串用。"""
    from copy import deepcopy
    from backend.nodes import node_sdk_validation as validation

    monkeypatch.setattr(validation, "_checked", set())
    left = {"type": "string", "title": "a", "description": "first", "const": "a", "default": "a"}
    right = {**left, "title": "b", "description": "second", "const": "b", "default": "b"}
    doc = {"type": "object", "properties": {"a": left, "b": right}, "required": ["a", "b"]}
    original = deepcopy(doc)
    _validate_schema(doc)
    assert validation._property_rule_key(left) == validation._property_rule_key(right)
    assert doc == original
    validator = validation.Draft202012Validator(doc)
    assert validator.is_valid({"a": "a", "b": "b"})
    assert not validator.is_valid({"a": "b", "b": "a"})
    for invalid in ({"title": 1}, {"description": False}, {"pattern": "["}, {"type": "wrong"}):
        with pytest.raises(ValueError):
            _validate_schema({"properties": {"a": {**left, **invalid}}})
    for name in ("title", "description", "const", "default"):
        with pytest.raises(ValueError):
            _validate_schema({"properties": {"a": {"properties": {name: {"type": "wrong"}}}}})


@pytest.mark.parametrize("size", [1, 20_000, 270_000])
def test_recheck_changed_schema_after_success(size):
    """相同对象修改后必须重新检查，异常结果不可污染下一次合法声明。"""
    schema = {"description": "x" * size, "properties": {"width": {"type": "integer"}}}
    _validate_schema(schema)
    _validate_schema(schema)
    with pytest.raises(ValueError):
        _validate_schema({"properties": {1: {}}})
    schema["properties"]["width"]["type"] = "invalid"
    with pytest.raises(ValueError):
        _validate_schema(schema)
    schema["properties"]["width"]["type"] = "integer"
    _validate_schema(schema)


def test_build_refuses_changed_files_and_existing_destination(tmp_path):
    """文件改变后不可继续沿用旧清单。"""
    source = copytree(Path("custom_nodes/hello_world_nodes"), tmp_path / "hello")
    archive = tmp_path / "hello.zip"
    build_directory(source, archive, publisher="amvar")
    with pytest.raises(FileExistsError):
        build_directory(source, archive, publisher="amvar")
    (source / "backend/entry.py").write_bytes(b"")
    with pytest.raises(ValueError, match="摘要"):
        build_directory(source, tmp_path / "new.zip", publisher="amvar")


def test_duplicate_module_uses_unique_matching_binary(tmp_path, monkeypatch):
    """同一模块的多个分发必须只有声明的分发完整匹配。"""
    root = tmp_path / "cv2"
    root.mkdir()
    origin = root / "__init__.py"
    origin.write_bytes(b"")
    native = root / "cv2.pyd"
    native.write_bytes(b"standard")
    layouts = {"opencv-python": b"standard", "opencv-python-headless": b"headless"}

    def distribution(name):
        """模拟两个 wheel 的 RECORD。"""
        files = []
        for file, content in [(origin, b""), (native, layouts[name])]:
            entry = metadata.PackagePath(file.relative_to(tmp_path).as_posix())
            entry.hash = metadata.FileHash(
                "sha256="
                + urlsafe_b64encode(sha256(content).digest()).decode().rstrip("=")
            )
            files.append(entry)
        return SimpleNamespace(files=files, locate_file=lambda item: tmp_path / item)

    monkeypatch.setattr(metadata, "distribution", distribution)
    assert _verified_provider("cv2", layouts, "opencv-python", origin)
    for value in (b"mixed", b"headless"):
        native.write_bytes(value)
        with pytest.raises(ValueError):
            _verified_provider("cv2", layouts, "opencv-python", origin)
    layouts["opencv-python"] = b"headless"
    with pytest.raises(ValueError):
        _verified_provider("cv2", layouts, "opencv-python", origin)


def test_local_references_only():
    """允许本地非递归定义，禁止远端和循环引用。"""
    _validate_schema({"$defs": {"x": {"type": "string"}}, "$ref": "#/$defs/x"})
    for schema in (
        {"$ref": "https://example.org/unknown"},
        {"$defs": {"x": {"$ref": "#/$defs/x"}}},
    ):
        with pytest.raises(ValueError):
            _validate_schema(schema)


def test_vision_only_uses_bound_references(tmp_path, monkeypatch):
    """工作副本无法引入其他路径，标定映射键可正常解析。"""
    request = SimpleNamespace(
        node_id="n",
        execution_metadata={"execution_image_registry": ExecutionImageRegistry()},
    )
    payload = register_image_matrix(
        request, image_matrix=np.ones((4, 4, 3), dtype=np.uint8)
    )
    request.input_values = {
        "image": payload,
        "anything": {"value": {"object_key": "other.npy"}},
        "maps": {"rectification": {"map_object_keys": {"left_map_x": "rect/left.npy"}}},
    }
    ports = [
        SimpleNamespace(name=name, payload_type_id=kind)
        for name, kind in zip(
            request.input_values,
            ("image-ref.v1", "value.v1", "stereo-calibration.v1"),
            strict=True,
        )
    ]
    vision = VisionSession(
        request,
        SimpleNamespace(checkpoint=lambda: None),
        ("image.matrix", "measurement.read"),
        request.input_values,
        {},
        ports,
    )
    monkeypatch.setattr(
        "backend.service.application.workflows.node_sdk_vision.images.require_dataset_storage",
        lambda _: SimpleNamespace(resolve=lambda key: tmp_path / key),
    )
    assert vision.artifact("rect/left.npy") == tmp_path / "rect/left.npy"
    with pytest.raises(ValueError):
        vision.artifact("other.npy")
    vision.inputs["image"]["image_handle"] = "other"
    with pytest.raises(ValueError, match="未绑定"):
        vision.decode(image_payload=vision.inputs["image"])
    assert not vision.read()[1].flags.writeable
    vision.verify({"image": payload}, {"image": ports[0]})
    with pytest.raises(ValueError):
        vision.verify({"image": dict(payload, local_path="bad")}, {"image": ports[0]})


def test_region_source_summary_does_not_grant_image_access():
    """无原图句柄的几何摘要允许参与运算，不授予读图权限。"""
    summary = {"width": 128, "height": 64}
    inputs = {"regions": {"items": [], "source_image": summary}}
    vision = VisionSession(
        SimpleNamespace(execution_metadata={}, input_values=inputs),
        SimpleNamespace(checkpoint=lambda: None),
        ("image.matrix",),
        inputs,
        {},
        [SimpleNamespace(name="regions", payload_type_id="regions.v1")],
    )
    assert vision.inputs["regions"]["source_image"] == summary
    with pytest.raises(ValueError, match="未绑定"):
        vision.decode(image_payload=summary)
