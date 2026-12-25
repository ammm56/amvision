"""受管节点包执行身份。只在发布、启动和预览边界核对，不进入逐帧调用。"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from backend.nodes.node_pack_leases import pack_usage
from backend.nodes.node_pack_snapshot import Pointer, fingerprint
from backend.service.application.errors import (
    ResourceConflictError,
    ServiceConfigurationError,
)


def _mismatch(pack_ids, *, differences: list | None = None) -> ResourceConflictError:
    """保留历史发布和绑定，显式阻止选版、启动及恢复重试。"""
    return ResourceConflictError(
        "工作流依赖的节点包已改变或未启用，请复核并重新发布，或恢复原版本",
        details={
            "requires_republish": True,
            "reason": "node_pack_execution_mismatch",
            "node_pack_ids": sorted(pack_ids),
            "differences": differences or [],
        },
    )


def execution_lock(snapshot, digests, type_ids: set[str], *, scan: dict | None = None) -> dict | None:
    """固定节点、包代码、传递依赖及宿主能力。scan 仅限同一次盘点复用。"""
    if digests is None:
        return None
    definitions = {item.node_type_id: item for item in snapshot.node_definitions}
    missing = type_ids.difference(definitions)
    if missing:
        raise ResourceConflictError(
            "工作流引用的节点不可用，请检查节点包并重新复核",
            details={"requires_republish": True, "node_type_ids": sorted(missing)},
        )
    nodes = {key: definitions[key] for key in sorted(type_ids) if definitions[key].node_pack_id}
    if not nodes:
        return None

    from backend.nodes.node_sdk_validation import dependency_identity

    index = {item.node_pack_id: item for item in snapshot.node_pack_manifests}
    pending = {node.node_pack_id for node in nodes.values()}
    packages = {}
    if scan is None:
        scan = {}
    while pending:
        key = pending.pop()
        if key in packages:
            continue
        manifest = index.get(key)
        if manifest is None or key not in digests:
            raise _mismatch({key})
        dependencies = {}
        for dependency in manifest.dependencies:
            target = index.get(dependency.node_pack_id)
            if target is None or not dependency.matches_version(target.version):
                raise _mismatch({key, dependency.node_pack_id})
            pending.add(dependency.node_pack_id)
            dependencies[dependency.node_pack_id] = target.version
        try:
            environment = fingerprint(dependency_identity(manifest, scan=scan))
        except (ImportError, ValueError, OSError) as exc:
            raise _mismatch({key}) from exc
        packages[key] = {
            "version": manifest.version,
            "content_sha256": digests[key],
            "dependencies": dependencies,
            "environment_sha256": environment,
        }
    return {
        "format_id": "amvision.node-pack-execution.v1",
        "packages": {key: packages[key] for key in sorted(packages)},
        "nodes": {
            key: {"pack": node.node_pack_id, "sha256": fingerprint(node.model_dump(mode="json"))}
            for key, node in nodes.items()
        },
    }


def verify_lock(
    dependencies: dict, snapshot, digests, type_ids: set[str], *, scan: dict | None = None,
) -> None:
    """按当前目录核对发布执行锁。scan 仅限同一次盘点复用。"""
    previous = dependencies.get("execution_lock")
    if digests is None and previous is None:
        return
    if previous is not None:
        locked_digests(dependencies)
    current = execution_lock(snapshot, digests, type_ids, scan=scan)
    if current == previous and (current is not None or not dependencies.get("node_packs")):
        return
    frozen = (previous or {}).get("packages", {})
    active = (current or {}).get("packages", {})
    differences = []
    for key in sorted(set(frozen) | set(active)):
        expected, actual = frozen.get(key, {}), active.get(key, {})
        if actual == expected:
            continue
        differences.append({
            "node_pack_id": key,
            "expected_version": expected.get("version"),
            "current_version": actual.get("version"),
            "changed_fields": [
                field for field in ("content_sha256", "version", "dependencies", "environment_sha256")
                if expected.get(field) != actual.get(field)
            ],
        })
    affected = set(frozen) | set(active)
    if not affected:
        affected.update(
            item["node_pack_id"] for item in dependencies.get("node_packs", [])
            if isinstance(item, dict) and isinstance(item.get("node_pack_id"), str)
        )
    raise _mismatch(affected, differences=differences)


def locked_digests(dependencies: dict) -> dict[str, str]:
    """提取冻结的依赖集合，结构不可识别时禁止按空集合继续。"""
    if not isinstance(dependencies, dict):
        raise _mismatch(set())
    locked = dependencies.get("execution_lock")
    if locked is None and not dependencies.get("node_packs"):
        return {}
    if not isinstance(locked, dict) or locked.get("format_id") != "amvision.node-pack-execution.v1":
        raise _mismatch(set())
    packages = locked.get("packages")
    if not isinstance(packages, dict) or not packages:
        raise _mismatch(set())
    result = {}
    for key, entry in packages.items():
        digest = entry.get("content_sha256") if isinstance(entry, dict) else None
        if not isinstance(key, str) or not key or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise _mismatch(set())
        result[key] = digest
    # 预览只传执行锁。即使没有发布清单，也不能按残缺的传递依赖集合取锁。
    for key, entry in packages.items():
        required = entry.get("dependencies")
        if not isinstance(required, dict) or not isinstance(entry.get("version"), str):
            raise _mismatch({key})
        for target, version in required.items():
            if target not in packages or packages[target].get("version") != version:
                raise _mismatch({key, target})
    nodes = locked.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        raise _mismatch(set(packages))
    for node in nodes.values():
        owner = node.get("pack") if isinstance(node, dict) else None
        if not isinstance(owner, str) or owner not in packages:
            raise _mismatch(set(packages))
    if "node_packs" in dependencies:
        declared = dependencies["node_packs"]
        if not isinstance(declared, list):
            raise _mismatch(set(packages))
        versions = {
            item["node_pack_id"]: item.get("version")
            for item in declared
            if isinstance(item, dict) and isinstance(item.get("node_pack_id"), str)
        }
        if len(versions) != len(declared) or versions != {
            key: entry["version"] for key, entry in packages.items()
        }:
            raise _mismatch(set(versions) | set(packages))
    return result


def locked_package_closure(dependencies: dict, root_pack_id: str) -> dict[str, str]:
    """从发布执行锁提取指定节点包及其全部传递依赖的摘要闭包，复用唯一依赖真源。"""
    all_digests = locked_digests(dependencies)
    locked = dependencies.get("execution_lock") if isinstance(dependencies, dict) else None
    packages = locked.get("packages") if isinstance(locked, dict) else None
    if not isinstance(packages, dict) or root_pack_id not in packages or root_pack_id not in all_digests:
        raise _mismatch({root_pack_id})
    closure: dict[str, str] = {}
    pending = [root_pack_id]
    while pending:
        current = pending.pop()
        if current in closure:
            continue
        entry = packages.get(current)
        digest = all_digests.get(current)
        if not isinstance(entry, dict) or digest is None:
            raise _mismatch({root_pack_id, current})
        closure[current] = digest
        raw_deps = entry.get("dependencies")
        if isinstance(raw_deps, dict):
            for dep_id in raw_deps:
                if dep_id not in closure:
                    pending.append(dep_id)
    return {key: closure[key] for key in sorted(closure)}


def require_selected(root: Path, expected: dict[str, str]) -> None:
    """锁定后检查是否在等待期间切版。无关包和整机代次变化不影响执行。"""
    if not expected:
        return
    pointer = Pointer.read(root)
    if pointer is None:
        raise ServiceConfigurationError("无法确认节点包的生效组合")
    current = pointer.load(root).digests()
    changed = {key for key, digest in expected.items() if current.get(key) != digest}
    if changed:
        raise _mismatch(changed)


@contextmanager
def publication_usage(root: Path, dependencies: dict) -> Iterator[dict[str, str]]:
    """父进程覆盖启动至回收，子进程另持同一组共享锁以防父进程失联。"""
    expected = locked_digests(dependencies)
    with pack_usage(root, expected):
        require_selected(root, expected)
        yield expected


def hold_runtime_packages(settings, storage, runtime, cleanup):
    """在创建进程前按冻结发布取得使用权，失败由创建方的 ExitStack 回收。"""
    root = getattr(getattr(settings, "custom_nodes", None), "installation_root", None)
    if root is None:
        return
    key = runtime.metadata.get("dependency_manifest_object_key")
    if key:
        dependencies = storage.read_json(key)
        cleanup.enter_context(publication_usage(Path(root), dependencies))
