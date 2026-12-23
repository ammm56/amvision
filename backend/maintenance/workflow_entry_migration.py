"""离线转换旧工作流应用包。只在此处读取按名称绑定的 v1 快照。"""

from __future__ import annotations

import argparse
from pathlib import Path

from backend.contracts.workflows.app_package import AppPackage
from backend.contracts.workflows.entries import ENTRY_PREFIX, ROUTES, graph_entries
from backend.contracts.workflows.workflow_graph import WorkflowGraphTemplate
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.app_package_archive import (
    MAX_BYTES, encode, pack, read_members, unpack,
)
from backend.service.application.workflows.entry_contracts import build_routes

LEGACY = "amvision.workflow-app-package.v1"


def convert_template(document: dict) -> WorkflowGraphTemplate:
    """将保留在旧文件中的入口名转换为显示属性。节点 ID、端口和禁用标记保持不变。"""
    for node in document["template"]["nodes"]:
        if not node["node_type_id"].startswith(ENTRY_PREFIX):
            continue
        params = node.setdefault("parameters", {})
        if any(k in params for k in ("group_id", "allow_when_degraded", "protocol")):
            raise InvalidRequestError("旧应用包混入了新版入口策略")
        if node["node_type_id"] == "core.event.trigger":
            name = params.pop("source_name", None)
            if not isinstance(name, str) or not name.strip():
                raise InvalidRequestError(f"原触发节点 {node['node_id']} 名称为空")
            params["display_name"] = name.strip()
        params["group_id"] = "default"
        if node["node_type_id"] not in ("core.event.start", "core.event.stop"):
            params["allow_when_degraded"] = False
    if "execution_groups" in document["template"].get("metadata", {}):
        raise InvalidRequestError("旧应用包中出现了执行组声明")
    graph = WorkflowGraphTemplate.model_validate(document["template"])
    names = [entry.display_name for entry in graph_entries(graph) if entry.kind == "trigger"]
    if len(names) != len(set(names)):
        raise InvalidRequestError(f"图 {graph.display_name} 中的触发入口同名，不能确定目标")
    return graph


def convert_version(version: dict, definitions: dict) -> dict[str, str] | None:
    """用原版本的端口和图核对映射，禁止根据新草稿推断。"""
    template = convert_template(version["document"])
    contract = version["contract"]
    routes = contract.pop("entry_routes_v1", None)
    if ROUTES in contract:
        raise InvalidRequestError("应用包中的入口契约版本不一致")
    if not any(n.node_type_id.startswith(ENTRY_PREFIX) for n in template.nodes):
        if routes is not None:
            raise InvalidRequestError("普通图包含不一致的入口声明")
        return None
    new = build_routes(template, definitions, contract["inputs"], contract["outputs"])
    if not new or not isinstance(routes, list) or len(routes) != len(new):
        raise InvalidRequestError(f"发布版本 {version['key']} 缺少可用入口或原始契约")
    by_id = {item["node_id"]: item for item in routes}
    bindings = {}
    for row, entry in zip(new, graph_entries(template), strict=True):
        original = by_id.get(row["entry_id"])
        key = entry.key
        if entry.kind == "trigger":
            key = "trigger:" + entry.display_name
            bindings[entry.display_name] = entry.node_id
        if not original or original["key"] != key or any(
            sorted(row[k]) != sorted(original[k]) for k in ("inputs", "outputs")
        ):
            raise InvalidRequestError(f"原入口 {entry.node_id} 名称或输入输出与发布图不一致")
    contract[ROUTES] = new
    return bindings


def convert_package(content: bytes, registry) -> tuple[bytes, list[dict]]:
    """预检、构建和回读目标包。全过程不写入项目，不启动实例和监听。"""
    data = read_members(content, LEGACY)
    definitions = {n.node_type_id: n for n in registry.get_workflow_node_definitions()}
    try:
        convert_template(data["application"])
        versions = {v["key"]: convert_version(v, definitions) for v in data["versions"]}
        targets = {r["key"]: versions[r["version"]] for r in data["runtimes"]}
        report = []
        for trigger in data["triggers"]:
            names = targets[trigger["runtime"]]
            if "entry_id" in trigger:
                raise InvalidRequestError("旧包包含新版触发字段")
            name = trigger["display_name"].strip()
            if names is not None and name not in names:
                raise InvalidRequestError(f"触发 {trigger['key']} 在对应发布版本中没有唯一匹配的启用入口")
            trigger["entry_id"] = names[name] if names is not None else None
            report.append({k: trigger[k] for k in ("key", "runtime", "entry_id")})
        package = AppPackage.model_validate_json(encode(data))
        converted = pack(package)
        if unpack(converted) != package:
            raise InvalidRequestError("新应用包回读不一致")
        return converted, report
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as exc:
        raise InvalidRequestError(f"旧包缺少节点定义、引用或配置错误 {exc}") from exc


def main(argv=None):
    """默认只报告转换结果。显式指定新文件才落盘，拒绝覆盖源包或现有目标文件。"""
    from backend.nodes.local_node_pack_loader import LocalNodePackLoader
    from backend.nodes.node_catalog_registry import NodeCatalogRegistry

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--node-root", type=Path)
    args = parser.parse_args(argv)
    if args.source.stat().st_size > MAX_BYTES:
        parser.error("源包超过容量限制")
    loader = LocalNodePackLoader(args.node_root) if args.node_root else None
    if loader:
        loader.refresh()
    target, report = convert_package(args.source.read_bytes(), NodeCatalogRegistry(node_pack_loader=loader))
    for binding in report:
        print(binding["runtime"], binding["key"], binding["entry_id"] or "整图")
    print("预检通过，触发数", len(report))
    if args.output:
        with args.output.open("xb") as output:
            output.write(target)


if __name__ == "__main__":
    main()
