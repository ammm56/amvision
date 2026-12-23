"""将已登记的公开操作绑定到受控服务；扩展无法获取服务上下文或注入执行身份。"""

from functools import lru_cache

from backend.contracts.workflows.node_roles import operation
from backend.service.application.errors import InvalidRequestError


@lru_cache(maxsize=1)
def operations():
    """旧图和独立包共用一套处理器，迁移不复制运行逻辑。"""
    from .host_operations import operation_specs

    return {
        name: spec for spec in operation_specs()
        if (name := operation(spec.node_definition.node_type_id))
    }


def bind_operation(node, name, capabilities):
    """只允许显式声明的操作。端口、权限及项目身份由宿主校验。"""
    spec = operations().get(name)
    if (spec is None or node.node_pack_id != ("amvar.system-nodes" if name.startswith("system.") else "amvar.ui-nodes")
            or "operation.v1" not in capabilities or operation(node.node_type_id) != name
            or node.metadata.get("operation_v1") != name):
        raise ValueError("未声明或不支持的宿主操作")
    original = spec.node_definition
    if (node.input_ports != original.input_ports or node.output_ports != original.output_ports
            or node.parameter_schema != original.parameter_schema):
        raise ValueError("节点端口与宿主操作不一致")

    def invoke(request):
        """服务操作复用原执行上下文、任务提交事务和执行时限。"""
        if request.node_definition.node_type_id != node.node_type_id:
            raise InvalidRequestError("调用节点不匹配")
        if name.startswith("system.") and request.execution_metadata.get("_preview_execution"):
            raise InvalidRequestError("请使用正式运行实例调用系统能力")
        return spec.handler(request)

    return invoke
