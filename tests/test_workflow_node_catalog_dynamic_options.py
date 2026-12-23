"""workflow node catalog 动态枚举选项测试。"""

from __future__ import annotations

from types import SimpleNamespace

from backend.contracts.workflows.workflow_graph import NodeDefinition, NodeParameterUiEnumOption

from backend.service.api.rest.v1.routes.workflows import node_catalog_helpers


def test_empty_optional_enum_has_a_visible_label() -> None:
    """可选协议允许留空，不能因此让整个节点目录拒绝加载。"""
    options = node_catalog_helpers._build_parameter_ui_enum_options(
        {"enum": ["", "abc"]}, {}, dynamic_options={}
    )
    assert [option.value for option in options] == ["", "abc"]
    assert options[0].label == "未设置"


def test_catalog_reuses_dynamic_sources_only_within_one_response(monkeypatch) -> None:
    """同次响应只探测一次，后续请求重新探测且不改写原始定义。"""
    calls: list[object] = []
    current = "first"

    def resolve(source: object) -> tuple[NodeParameterUiEnumOption, ...] | None:
        """记录受控动态来源，其他来源继续使用静态枚举。"""
        calls.append(source)
        if source == "system.torch.devices":
            return (NodeParameterUiEnumOption(value=current, label=current),)
        return None

    monkeypatch.setattr(node_catalog_helpers, "_build_dynamic_parameter_ui_enum_options", resolve)
    definition = NodeDefinition(
        node_type_id="core.test.options", display_name="Options", category="core.test.options",
        implementation_kind="core-node", runtime_kind="python-callable",
        parameter_schema={"type": "object", "properties": {
            "device": {"type": "string", "x-amvision-ui": {"enum_source": "system.torch.devices"}},
            "other_device": {"type": "string", "x-amvision-ui": {"enum_source": "system.torch.devices"}},
            "fallback": {"type": "string", "enum": ["a", "b"], "x-amvision-ui": {"enum_source": "unknown"}},
        }},
    )
    before = definition.model_dump()
    definitions = [definition, definition.model_copy(update={"node_type_id": "core.test.other"})]
    first = node_catalog_helpers._build_effective_node_definitions(definitions)
    assert calls.count("system.torch.devices") == 1
    assert calls.count("unknown") == 1
    assert [item.value for item in first[0].parameter_ui_schema.fields[0].enum_options] == ["first"]
    assert [item.value for item in first[0].parameter_ui_schema.fields[2].enum_options] == ["a", "b"]
    current = "second"
    second = node_catalog_helpers._build_effective_node_definitions(definitions)
    assert calls.count("system.torch.devices") == 2
    assert [item.value for item in second[1].parameter_ui_schema.fields[0].enum_options] == ["second"]
    assert definition.model_dump() == before


def test_unrecognized_enum_source_keeps_static_fallback() -> None:
    """非字符串的未知来源不进入缓存，保留原有静态枚举兼容行为。"""
    options = node_catalog_helpers._build_parameter_ui_enum_options(
        {"enum": [1, 2]}, {"enum_source": {"unsupported": True}}, dynamic_options={},
    )
    assert [item.value for item in options] == [1, 2]


class _FakeCudaRuntime:
    """提供测试所需的最小 CUDA runtime 接口。"""

    def __init__(self, *, available: bool, names: tuple[str, ...], bf16: bool) -> None:
        self._available = available
        self._names = names
        self._bf16 = bf16

    def is_available(self) -> bool:
        """返回 CUDA 是否可用。"""

        return self._available

    def device_count(self) -> int:
        """返回 CUDA 设备数。"""

        return len(self._names)

    def get_device_name(self, device_index: int) -> str:
        """返回指定 CUDA 设备名称。"""

        return self._names[device_index]

    def is_bf16_supported(self) -> bool:
        """返回 BF16 是否可用。"""

        return self._bf16


def test_dynamic_torch_options_only_expose_cpu_without_cuda(monkeypatch) -> None:
    """验证无 CUDA 环境不会显示不可执行的设备和精度。"""

    fake_torch = SimpleNamespace(
        cuda=_FakeCudaRuntime(available=False, names=(), bf16=False)
    )
    monkeypatch.setattr(node_catalog_helpers, "_try_import_torch", lambda: fake_torch)

    device_options = node_catalog_helpers._build_torch_device_options()
    precision_options = node_catalog_helpers._build_torch_precision_options()

    assert [item.value for item in device_options] == ["auto", "cpu"]
    assert [item.value for item in precision_options] == ["auto", "fp32"]


def test_dynamic_torch_options_expose_real_cuda_capabilities(monkeypatch) -> None:
    """验证 CUDA 设备名称和支持的精度会进入下拉选项。"""

    fake_torch = SimpleNamespace(
        cuda=_FakeCudaRuntime(
            available=True,
            names=("NVIDIA RTX A", "NVIDIA RTX B"),
            bf16=True,
        )
    )
    monkeypatch.setattr(node_catalog_helpers, "_try_import_torch", lambda: fake_torch)

    device_options = node_catalog_helpers._build_torch_device_options()
    precision_options = node_catalog_helpers._build_torch_precision_options()

    assert [item.value for item in device_options] == [
        "auto",
        "cpu",
        "cuda:0",
        "cuda:1",
    ]
    assert device_options[2].label == "CUDA 0 · NVIDIA RTX A"
    assert [item.value for item in precision_options] == [
        "auto",
        "fp32",
        "fp16",
        "bf16",
    ]


def test_dynamic_sam3_options_only_expose_installed_assets(monkeypatch, tmp_path) -> None:
    """动态选项读取本地预训练清单，忽略只拷贝了清单的缺失模型。"""
    import json

    monkeypatch.setattr("amvar_node_sdk.model_tools.pretrained_root", lambda: tmp_path)
    for index, (asset, name) in enumerate((
        ("sam3/default", "sam3"),
        ("sam3/industrial-a", "sam3-industrial"),
        ("sam3/uninstalled", "uninstalled"),
    )):
        folder = tmp_path / "sam3" / "segmentation" / str(index)
        folder.mkdir(parents=True)
        if index < 2:
            (folder / "model.pt").write_bytes(b"test")
        (folder / "manifest.json").write_text(json.dumps({
            "model_asset_id": asset, "model_name": name, "checkpoint_path": "model.pt",
            "architecture_id": "sam3",
        }), encoding="utf-8")

    options = node_catalog_helpers._build_sam3_model_asset_options()

    assert [item.value for item in options] == [
        "sam3/default",
        "sam3/industrial-a",
    ]
    assert options[1].label == "sam3-industrial · sam3/industrial-a"
