"""工作流与后台服务共用的物理资源互斥和服务声明解析。"""

from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator

from backend.contracts.nodes.node_pack_service import (
    NodePackService,
    resolve_resources,
    resource_key,
)
from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_pack_leases import pack_usage
from backend.nodes.node_pack_snapshot import Pointer
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
)


@contextmanager
def resource_usage(root: Path, resources: Iterable[str]) -> Iterator[None]:
    """按整机物理键排序申请，冲突不返回其他项目或设备的身份。"""
    keys = {resource_key(item) for item in resources}
    with ExitStack() as stack:
        try:
            stack.enter_context(pack_usage(root / ".amvision-node-packs" / "resources", keys, exclusive=True))
        except ResourceConflictError as exc:
            raise ResourceConflictError("服务端口或设备正在使用") from exc
        yield


@dataclass(frozen=True)
class Plan:
    """一次装载的声明、物理绑定、静态依赖摘要及导入目录。"""

    declaration: NodePackService
    resources: tuple[str, ...]
    digests: dict[str, str]
    paths: list[str]


def plan(root: Path, pack_id: str, service_id: str, config: dict) -> Plan:
    """只从已校验的活动快照读取服务和静态闭包，不执行包代码。"""
    pointer = Pointer.read(root)
    if pointer is None:
        raise ResourceConflictError("尚未启用后台服务包")
    snapshot = pointer.load(root)
    loader = LocalNodePackLoader(root)
    loader.load_snapshot(snapshot)
    manifests = {item.node_pack_id: item for item in loader.get_node_pack_manifests()}
    digests = {}
    paths = []
    pending = [pack_id]
    while pending:
        key = pending.pop()
        if key in digests:
            continue
        if key not in loader.runtime_digests or key not in manifests:
            raise ResourceConflictError("服务包或其依赖未生效")
        artifact = snapshot.packages[key].runtime
        digests[key] = artifact.digest
        paths.append(str(artifact.directory(root, "backend")))
        pending.extend(artifact.dependencies)
    for item in manifests[pack_id].services:
        if item.service_id == service_id:
            if item.entrypoint.partition(":")[0].split(".")[1] != snapshot.packages[pack_id].runtime.module:
                raise ResourceConflictError("服务入口不属于当前包")
            try:
                if not Draft202012Validator(item.config_schema).is_valid(config):
                    raise ValueError
                resources = resolve_resources(item.resources, config)
            except Exception as exc:
                raise InvalidRequestError("服务配置或资源绑定无效") from exc
            return Plan(item, resources, digests, paths)
    raise InvalidRequestError("生效后端没有声明该服务")
