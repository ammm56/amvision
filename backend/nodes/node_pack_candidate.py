"""限时执行候选注册。仅子进程创建可导入扩展的注册器。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from backend.nodes.node_pack_snapshot import Snapshot
from backend.service.application.errors import InvalidRequestError

_REGISTERED = 73


def _registration_snapshot(state: Snapshot, affected: set[str]) -> Snapshot:
    """只向注册子进程交付受影响包及其传递依赖，整机目录冲突仍由安装计划检查。"""
    selected = set()
    pending = list(affected)
    while pending:
        key = pending.pop()
        if key in selected:
            continue
        package = state.packages.get(key)
        if package is None or package.runtime is None:
            raise InvalidRequestError("注册候选缺少启用的节点包", details={"node_pack_id": key})
        selected.add(key)
        pending.extend(package.runtime.dependencies)
    return Snapshot(
        generation=state.generation,
        packages={key: pack for key, pack in state.packages.items() if key in selected},
    )


def validate_candidate(root: Path, state: Snapshot, overrides: dict[str, Path], affected: set[str]) -> None:
    """用宿主解释器启动独立进程，不继承 PYTHONPATH、用户包及交互输入。"""
    candidate = _registration_snapshot(state, affected)
    request = {
        "root": str(root),
        "snapshot": candidate.model_dump(),
        "overrides": {key: str(value) for key, value in overrides.items() if key in candidate.packages},
        "affected": sorted(affected),
    }
    command = [
        sys.executable, "-I", "-B", "-c",
        (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from backend.nodes.node_pack_candidate import register; "
            f"register(); sys.exit({_REGISTERED})"
        ),
        str(Path(__file__).resolve().parents[2]),
    ]
    try:
        result = subprocess.run(
            command, check=False, cwd=root, input=json.dumps(request).encode(), timeout=60,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if k.upper() in {
                "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LANG",
            }},
        )
    except subprocess.TimeoutExpired as exc:
        raise InvalidRequestError("节点包注册验证超时", details={"reason": "registration_timeout"}) from exc
    # 仅完整返回的注册器给出约定退出码，包代码中的提前 exit(0) 也应判为失败。
    if result.returncode != _REGISTERED:
        raise InvalidRequestError("节点包注册失败", details={"reason": "registration_failed"})


def register() -> None:
    """只验证受影响节点和依赖，不执行生产任务或启动服务。"""
    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from backend.nodes.node_catalog_registry import NodeCatalogRegistry
    from backend.service.application.workflows.runtime_registry_loader import (
        WorkflowNodeRuntimeRegistryLoader,
    )

    data = json.load(sys.stdin.buffer)
    state = Snapshot.model_validate(data["snapshot"])
    loader = LocalNodePackLoader(Path(data["root"]))
    loader.load_snapshot(state, {key: Path(path) for key, path in data["overrides"].items()})
    affected = set(data["affected"])
    if affected.intersection(loader.load_errors):
        raise ValueError("候选目录无效")
    runtime = WorkflowNodeRuntimeRegistryLoader(
        node_pack_loader=loader,
        node_catalog_registry=NodeCatalogRegistry(node_pack_loader=loader),
        required_node_type_ids={
            node.node_type_id for node in loader.get_workflow_node_definitions()
            if node.node_pack_id in affected
        },
    )
    runtime.refresh()
