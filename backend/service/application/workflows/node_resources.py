"""工作流节点跨进程设备与端口互斥。"""

from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from backend.contracts.nodes.node_resources import resource_key
from backend.nodes.node_pack_leases import pack_usage
from backend.service.application.errors import ResourceConflictError


@contextmanager
def resource_usage(root: Path, resources: Iterable[str]) -> Iterator[None]:
    """按整机物理键排序申请，冲突不返回其他项目或设备的身份。"""
    keys = {resource_key(item) for item in resources}
    with ExitStack() as stack:
        try:
            stack.enter_context(
                pack_usage(
                    root / ".amvision-node-packs" / "resources", keys, exclusive=True
                )
            )
        except ResourceConflictError as exc:
            raise ResourceConflictError("工作流端口或设备正在使用") from exc
        yield


def reserve_worker_resources(context, nodes, definitions) -> None:
    """预连接前以启动节点的静态声明持有资源，逆序关闭时先关设备再归还锁。"""
    from backend.contracts.nodes.node_resources import resolve_resources
    from backend.service.application.errors import ServiceConfigurationError

    requested = {}
    for node in nodes:
        templates = definitions[node.node_type_id].metadata.get("resources", ())
        if templates and node.enabled:
            requested[node.node_id] = resolve_resources(templates, node.parameters)
    if not requested:
        return
    if context.node_pack_root is None:
        raise ServiceConfigurationError("设备预连接缺少节点包资源根目录")
    resources = sorted({item for values in requested.values() for item in values})

    def reserve():
        """只在进程作用域内登记一次，失败时立即归还已取得的占用。"""
        stack = ExitStack()
        stack.enter_context(resource_usage(context.node_pack_root, resources))
        return stack

    context.process_resource_scope.get_or_create(
        ("startup.resources", tuple(sorted(requested))),
        reserve,
        lambda stack: stack.close(),
    )
    context.reserved_node_resources.update(requested)
