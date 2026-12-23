"""迁移前生成新版节点的工作流候选，禁止改写现有草稿或历史快照。"""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass

from jsonschema import Draft202012Validator, ValidationError

# 已核对各执行器都按 parameters.get 读取这些字段，显式 null 与缺省语义相同。
_OPTIONAL_CORE_FIELDS = {
    "core.io.image-load-local": ("local_path",),
    "custom.amvar.ui.value-preview": ("path",),
    "core.logic.value-to-image-refs": ("path",),
    "core.logic.value-to-image-ref": ("path",),
    "core.logic.value-to-circles": ("path",),
    "core.vision.roi-grid-create": ("display_name_prefix",),
    "core.vision.roi-from-rotated-rect": (
        "selected_contour_index",
        "selected_rect_index",
    ),
}


@dataclass(frozen=True)
class WorkflowCandidate:
    """文档副本及移除的无效空字段，后者仅记录节点和字段名。"""

    document: dict
    removed: tuple[tuple[str, str], ...]


def prepare_workflow_candidate(
    document: dict,
    schemas: Mapping[str, dict],
    *,
    validators: dict[str, Draft202012Validator] | None = None,
) -> WorkflowCandidate:
    """用目标节点目录检查所有自定义节点。仅清除违反 schema 的顶层可选空值。

    document 为单份草稿或所选发布版本的模板。schemas 以节点类型为键。
    validators 仅供一次不可变目录盘点复用，不在不同代次之间共享。
    缺少声明、必填项异常和非空错误都中止，不生成可提交结果。
    """
    target = deepcopy(document)
    removed = []
    if validators is None:
        validators = {}
    if not isinstance(target, dict) or not isinstance(target.get("nodes"), list):
        raise TypeError("模板缺少节点列表")
    for node in target["nodes"]:
        if not isinstance(node, dict) or not isinstance(node.get("node_type_id"), str):
            raise TypeError("模板节点缺少类型")
        key = node["node_type_id"]
        if not key.startswith("custom."):
            params = node.get("parameters", {})
            schema = schemas.get(key, {})
            for name in _OPTIONAL_CORE_FIELDS.get(key, ()):
                field = schema.get("properties", {}).get(name)
                if (
                    isinstance(params, dict)
                    and name in params
                    and params[name] is None
                    and name not in schema.get("required", ())
                    and field
                    and not Draft202012Validator(field).is_valid(None)
                ):
                    del params[name]
                    removed.append((node["node_id"], name))
            continue
        if key not in schemas:
            raise ValueError(f"缺少目标节点 {key}")
        schema = schemas[key]
        if key not in validators or validators[key].schema is not schema:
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
        try:
            validator.validate(params)
        except ValidationError as error:
            error.path.appendleft(node["node_id"])
            raise
    return WorkflowCandidate(target, tuple(removed))


def validate_static_parameters(template, definitions) -> None:
    """按节点定义 definitions 校验 template。已连线参数与动态 request 由执行器合并。"""
    index = {item.node_type_id: item for item in definitions}
    connections = {
        (i.target_node_id, i.target_port)
        for i in (*template.edges, *template.template_inputs)
    }
    requests = {
        item.target_node_id
        for item in (*template.edges, *template.template_inputs)
        if item.target_port == "request"
    }
    for node in template.nodes:
        definition = index[node.node_type_id]
        schema = definition.parameter_schema
        bound = {
            binding.parameter_name
            for binding in definition.parameter_input_bindings
            if (node.node_id, binding.input_port_name) in connections
        }
        if bound and "required" in schema:
            schema = {
                **schema,
                "required": [name for name in schema["required"] if name not in bound],
            }
        if node.node_id in requests and node.node_type_id.startswith(
            ("custom.amvar.system.", "core.model.")
        ):
            schema = {**schema, "required": []}
            if node.node_type_id == "custom.amvar.system.model-deployment.create":
                # model_version_id 与 model_build_id 可以在请求中二选一。
                schema.pop("anyOf", None)
        try:
            Draft202012Validator(schema).validate(node.parameters)
        except ValidationError as error:
            error.path.appendleft(node.node_id)
            raise
