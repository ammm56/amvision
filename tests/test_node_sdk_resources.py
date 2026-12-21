"""受管 SDK 对模型和点云的作用域约束。"""

from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from amvar_node_sdk import LoadedModel, ModelProvider
from backend.nodes.node_sdk_validation import _validate_schema
from backend.service.application.workflows.node_sdk_models import PackageModel
from backend.service.application.workflows.model_sessions import (
    WorkflowModelSessionLease, WorkflowModelSessionReference,
)
from backend.service.application.workflows.node_sdk_clouds import borrow_cloud
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime
from backend.service.application.runtime.resource_scope import get_or_create_workflow_resource_scope
from tests.point_cloud_support import policy
from tests.test_point_cloud_runtime import root_cloud


def test_local_schema_refs_are_bounded():
    """只允许同一根文档内有界的定义，不访问外部资源。"""
    _validate_schema({"$defs":{"point":{"type":"number"}}, "$ref":"#/$defs/point"})
    for value in [
        {"$ref":"https://example.invalid/schema"},
        {"$ref":"#/$defs/no"},
        {"$defs":{"loop":{"$ref":"#/$defs/loop"}}},
        {"$id":"https://example.invalid/"},
    ]:
        with pytest.raises(ValueError):
            _validate_schema(value)


def test_cloud_view_is_scoped_and_read_only():
    """在真正的点云作用域中注册和读取，回调结束即释放，拒绝跨运行引用。"""
    io = policy()
    request = SimpleNamespace(
        execution_metadata={"workflow_run_id":"run"},
        runtime_context=SimpleNamespace(point_cloud_policy=SimpleNamespace(io=io)),
    )
    scope = get_or_create_workflow_resource_scope(request.execution_metadata)
    control = SimpleNamespace(checkpoint=lambda:None)
    try:
        runtime = get_cloud_runtime(scope, run_id="run", policy=io)
        cloud, _ = root_cloud(runtime)
        payload = cloud.model_dump(mode="json")
        with ExitStack() as stack:
            with pytest.raises(ValueError):
                borrow_cloud(request,dict(payload,run_id="other"),control,stack)
            reader = borrow_cloud(request,payload,control,stack)
            assert reader.point_count == 6
            def check(fields):
                points = fields["positions"]
                assert points.readonly and points[1,2] == 5
                return points
            expired = reader.read(0,2,check)
            with pytest.raises(ValueError):
                expired.tobytes()
        with pytest.raises(RuntimeError):
            reader.read(0,2,check)
    finally:
        scope.close()


def test_sdk_model_lifecycle_and_binding():
    """本包验证后的模型按能力串行借用，不允许伪造代次、加载器和作用域。"""
    events = []
    model = object()
    port=SimpleNamespace(name="model",multiple=False,required=True,payload_type_id="sample-model.v1")
    metadata={"model_family":"sample"}
    loader=SimpleNamespace(node_type_id="load",parameters={},input_ports=[],output_ports=[port],metadata=metadata)
    consumer=SimpleNamespace(node_type_id="predict",input_ports=[port],metadata=metadata)
    provider=ModelProvider(
        "sample",{"predict":"infer"},
        lambda cfg: LoadedModel(model,"weights","cpu","fp32",("infer",)),
        lambda session,consumers: session is model,
        lambda session,result,consumers: {"warmup":"passed" if result else "failed"},
        events.append,
    )
    binding=PackageModel("load",provider,{"load":loader,"predict":consumer})
    manager=SimpleNamespace(get_preparing_loader_count=lambda:2)
    context=SimpleNamespace(require_workflow_model_session_manager=lambda:manager)
    options=dict(consumer_node_type_ids=("predict",),runtime_context=context)
    result=binding.load(loader_node=loader,**options)
    warm=binding.warmup(load_result=result,**options)
    assert binding.validate(load_result=result,warmup_result=warm,**options)=={"warmup":"passed"}
    reference=WorkflowModelSessionReference("scope","l","load",1,"sample","weights",None,"cpu","fp32",("infer",))
    lease=WorkflowModelSessionLease(reference,binding,result,"fingerprint",{})
    manager.resolve_reference=lambda payload,**kwargs: lease
    manager.build_reference_payload=lambda **kwargs: reference.to_payload()
    request=SimpleNamespace(node_id="l",node_definition=loader,runtime_context=context,
        execution_metadata={"workflow_model_session_scope_id":"scope"})
    control=SimpleNamespace(checkpoint=lambda:None)
    payload=binding.bind(request,{},control)
    request.node_definition=consumer
    for change in ({"generation":2},{"scope_id":"other"},{"loader_node_type_id":"another"}):
        with pytest.raises(ValueError):
            binding.bind(request,{"model":dict(payload["model"],**change)},control)
    binding.bind(request,payload,control)
    assert payload["model"].apply(lambda session:session is model)
    binding.close(model)
    assert events==[model]
