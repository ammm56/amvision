"""anomaly deployment response builder。"""

from __future__ import annotations

from backend.service.api.rest.v1.routes.anomaly_deployments.schemas import (
    AnomalyDeploymentInstanceResponse,
)
from backend.service.api.rest.v1.routes.model_input_schemas import SpatialSizeResponse
from backend.service.api.rest.v1.routes.task_deployments.runtime_configuration_schemas import (
    DeploymentRuntimeConfigurationBody,
)
from backend.service.application.deployments.anomaly_deployment_service import (
    AnomalyDeploymentInstanceView,
)


def build_anomaly_deployment_instance_response(
    instance: AnomalyDeploymentInstanceView,
) -> AnomalyDeploymentInstanceResponse:
    """把 anomaly DeploymentInstance view 转成公开 API response。"""

    meta = dict(instance.metadata)
    summary = meta.get("anomaly_thresholds_summary")
    if isinstance(summary, dict):
        decision_thr = (
            float(summary["decision_threshold"])
            if summary.get("decision_threshold") is not None
            else None
        )
        pixel_thr = (
            float(summary["pixel_threshold"])
            if summary.get("pixel_threshold") is not None
            else None
        )
        override_active = bool(summary.get("threshold_override_active", False))
    else:
        snap = meta.get("runtime_target_snapshot")
        model_cfg = snap.get("model_config") if isinstance(snap, dict) else {}
        thresholds = model_cfg.get("anomaly_thresholds") if isinstance(model_cfg, dict) else {}
        override = (
            model_cfg.get("anomaly_thresholds_override")
            if isinstance(model_cfg, dict)
            else None
        )
        decision_thr = (
            float(thresholds["image_threshold"])
            if isinstance(thresholds, dict) and thresholds.get("image_threshold") is not None
            else None
        )
        pixel_thr = (
            float(thresholds["pixel_threshold"])
            if isinstance(thresholds, dict) and thresholds.get("pixel_threshold") is not None
            else None
        )
        override_active = bool(isinstance(override, dict) and override)

    return AnomalyDeploymentInstanceResponse(
        deployment_instance_id=instance.deployment_instance_id,
        project_id=instance.project_id,
        model_id=instance.model_id,
        model_version_id=instance.model_version_id,
        model_build_id=instance.model_build_id,
        model_name=instance.model_name,
        model_display_name=instance.model_display_name,
        model_version_number=instance.model_version_number,
        model_scale=instance.model_scale,
        task_type=instance.task_type,
        source_kind=instance.source_kind,
        display_name=instance.display_name,
        status=instance.status,
        runtime_profile_id=instance.runtime_profile_id,
        runtime_backend=instance.runtime_backend,
        device_name=instance.device_name,
        runtime_precision=instance.runtime_precision,
        runtime_execution_mode=instance.runtime_execution_mode,
        runtime_configuration=DeploymentRuntimeConfigurationBody.from_domain(
            instance.runtime_configuration
        ),
        input_size=SpatialSizeResponse.from_hw(instance.input_size),
        labels=instance.labels,
        decision_threshold=decision_thr,
        pixel_threshold=pixel_thr,
        threshold_override_active=override_active,
        process_status=getattr(instance, "process_status", None),
        metadata=meta,
        created_at=instance.created_at,
        updated_at=instance.updated_at,
        created_by=instance.created_by,
    )
