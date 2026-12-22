"""Deployment runtime configuration 领域与 runtime adapter 测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.service.api.rest.v1.routes.detection_deployments.schemas import (
    DetectionDeploymentInstanceCreateRequestBody,
)
from backend.service.application.errors import ServiceConfigurationError
from backend.service.application.runtime.deployment import (
    cpu_device_resource_manager,
    runtime_capabilities,
)
from backend.service.application.runtime.deployment.cpu_device_resource_manager import (
    CpuDeviceResourceManager,
)
from backend.service.application.runtime.support.openvino_execution import (
    compile_openvino_model,
    get_openvino_runtime_diagnostics,
)
from backend.service.application.runtime.support.tensorrt_execution import (
    activate_tensorrt_optimization_profile,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentExecutionPolicy,
    DeploymentLifecycleOptions,
    DeploymentRuntimeConfiguration,
    OpenVinoCpuRuntimeOptions,
    OpenVinoGpuRuntimeOptions,
    OpenVinoNpuRuntimeOptions,
    deserialize_deployment_runtime_configuration,
    serialize_deployment_runtime_configuration,
)


def test_runtime_configuration_round_trip_uses_only_current_schema() -> None:
    """验证当前配置结构可无损持久化。"""

    configuration = DeploymentRuntimeConfiguration(
        execution=DeploymentExecutionPolicy(instance_count=2),
        backend_options=OpenVinoCpuRuntimeOptions(
            inference_num_threads=4,
            num_streams=1,
        ),
    )

    payload = serialize_deployment_runtime_configuration(configuration)

    assert deserialize_deployment_runtime_configuration(payload) == configuration
    with pytest.raises(ValueError, match="execution"):
        deserialize_deployment_runtime_configuration({"instance_count": 2})
    with pytest.raises(ValidationError, match="instance_count"):
        DetectionDeploymentInstanceCreateRequestBody.model_validate(
            {
                "project_id": "project-1",
                "model_type": "yolox",
                "model_version_id": "model-version-1",
                "instance_count": 2,
            }
        )


@pytest.mark.parametrize(
    ("configuration", "message"),
    [
        (
            DeploymentRuntimeConfiguration(
                execution=DeploymentExecutionPolicy(instance_count=True),
                backend_options=OpenVinoCpuRuntimeOptions(),
            ),
            "execution.instance_count 必须是整数",
        ),
        (
            DeploymentRuntimeConfiguration(
                lifecycle=DeploymentLifecycleOptions(warmup_dummy_image_size=(0, 640)),
                backend_options=OpenVinoCpuRuntimeOptions(),
            ),
            r"warmup_dummy_image_size\[0\]",
        ),
        (
            DeploymentRuntimeConfiguration(
                backend_options=OpenVinoCpuRuntimeOptions(num_streams=0),
            ),
            "backend_options.num_streams 不能小于 1",
        ),
    ],
)
def test_runtime_configuration_domain_validation_rejects_invalid_direct_inputs(
    configuration: DeploymentRuntimeConfiguration,
    message: str,
) -> None:
    """验证非 HTTP 入口也不能绕过运行时配置约束。"""

    with pytest.raises(ValueError, match=message):
        serialize_deployment_runtime_configuration(configuration)


def test_host_default_uses_physical_core_count_and_reports_scheduler_constraint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 OpenVINO CPU 默认线程数来自物理核心，并提示启动时会执行资源裁剪。"""

    monkeypatch.setattr(
        runtime_capabilities,
        "_read_cpu_hardware_summary",
        lambda: {
            "cpu_physical_core_count": 6,
            "cpu_logical_processor_count": 12,
        },
    )
    configuration = runtime_capabilities.build_host_default_runtime_configuration(
        runtime_backend="openvino",
        device_name="cpu",
    )

    assert isinstance(configuration.backend_options, OpenVinoCpuRuntimeOptions)
    assert configuration.backend_options.inference_num_threads == 6

    oversubscribed = DeploymentRuntimeConfiguration(
        execution=DeploymentExecutionPolicy(instance_count=2),
        backend_options=OpenVinoCpuRuntimeOptions(
            inference_num_threads=4,
            num_streams=1,
        ),
    )
    warnings = runtime_capabilities.evaluate_runtime_configuration_warnings(
        oversubscribed
    )

    assert len(warnings) == 1
    assert "8" in warnings[0]
    assert "6" in warnings[0]


def test_openvino_device_index_requires_a_matching_device() -> None:
    """指定设备序号时，不能把同类的其他设备视为可用。"""
    devices = ("CPU", "GPU.0")
    assert runtime_capabilities._is_openvino_device_available("GPU", devices)
    assert runtime_capabilities._is_openvino_device_available("GPU.0", devices)
    assert not runtime_capabilities._is_openvino_device_available("GPU.1", devices)


def test_cpu_device_resource_manager_configures_deployments_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证常驻 deployment 不会静态占用其他 deployment 的 CPU 线程容量。"""

    monkeypatch.setattr(
        cpu_device_resource_manager,
        "read_cpu_hardware_summary",
        lambda: {
            "cpu_physical_core_count": 8,
            "cpu_logical_processor_count": 16,
        },
    )
    manager = CpuDeviceResourceManager()
    configuration = DeploymentRuntimeConfiguration(
        execution=DeploymentExecutionPolicy(instance_count=2),
        backend_options=OpenVinoCpuRuntimeOptions(
            inference_num_threads=3,
            num_streams=1,
        ),
    )

    first_effective = manager.reserve(
        owner_id="sync-supervisor",
        deployment_instance_id="deployment-1",
        runtime_mode="sync",
        runtime_configuration=configuration,
    )
    second_effective = manager.reserve(
        owner_id="async-supervisor",
        deployment_instance_id="deployment-2",
        runtime_mode="async",
        runtime_configuration=configuration,
    )

    third_effective = manager.reserve(
        owner_id="sync-supervisor",
        deployment_instance_id="deployment-3",
        runtime_mode="sync",
        runtime_configuration=DeploymentRuntimeConfiguration(
            backend_options=OpenVinoCpuRuntimeOptions(
                inference_num_threads=1,
            )
        ),
    )

    snapshot = manager.snapshot()
    assert snapshot["scheduling_policy"] == "per_deployment_shared"
    assert snapshot["active_deployment_count"] == 3
    assert snapshot["requested_thread_capacity"] == 13
    assert snapshot["configured_thread_capacity"] == 13
    assert snapshot["shared_thread_capacity"] == 8
    assert snapshot["constrained_deployment_count"] == 0
    assert snapshot["overcommitted_deployment_count"] == 0
    assert snapshot["oversubscribed"] is False
    assert first_effective.backend_options.inference_num_threads == 3
    assert second_effective.backend_options.inference_num_threads == 3
    assert third_effective.backend_options.inference_num_threads == 1

    manager.release_owner("async-supervisor")
    assert manager.snapshot()["configured_thread_capacity"] == 7
    assert manager.warnings() == ()


def test_cpu_device_resource_manager_allows_many_idle_deployments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 deployment 数量超过核心数时仍可全部登记并使用相同共享 CPU 容量。"""

    monkeypatch.setattr(
        cpu_device_resource_manager,
        "read_cpu_hardware_summary",
        lambda: {
            "cpu_physical_core_count": 8,
            "cpu_logical_processor_count": 16,
        },
    )
    manager = CpuDeviceResourceManager()

    for index in range(32):
        effective = manager.reserve(
            owner_id="sync-supervisor",
            deployment_instance_id=f"deployment-{index}",
            runtime_mode="sync",
            runtime_configuration=DeploymentRuntimeConfiguration(
                execution=DeploymentExecutionPolicy(instance_count=2),
                backend_options=OpenVinoCpuRuntimeOptions(
                    inference_num_threads=8,
                ),
            ),
        )
        assert effective.backend_options.inference_num_threads == 4

    overcommitted = manager.reserve(
        owner_id="sync-supervisor",
        deployment_instance_id="deployment-overcommitted",
        runtime_mode="sync",
        runtime_configuration=DeploymentRuntimeConfiguration(
            execution=DeploymentExecutionPolicy(instance_count=16),
            backend_options=OpenVinoCpuRuntimeOptions(
                inference_num_threads=1,
            ),
        ),
    )

    snapshot = manager.snapshot()
    assert overcommitted.backend_options.inference_num_threads == 1
    assert snapshot["active_deployment_count"] == 33
    assert snapshot["configured_thread_capacity"] == 272
    assert snapshot["shared_thread_capacity"] == 8
    assert snapshot["constrained_deployment_count"] == 32
    assert snapshot["overcommitted_deployment_count"] == 1
    assert len(manager.warnings()) == 33


def test_cpu_device_resource_manager_resolves_auto_and_replaces_same_reservation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 auto 按本 deployment 实例数分核，并且重启不会重复登记。"""

    monkeypatch.setattr(
        cpu_device_resource_manager,
        "read_cpu_hardware_summary",
        lambda: {
            "cpu_physical_core_count": 8,
            "cpu_logical_processor_count": 16,
        },
    )
    manager = CpuDeviceResourceManager()
    configuration = DeploymentRuntimeConfiguration(
        execution=DeploymentExecutionPolicy(instance_count=2),
        backend_options=OpenVinoCpuRuntimeOptions(
            inference_num_threads="auto",
            num_streams=1,
        ),
    )

    first_effective = manager.reserve(
        owner_id="sync-supervisor",
        deployment_instance_id="deployment-auto",
        runtime_mode="sync",
        runtime_configuration=configuration,
    )
    restarted_effective = manager.reserve(
        owner_id="sync-supervisor",
        deployment_instance_id="deployment-auto",
        runtime_mode="sync",
        runtime_configuration=configuration,
    )

    assert first_effective.backend_options.inference_num_threads == 4
    assert restarted_effective.backend_options.inference_num_threads == 4
    assert manager.snapshot()["active_deployment_count"] == 1
    assert manager.snapshot()["configured_thread_capacity"] == 8


def test_openvino_compile_filters_unsupported_properties_and_records_effective_values() -> (
    None
):
    """验证统一 OpenVINO 编译入口记录 requested/effective 配置。"""

    compiled_model = _FakeCompiledModel(
        {
            "PERFORMANCE_HINT": "LATENCY",
            "NUM_STREAMS": 1,
        }
    )
    core = _FakeOpenVinoCore(compiled_model)
    openvino_module = _build_fake_openvino_module(core)
    configuration = DeploymentRuntimeConfiguration(
        backend_options=OpenVinoCpuRuntimeOptions(
            inference_num_threads=8,
            num_streams=1,
        )
    )

    session = compile_openvino_model(
        openvino_module=openvino_module,
        model_path="model.xml",
        device_name="CPU",
        base_properties={"CACHE_DIR": "cache"},
        runtime_configuration=configuration,
    )
    diagnostics = get_openvino_runtime_diagnostics(session)

    assert core.compile_properties["CACHE_DIR"] == "cache"
    assert core.compile_properties["PERFORMANCE_HINT"] == "LATENCY"
    assert isinstance(core.compile_properties["NUM_STREAMS"], _FakeStreamsNum)
    assert core.compile_properties["NUM_STREAMS"].value == 1
    assert diagnostics is not None
    assert diagnostics.requested["compile_properties"] == {
        "PERFORMANCE_HINT": "LATENCY",
        "INFERENCE_NUM_THREADS": 8,
        "NUM_STREAMS": 1,
    }
    assert diagnostics.effective["compile_properties"] == {
        "PERFORMANCE_HINT": "LATENCY",
        "NUM_STREAMS": 1,
    }
    assert any("INFERENCE_NUM_THREADS" in warning for warning in diagnostics.warnings)


def test_openvino_gpu_num_streams_uses_openvino_typed_value() -> None:
    """验证 GPU NUM_STREAMS 在编译边界转换为 OpenVINO 强类型值。"""

    compiled_model = _FakeCompiledModel(
        {
            "PERFORMANCE_HINT": "LATENCY",
            "NUM_STREAMS": 1,
        }
    )
    core = _FakeOpenVinoGpuCore(compiled_model)
    configuration = DeploymentRuntimeConfiguration(
        backend_options=OpenVinoGpuRuntimeOptions(num_streams=1)
    )

    session = compile_openvino_model(
        openvino_module=_build_fake_openvino_module(core),
        model_path="model.xml",
        device_name="GPU",
        base_properties={},
        runtime_configuration=configuration,
    )

    assert isinstance(core.compile_properties["NUM_STREAMS"], _FakeStreamsNum)
    assert core.compile_properties["NUM_STREAMS"].value == 1
    diagnostics = get_openvino_runtime_diagnostics(session)
    assert diagnostics is not None
    assert diagnostics.requested["compile_properties"]["NUM_STREAMS"] == 1
    assert diagnostics.effective["compile_properties"]["NUM_STREAMS"] == 1


@pytest.mark.parametrize(
    ("backend", "device", "installed", "expected"),
    [
        ("onnxruntime", "cpu", False, False),
        ("onnxruntime", "cuda:0", True, False),
        ("onnxruntime", "cpu", True, True),
        ("pytorch", "auto", False, False),
        ("tensorrt", "cpu", True, False),
        ("tensorrt", "cuda:0", True, True),
        ("rknn", "npu", False, False),
        ("unknown", "cpu", True, False),
    ],
)
def test_deployment_runtime_availability(
    monkeypatch: pytest.MonkeyPatch, backend: str, device: str, installed: bool, expected: bool
) -> None:
    """缺少依赖或设备类型不匹配时禁止报告运行环境可用。"""
    monkeypatch.setattr(runtime_capabilities.util, "find_spec", lambda _: object() if installed else None)
    result = runtime_capabilities.inspect_deployment_runtime_capabilities(
        runtime_backend=backend, device_name=device
    )
    assert result["available"] is expected
    assert bool(result["warnings"]) is not expected


def test_openvino_npu_capabilities_and_compile_properties_are_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证无 NPU 测试机也能覆盖 capability 和编译属性映射。"""

    compiled_properties = {
        "PERFORMANCE_HINT": "LATENCY",
        "PERFORMANCE_HINT_NUM_REQUESTS": 2,
        "INFERENCE_PRECISION_HINT": "f16",
        "NPU_TURBO": True,
        "NPU_TILES": 2,
        "NPU_COMPILATION_MODE_PARAMS": "optimization-level=1",
    }
    core = _FakeOpenVinoNpuCore(_FakeCompiledModel(compiled_properties))
    openvino_module = SimpleNamespace(Core=lambda: core)
    monkeypatch.setattr(runtime_capabilities.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(
        runtime_capabilities,
        "import_module",
        lambda _name: openvino_module,
    )

    capabilities = runtime_capabilities.inspect_deployment_runtime_capabilities(
        runtime_backend="openvino",
        device_name="npu",
    )

    assert capabilities["available"] is True
    assert capabilities["supported_backend_fields"] == [
        "performance_hint",
        "num_requests",
        "inference_precision",
        "turbo",
        "tiles",
        "compilation_mode_params",
    ]
    assert capabilities["read_only_properties"]["npu_max_tiles"] == 2
    assert (
        capabilities["default_runtime_configuration"]["backend_options"]["kind"]
        == "openvino-npu"
    )

    configuration = DeploymentRuntimeConfiguration(
        backend_options=OpenVinoNpuRuntimeOptions(
            performance_hint="latency",
            num_requests=2,
            inference_precision="f16",
            turbo=True,
            tiles=2,
            compilation_mode_params="optimization-level=1",
        )
    )
    session = compile_openvino_model(
        openvino_module=openvino_module,
        model_path="model.xml",
        device_name="NPU",
        base_properties={},
        runtime_configuration=configuration,
    )

    assert core.compile_properties == compiled_properties
    diagnostics = get_openvino_runtime_diagnostics(session)
    assert diagnostics is not None
    assert diagnostics.effective["compile_properties"] == compiled_properties
    assert diagnostics.warnings == ()


def test_tensorrt_profile_activation_validates_engine_range() -> None:
    """验证 TensorRT profile 使用 engine 声明的范围。"""

    context = _FakeTensorRtContext()
    engine = SimpleNamespace(num_optimization_profiles=2)

    activate_tensorrt_optimization_profile(
        engine=engine,
        context=context,
        stream=17,
        profile_index=1,
    )

    assert context.calls == [(1, 17)]
    with pytest.raises(ServiceConfigurationError, match="超出 engine 范围"):
        activate_tensorrt_optimization_profile(
            engine=engine,
            context=context,
            stream=17,
            profile_index=2,
        )


class _FakeCompiledModel:
    """提供 effective property 查询的 OpenVINO CompiledModel fake。"""

    def __init__(self, properties: dict[str, object]) -> None:
        self.properties = properties

    def get_property(self, name: str) -> object:
        return self.properties[name]


@pytest.mark.parametrize(
    "supported,effective,accepted",
    [(True, False, True), (False, False, False), (True, True, False)],
)
def test_openvino_auto_required_startup_policy_cannot_be_ignored(
    supported: bool,
    effective: bool,
    accepted: bool,
) -> None:
    """必要的 AUTO 适配不支持或未生效时必须拒绝创建会话。"""
    from backend.service.application.runtime.support.openvino_execution import (
        OpenVinoCompilationPolicy,
    )
    from backend.service.domain.deployments.deployment_runtime_configuration import (
        OpenVinoAutoRuntimeOptions,
    )

    session = _FakeCompiledModel(
        {"ENABLE_STARTUP_FALLBACK": effective, "EXECUTION_DEVICES": ["GPU.0"]}
    )
    captured: dict = {}

    def compile_model(path, device, properties):
        """核对仅改变 AUTO 启动属性，仍保留原来的设备选择。"""
        assert device == "AUTO"
        captured.update(properties)
        return session

    core = SimpleNamespace(
        get_property=lambda device, name: (
            ["PERFORMANCE_HINT", *(["ENABLE_STARTUP_FALLBACK"] if supported else [])]
            if name == "SUPPORTED_PROPERTIES"
            else False
        ),
        set_property=lambda device, properties: None,
        compile_model=compile_model,
    )
    options = {
        "openvino_module": SimpleNamespace(Core=lambda: core, __version__="test"),
        "model_path": "model.xml",
        "device_name": "AUTO",
        "base_properties": {},
        "runtime_configuration": DeploymentRuntimeConfiguration(
            backend_options=OpenVinoAutoRuntimeOptions()
        ),
        "compilation_policy": OpenVinoCompilationPolicy(
            False, "rfdetr-segmentation-auto-output-handover"
        ),
    }
    if not accepted:
        with pytest.raises(ServiceConfigurationError):
            compile_openvino_model(**options)
        return
    assert compile_openvino_model(**options) is session
    assert captured["ENABLE_STARTUP_FALLBACK"] is False
    diagnostics = get_openvino_runtime_diagnostics(session)
    assert (
        diagnostics.effective["compile_properties"]["compatibility_reason"]
        == "rfdetr-segmentation-auto-output-handover"
    )


class _FakeStreamsNum:
    """模拟 OpenVINO properties.streams.Num 强类型值。"""

    def __init__(self, value: int) -> None:
        self.value = value


def _build_fake_openvino_module(core: object) -> SimpleNamespace:
    """构建带 streams.Num 类型入口的 OpenVINO module fake。"""

    return SimpleNamespace(
        Core=lambda: core,
        properties=SimpleNamespace(
            streams=SimpleNamespace(Num=_FakeStreamsNum),
        ),
    )


class _FakeOpenVinoCore:
    """提供 capability 查询和 compile_model 的 OpenVINO Core fake。"""

    def __init__(self, compiled_model: _FakeCompiledModel) -> None:
        self.compiled_model = compiled_model
        self.compile_properties: dict[object, object] = {}

    def get_property(self, device_name: str, name: str) -> list[str]:
        assert device_name == "CPU"
        assert name == "SUPPORTED_PROPERTIES"
        return ["PERFORMANCE_HINT", "NUM_STREAMS"]

    def compile_model(
        self,
        model_path: str,
        device_name: str,
        properties: dict[object, object],
    ) -> _FakeCompiledModel:
        assert model_path == "model.xml"
        assert device_name == "CPU"
        self.compile_properties = properties
        return self.compiled_model


class _FakeOpenVinoGpuCore(_FakeOpenVinoCore):
    """提供 GPU capability 查询和 compile_model 的 OpenVINO Core fake。"""

    def get_property(self, device_name: str, name: str) -> list[str]:
        assert device_name == "GPU"
        assert name == "SUPPORTED_PROPERTIES"
        return ["PERFORMANCE_HINT", "NUM_STREAMS"]

    def compile_model(
        self,
        model_path: str,
        device_name: str,
        properties: dict[object, object],
    ) -> _FakeCompiledModel:
        assert model_path == "model.xml"
        assert device_name == "GPU"
        self.compile_properties = properties
        return self.compiled_model


class _FakeOpenVinoNpuCore:
    """提供 NPU capability、只读属性和编译行为。"""

    available_devices = ("CPU", "NPU")

    def __init__(self, compiled_model: _FakeCompiledModel) -> None:
        self.compiled_model = compiled_model
        self.compile_properties: dict[object, object] = {}

    def get_property(self, device_name: str, name: str) -> object:
        assert device_name == "NPU"
        if name == "SUPPORTED_PROPERTIES":
            return [
                "PERFORMANCE_HINT",
                "PERFORMANCE_HINT_NUM_REQUESTS",
                "INFERENCE_PRECISION_HINT",
                "NPU_TURBO",
                "NPU_TILES",
                "NPU_COMPILATION_MODE_PARAMS",
                "NPU_MAX_TILES",
            ]
        if name == "NPU_MAX_TILES":
            return 2
        raise RuntimeError(f"unsupported property: {name}")

    def compile_model(
        self,
        model_path: str,
        device_name: str,
        properties: dict[object, object],
    ) -> _FakeCompiledModel:
        assert model_path == "model.xml"
        assert device_name == "NPU"
        self.compile_properties = properties
        return self.compiled_model


class _FakeTensorRtContext:
    """记录 TensorRT optimization profile 激活调用。"""

    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def set_optimization_profile_async(self, profile_index: int, stream: int) -> bool:
        self.calls.append((profile_index, stream))
        return True


def test_windows_auto_warms_final_device_and_reads_live_diagnostics(monkeypatch):
    """Windows AUTO 仅关闭临时启动辅助，健康信息更新后不污染编译期快照。"""
    from backend.service.application.runtime.support import openvino_execution as ov
    from backend.service.domain.deployments.deployment_runtime_configuration import (
        OpenVinoAutoRuntimeOptions,
    )

    monkeypatch.setattr(ov, "os", SimpleNamespace(name="nt", environ={}, getpid=lambda: 1))
    session = _FakeCompiledModel({"EXECUTION_DEVICES": ["GPU.0"], "LOADED_FROM_CACHE": True})
    captured = {}
    core = SimpleNamespace(
        get_property=lambda device, name: (
            ["PERFORMANCE_HINT", "ENABLE_STARTUP_FALLBACK"] if name == "SUPPORTED_PROPERTIES" else False
        ),
        set_property=lambda device, props: None,
        compile_model=lambda path, device, props: captured.update(device=device, **props) or session,
    )
    instances = []

    def make_core():
        """记录需要初始化的插件数量。"""
        instances.append(core)
        return core

    module = SimpleNamespace(Core=make_core)
    model = compile_openvino_model(
        openvino_module=module,
        model_path="model.xml",
        device_name="AUTO",
        base_properties={},
        runtime_configuration=DeploymentRuntimeConfiguration(backend_options=OpenVinoAutoRuntimeOptions()),
    )
    assert captured["device"] == "AUTO"
    assert captured["ENABLE_STARTUP_FALLBACK"] is False
    assert "ENABLE_RUNTIME_FALLBACK" not in captured
    original = get_openvino_runtime_diagnostics(model).effective["compile_properties"]
    session.properties["EXECUTION_DEVICES"] = ["CPU"]
    updated = get_openvino_runtime_diagnostics(model).effective["compile_properties"]
    assert original["EXECUTION_DEVICES"] == ["GPU.0"]
    assert updated["EXECUTION_DEVICES"] == ["CPU"]
    assert updated["LOADED_FROM_CACHE"] is True
    compile_openvino_model(
        openvino_module=module,
        model_path="other.xml",
        device_name="AUTO",
        base_properties={},
        runtime_configuration=DeploymentRuntimeConfiguration(backend_options=OpenVinoAutoRuntimeOptions()),
    )
    assert instances == [core]
