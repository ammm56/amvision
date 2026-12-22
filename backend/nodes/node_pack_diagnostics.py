"""从准入时的同一份快照解释节点包失败原因，不再访问宿主文件或导入候选代码。"""

from __future__ import annotations

from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.nodes.node_pack_snapshot import Snapshot


def _host_issue(item: dict) -> dict:
    """把兼容性字段转换为工作台可区分的环境、分发或版本错误。"""
    if "code" in item:
        return item
    field = item["field"]
    code = "host_version"
    if field == "pythonDistributions":
        code = "python_missing" if item["actual"] is None else "python_version"
    required = item["required"]
    return {
        "code": code, "dependency": item.get("distribution", field),
        "required": ", ".join(required) if isinstance(required, list) else required,
        "actual": item["actual"],
    }


def explain_failures(
    snapshot: Snapshot, manifests: dict[str, NodePackManifest], diagnostics: dict[str, list[dict]],
    errors: dict[str, str],
) -> dict[str, list[dict]]:
    """只解释失败包。按候选选版区分缺包、未启用、版本不符和上游自身失败。"""
    result = {}
    for key in sorted(errors):
        manifest = manifests.get(key)
        causes = [_host_issue(item) for item in diagnostics.get(key, ())]
        if manifest is None:
            causes.append({"code": "backend_integrity"})
        else:
            for dep in manifest.dependencies:
                target = dep.node_pack_id
                pack = snapshot.packages.get(target)
                version = pack.backend.version if pack else None
                if version is None:
                    code = "pack_missing"
                elif not dep.matches_version(version):
                    code = "pack_version"
                elif not pack.backend.enabled:
                    code = "pack_disabled"
                elif target in errors:
                    code = "pack_unavailable"
                else:
                    continue
                causes.append({
                    "code": code, "dependency": target,
                    "required": dep.version_range, "actual": version,
                })
        if not causes:
            causes.append({"code": "backend_catalog"})
        result[key] = [
            {"node_pack_id": key, "version": snapshot.packages[key].backend.version, **cause}
            for cause in causes
        ]
    _mark_cycles(result)
    return result


def _mark_cycles(issues: dict[str, list[dict]]) -> None:
    """仅标记指回当前访问路径的边，避免将共享依赖误报为环或递归遍历深链。"""
    visited = set()
    path = set()
    for root, causes in issues.items():
        if root in visited:
            continue
        pending = [(root, iter(causes))]
        while pending:
            key, edges = pending[-1]
            visited.add(key)
            path.add(key)
            edge = next(edges, None)
            if edge is None:
                pending.pop()
                path.remove(key)
            elif edge["code"] == "pack_unavailable":
                target = edge["dependency"]
                if target in path:
                    edge["code"] = "pack_cycle"
                elif target not in visited:
                    pending.append((target, iter(issues[target])))


def related_issues(diagnostics: dict[str, list[dict]], roots: set[str], *, blocking: bool) -> list[dict]:
    """沿不可用的提供方追溯到根因，每个相关包只列一次，忽略无关包的历史故障。"""
    pending = sorted(roots.intersection(diagnostics), reverse=True)
    seen = set()
    result = []
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        for item in diagnostics[key]:
            result.append({**item, "blocking": blocking})
            if item["code"] in {"pack_unavailable", "pack_cycle"}:
                pending.append(item["dependency"])
    return result
