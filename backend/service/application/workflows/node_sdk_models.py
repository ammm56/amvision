"""隔离 SDK 与工作流模型生命周期，模型对象仅在同包消费者的受控调用内可用。"""

from amvar_node_sdk import LoadedModel, ModelInput, ModelLoad, ModelProvider
from backend.service.application.workflows.model_sessions import (
    WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY,
    WorkflowModelSessionLoadResult,
)


class PackageModel:
    """单个模型加载节点与其声明的消费节点集合。"""

    def __init__(self, key, provider: ModelProvider, nodes):
        self.key = key
        self.provider = provider
        self.model_family = provider.family
        self.consumers = dict(provider.consumers)
        node = nodes[key]
        if (
            not self.model_family
            or not self.consumers
            or node.input_ports
            or len(node.output_ports) != 1
            or node.output_ports[0].name != "model"
            or node.output_ports[0].multiple
            or node.metadata.get("model_family") != self.model_family
        ):
            raise ValueError("模型加载节点必须声明模型族与唯一的 model 输出")
        for consumer, capability in self.consumers.items():
            target = nodes[consumer]
            if (
                not isinstance(capability, str)
                or not capability.strip()
                or target.metadata.get("model_family") != self.model_family
                or not any(
                    p.name == "model"
                    and not p.multiple
                    and p.required
                    and p.payload_type_id == node.output_ports[0].payload_type_id
                    for p in target.input_ports
                )
            ):
                raise ValueError("模型消费端口或能力不符")

    def load(self, *, loader_node, consumer_node_type_ids, runtime_context):
        """检查同包消费关系，加载失败时不登记会话。"""
        from .node_sdk_adapter import _json_value, _readonly

        required = {self.consumers[c] for c in consumer_node_type_ids}
        if loader_node.node_type_id != self.key or not required:
            raise ValueError("模型加载身份不符")
        count = runtime_context.require_workflow_model_session_manager().get_preparing_loader_count()
        result = self.provider.load(
            ModelLoad(
                _readonly(_json_value(loader_node.parameters)),
                consumer_node_type_ids,
                max(1, count),
            )
        )
        if type(result) is not LoadedModel or result.session is None:
            raise ValueError("未取得模型")
        try:
            if not all(
                isinstance(v, str) and v.strip()
                for v in (
                    result.asset_id,
                    result.precision,
                    result.device,
                    *result.capabilities,
                )
            ) or not required.issubset(result.capabilities):
                raise ValueError("模型缺少所需能力或设备信息")
            return WorkflowModelSessionLoadResult(
                session=result.session,
                model_family=self.model_family,
                model_asset_id=result.asset_id,
                checkpoint_sha256=result.checkpoint_sha256,
                resolved_device=result.device,
                resolved_precision=result.precision,
                capabilities=tuple(result.capabilities),
                metadata=_json_value(dict(result.metadata or {})),
            )
        except Exception:
            self.close(result.session)
            raise

    def warmup(self, *, load_result, consumer_node_type_ids, runtime_context):
        """预热时不把宿主运行上下文交给节点包。"""
        return self.provider.warmup(load_result.session, consumer_node_type_ids)

    def validate(
        self, *, load_result, warmup_result, consumer_node_type_ids, runtime_context
    ):
        """仅保留验证后的 JSON 摘要，失败由生命周期管理器释放模型。"""
        from .node_sdk_adapter import _json_value

        result = _json_value(
            self.provider.validate(
                load_result.session, warmup_result, consumer_node_type_ids
            )
        )
        if not isinstance(result, dict) or result.get("warmup") != "passed":
            raise ValueError("模型预热未通过")
        return result

    def close(self, session):
        """交还本包创建的模型。"""
        self.provider.close(session)

    def bind(self, request, inputs, control):
        """以真实运行作用域和当前代次核对整个引用，禁止跨包或旧引用访问。"""
        scope = request.execution_metadata.get(
            WORKFLOW_MODEL_SESSION_SCOPE_ID_METADATA_KEY
        )
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("缺少模型作用域")
        manager = request.runtime_context.require_workflow_model_session_manager()
        key = request.node_definition.node_type_id
        if key == self.key:
            payload = manager.build_reference_payload(
                scope_id=scope, loader_node_id=request.node_id
            )
            if (
                payload.get("loader_node_type_id") != self.key
                or payload.get("model_family") != self.model_family
            ):
                raise ValueError("加载节点不匹配")
            return {"model": payload}

        capability = self.consumers[key]
        payload = inputs["model"]
        if payload["scope_id"] != scope or payload["loader_node_type_id"] != self.key:
            raise ValueError("模型引用不属于当前作用域或本包")
        lease = manager.resolve_reference(
            payload, expected_model_family=self.model_family, capability=capability
        )
        if lease.provider is not self or lease.reference.to_payload() != payload:
            raise ValueError("模型引用与当前登记不符")

        def apply(callback):
            """每次进入模型锁前后检查调用是否仍有效。"""
            control.checkpoint()
            with lease.locked_session(capability=capability) as session:
                control.checkpoint()
                result = callback(session)
                control.checkpoint()
                return result

        inputs["model"] = ModelInput(apply)
        return None
