"""从工作流中提取计量引用。未配置资源的执行组不加载计量 SDK 和存储服务。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.service.application.errors import InvalidRequestError

if TYPE_CHECKING:
    from amvar_node_sdk.cloud.contracts.metrology import ResourceReference

MEASUREMENT_FIELDS = {
    "custom.connector.measure": ("calibration_resource", "planar-calibration"),
    "custom.opencv.rigid-locate": ("template_resource", "localization-template"),
}


def collect_measurement_references(template) -> tuple[ResourceReference, ...]:
    """只读取显式资源参数；旧图无引用时不访问存储。"""
    references = {}
    for node in template.nodes:
        if node.node_type_id in {
            "custom.metrology3d.read-cloud",
            "custom.metrology3d.export-cloud",
            "custom.metrology3d.save-cloud",
        }:
            field = (
                "target"
                if node.node_type_id == "custom.metrology3d.save-cloud"
                else "source"
            )
            value = node.parameters.get(field)
            if isinstance(value, dict) and value.get("kind") in (
                "asset",
                "new-version",
            ):
                try:
                    from amvar_node_sdk.cloud.contracts.metrology import ResourceReference

                    reference = ResourceReference.model_validate(value.get("reference"))
                    if reference.kind != "point-cloud":
                        raise ValueError("三维节点必须引用 point-cloud")
                except ValueError as exc:
                    raise InvalidRequestError(
                        str(exc), details={"node_id": node.node_id, "field": field}
                    ) from exc
                references[reference.model_dump_json()] = reference
        if node.node_type_id in MEASUREMENT_FIELDS:
            field, kind = MEASUREMENT_FIELDS[node.node_type_id]
            value = node.parameters.get(field)
            if value is None:
                continue
            try:
                from amvar_node_sdk.cloud.contracts.metrology import ResourceReference

                reference = ResourceReference.model_validate(value)
                if reference.kind != kind:
                    raise ValueError("计量资源参数类型不匹配")
            except ValueError as exc:
                raise InvalidRequestError(
                    str(exc), details={"node_id": node.node_id, "field": field}
                ) from exc
            references[reference.model_dump_json()] = reference
    if len(references) > 64:
        raise InvalidRequestError("单个 Workflow 最多引用 64 个计量资源版本")
    return tuple(references.values())
