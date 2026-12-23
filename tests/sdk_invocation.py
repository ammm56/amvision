"""为节点包单测提供只读 SDK 调用。"""

from types import MappingProxyType

import pytest

from amvar_node_sdk import Control, Definition, Invocation


def _freeze(value):
    """冻结 JSON 容器，模拟运行时边界。"""
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


def invocation(*, node_id, node_type_id, parameters, inputs):
    """构造不提供跨包能力的节点调用。"""

    def reject(*args):
        raise AssertionError("不应跨包调用")

    return Invocation(
        node_pack_id=node_type_id.split(".")[1] + ".nodes",
        node_pack_version="0.1.10",
        definition=Definition(node_type_id, "0.1.10", {}, {}),
        node_id=node_id,
        run_id="test",
        invocation_id="test-call",
        purpose="workflow",
        parameters=_freeze(parameters),
        inputs=_freeze(inputs),
        control=Control(lambda: None, lambda: 30.0, lambda: False, reject, reject),
        call=reject,
        reserve_device=lambda identity: None,
    )


def vision_call(handler, *, timeout=30):
    """把用于单测的宿主输入经正式 SDK 矩阵会话传给处理器。"""
    from dataclasses import replace
    from types import SimpleNamespace

    from backend.service.application.workflows.node_sdk_adapter import (
        _scope,
        bind_run_resource,
    )
    from backend.service.application.workflows.node_sdk_vision import VisionSession

    def run(request, *args, **kwargs):
        """每次测试调用都重新绑定端口并回收控制句柄。"""
        definition = request.node_definition
        ports = getattr(definition, "input_ports", None)
        if ports is None:
            ports = [
                SimpleNamespace(
                    name=name,
                    payload_type_id={
                        "image": "image-ref.v1",
                        "prompt_image": "image-ref.v1",
                        "prompts": "prompt-regions.v1",
                        "frames": "frame-window.v1",
                    }.get(name, "value.v1"),
                )
                for name in request.input_values
            ]
        node_type = getattr(definition, "node_type_id", "custom.connector.test")
        base = invocation(
            node_id=request.node_id,
            node_type_id=node_type,
            parameters=request.parameters,
            inputs=request.input_values,
        )
        with _scope(request, timeout) as control:
            vision = VisionSession(
                request,
                control,
                (
                    "image.matrix",
                    "image.preview",
                    "measurement.read",
                    "image.save",
                    "image.save.request",
                ),
                request.input_values,
                request.parameters,
                ports,
            )
            call = replace(
                base,
                control=control,
                vision=vision,
                run_resource=bind_run_resource(
                    request, control, base.node_pack_id, base.node_pack_version
                ),
                run_id=request.execution_metadata.get("workflow_run_id", ""),
            )
            return handler(call, *args, **kwargs)

    return run


@pytest.fixture
def model_call():
    """直接测试模型消费者时也使用受管池和完整的关闭顺序。"""
    from contextlib import ExitStack
    from types import SimpleNamespace

    from backend.service.application.runtime.resource_scope import (
        get_or_create_workflow_resource_scope,
    )
    from backend.service.application.workflows.node_sdk_adapter import bind_session_pool

    request = SimpleNamespace(runtime_context=None, execution_metadata={})
    scope = get_or_create_workflow_resource_scope(request.execution_metadata)
    with ExitStack() as leases:
        leases.callback(scope.close)
        acquire = bind_session_pool(
            request, SimpleNamespace(checkpoint=lambda: None), leases, "test", "1"
        )
        yield SimpleNamespace(acquire_session=acquire)
