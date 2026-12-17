"""异常检测 DeploymentInstance 服务（支持继承或覆写部署级阈值快照）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from backend.service.application.deployments.deployment_instance_service import (
    DeploymentInstanceView as AnomalyDeploymentInstanceView,
)
from backend.service.application.deployments.deployment_instance_service import (
    SqlAlchemyDeploymentInstanceService,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
    require_supported_platform_model_type,
)
from backend.service.application.runtime.targets.anomaly import (
    SqlAlchemyAnomalyRuntimeTargetResolver,
)
from backend.service.application.runtime.targets.runtime_target import (
    RuntimeTargetResolveRequest,
    RuntimeTargetSnapshot,
)
from backend.service.domain.deployments.deployment_runtime_configuration import (
    DeploymentRuntimeConfiguration,
)
from backend.service.domain.models.model_task_types import ANOMALY_TASK_TYPE


@dataclass(frozen=True)
class AnomalyDeploymentInstanceCreateRequest:
    """描述一次异常检测 DeploymentInstance 创建请求（支持可选部署阈值覆写）。"""

    project_id: str
    model_type: str
    model_version_id: str | None = None
    model_build_id: str | None = None
    runtime_profile_id: str | None = None
    runtime_backend: str | None = None
    device_name: str | None = None
    runtime_precision: str | None = None
    runtime_configuration: DeploymentRuntimeConfiguration | None = None
    display_name: str = ""
    metadata: dict[str, object] = field(default_factory=dict)
    anomaly_thresholds_override: dict[str, float] | None = None


def _normalize_thresholds_override(
    raw: object,
) -> dict[str, float] | None:
    """严格校验可选部署级异常阈值覆写字典。"""

    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise InvalidRequestError("anomaly_thresholds_override 必须是 JSON 对象")
    allowed_keys = {"image_threshold", "pixel_threshold"}
    unknown = set(raw.keys()) - allowed_keys
    if unknown:
        raise InvalidRequestError(
            f"anomaly_thresholds_override 包含未知字段: {sorted(unknown)}"
        )
    normalized: dict[str, float] = {}
    for key in ("image_threshold", "pixel_threshold"):
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        if isinstance(val, bool) or not isinstance(val, int | float):
            raise InvalidRequestError(f"anomaly_thresholds_override.{key} 必须是数值")
        fval = float(val)
        if not (0.0 <= fval <= 1.0):
            raise InvalidRequestError(f"anomaly_thresholds_override.{key} 必须位于 [0.0, 1.0]")
        normalized[key] = fval
    return normalized or None


class SqlAlchemyAnomalyDeploymentService(SqlAlchemyDeploymentInstanceService):
    """管理异常检测部署实例生命周期，并将继承或覆写的阈值锁定至部署快照。"""

    def create_deployment_instance(
        self,
        request: AnomalyDeploymentInstanceCreateRequest,
        *,
        created_by: str | None,
    ) -> AnomalyDeploymentInstanceView:
        """创建异常检测部署实例并锁定生效阈值。"""

        override = _normalize_thresholds_override(
            request.anomaly_thresholds_override
            if request.anomaly_thresholds_override is not None
            else request.metadata.get("anomaly_thresholds_override")
        )
        enriched_metadata = dict(request.metadata)
        if override is not None:
            enriched_metadata["anomaly_thresholds_override"] = dict(override)
        normalized_request = replace(
            request,
            metadata=enriched_metadata,
            anomaly_thresholds_override=override,
        )
        return super().create_deployment_instance(normalized_request, created_by=created_by)

    def list_deployment_instances(
        self,
        *,
        project_id: str,
        model_type: str | None = None,
        model_version_id: str | None = None,
        model_build_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> tuple[AnomalyDeploymentInstanceView, ...]:
        """按项目与可选模型分类列出异常检测部署实例。"""

        views = super().list_deployment_instances(
            project_id=project_id,
            model_version_id=model_version_id,
            model_build_id=model_build_id,
            status=status,
            limit=limit,
        )
        views = tuple(item for item in views if item.task_type == ANOMALY_TASK_TYPE)
        normalized_model_type = normalize_optional_platform_model_type(model_type)
        if normalized_model_type is None:
            return views
        matched: list[AnomalyDeploymentInstanceView] = []
        for item in views:
            runtime_target = self.resolve_inference_target(item.deployment_instance_id)
            if runtime_target.model_type == normalized_model_type:
                matched.append(item)
        return tuple(matched[:limit])

    def _resolve_create_target(
        self,
        request: AnomalyDeploymentInstanceCreateRequest,
    ) -> RuntimeTargetSnapshot:
        """解析异常模型运行时快照，并把继承或覆写的阈值固化进 ``model_config``。"""

        normalized_model_type = require_supported_platform_model_type(
            task_type=ANOMALY_TASK_TYPE,
            model_type=request.model_type,
            unsupported_message="当前 anomaly deployment 不支持指定模型分类",
        )
        runtime_target = SqlAlchemyAnomalyRuntimeTargetResolver(
            session_factory=self.session_factory,
            dataset_storage=self.dataset_storage,
            model_type=normalized_model_type,
        ).resolve_target(
            RuntimeTargetResolveRequest(
                project_id=request.project_id,
                model_version_id=request.model_version_id,
                model_build_id=request.model_build_id,
                runtime_profile_id=request.runtime_profile_id,
                runtime_backend=request.runtime_backend,
                device_name=request.device_name,
                runtime_precision=request.runtime_precision,
            )
        )
        if runtime_target.model_type != normalized_model_type:
            raise InvalidRequestError(
                "请求中的 model_type 与来源模型记录不匹配",
                details={
                    "requested_model_type": normalized_model_type,
                    "resolved_model_type": runtime_target.model_type,
                },
            )

        override = _normalize_thresholds_override(request.anomaly_thresholds_override)
        next_cfg = dict(runtime_target.model_config)
        base_thresholds = (
            dict(next_cfg.get("anomaly_thresholds"))
            if isinstance(next_cfg.get("anomaly_thresholds"), dict)
            else {"image_threshold": 0.5, "pixel_threshold": 0.5}
        )
        if override is not None:
            next_cfg["anomaly_thresholds_override"] = dict(override)
            effective_thresholds = {
                "image_threshold": override.get(
                    "image_threshold", float(base_thresholds.get("image_threshold", 0.5))
                ),
                "pixel_threshold": override.get(
                    "pixel_threshold", float(base_thresholds.get("pixel_threshold", 0.5))
                ),
                "updated_from": "deployment_override",
            }
            next_cfg["anomaly_thresholds"] = effective_thresholds
        return replace(runtime_target, model_config=next_cfg)

    @staticmethod
    def _build_view(
        deployment_instance,
        runtime_target: RuntimeTargetSnapshot,
        *,
        model_display_name: str | None = None,
        model_version_number: int | None = None,
    ) -> AnomalyDeploymentInstanceView:
        """构建异常检测部署公开视图，将锁定阈值摘要透传至公开 metadata。"""

        view = SqlAlchemyDeploymentInstanceService._build_view(
            deployment_instance,
            runtime_target,
            model_display_name=model_display_name,
            model_version_number=model_version_number,
        )
        model_cfg = dict(runtime_target.model_config or {})
        thresholds = (
            model_cfg.get("anomaly_thresholds")
            if isinstance(model_cfg.get("anomaly_thresholds"), dict)
            else {}
        )
        override = (
            model_cfg.get("anomaly_thresholds_override")
            if isinstance(model_cfg.get("anomaly_thresholds_override"), dict)
            else None
        )
        enriched_meta = dict(view.metadata)
        enriched_meta["anomaly_thresholds_summary"] = {
            "decision_threshold": (
                float(thresholds["image_threshold"])
                if thresholds.get("image_threshold") is not None
                else None
            ),
            "pixel_threshold": (
                float(thresholds["pixel_threshold"])
                if thresholds.get("pixel_threshold") is not None
                else None
            ),
            "threshold_override_active": bool(override),
        }
        return replace(view, metadata=enriched_meta)
