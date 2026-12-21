"""迁移前生成新版节点的工作流候选，禁止改写现有草稿或历史快照。"""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass

from jsonschema import Draft202012Validator


@dataclass(frozen=True)
class WorkflowCandidate:
    """文档副本及移除的无效空字段，后者仅记录节点和字段名。"""

    document: dict
    removed: tuple[tuple[str, str], ...]


def prepare_workflow_candidate(
    document: dict, schemas: Mapping[str, dict]
) -> WorkflowCandidate:
    """用目标节点目录检查所有自定义节点。仅清除违反 schema 的顶层可选空值。

    document 为单份草稿或所选发布版本的模板。schemas 以节点类型为键。
    缺少声明、必填项异常和非空错误都中止，不生成可提交结果。
    """
    target = deepcopy(document)
    removed = []
    validators = {}
    for node in target["nodes"]:
        key = node["node_type_id"]
        if not key.startswith("custom."):
            continue
        if key not in schemas:
            raise ValueError(f"缺少目标节点 {key}")
        schema = schemas[key]
        if key not in validators:
            Draft202012Validator.check_schema(schema)
            validators[key] = Draft202012Validator(schema)
        validator = validators[key]
        params = node.get("parameters", {})
        optional = set(schema.get("properties", {})).difference(
            schema.get("required", ())
        )
        for error in list(validator.iter_errors(params)):
            if len(error.path) != 1 or error.path[0] not in optional:
                continue
            name = error.path[0]
            if name in params and (params[name] is None or params[name] == ""):
                del params[name]
                removed.append((node["node_id"], name))
        validator.validate(params)
    return WorkflowCandidate(target, tuple(removed))
