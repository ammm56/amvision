"""按节点的实际用途复用训练和运行目标检查，不创建任务或启动部署。"""

from backend.service.application.errors import InvalidRequestError, ServiceError
from backend.service.application.model_type_support import (
    ensure_requested_platform_model_type_matches,
)
from backend.service.domain.models.model_records import PLATFORM_BASE_MODEL_SCOPE


def compatible(candidate, uses):
    """同一引用的所有使用位置都应满足，普通推理节点仍按输入输出契约匹配。"""
    model = candidate.get("model")
    if (
        model
        and model.scope_kind == PLATFORM_BASE_MODEL_SCOPE
        and (not uses or any(field != "warm_start_model_version_id" for _, field, _ in uses))
    ):
        return False
    for _, field, params in uses:
        if field == "dataset_version_id":
            continue
        if not model or any(
            params.get(name) is not None and not isinstance(params[name], str)
            for name in (
                "model_type",
                "task_type",
                "model_scale",
                "runtime_backend",
                "runtime_precision",
                "runtime_profile_id",
                "device_name",
            )
        ):
            return False
        if params.get("task_type") and params["task_type"] != model.task_type:
            return False
        try:
            ensure_requested_platform_model_type_matches(
                requested_model_type=params.get("model_type"), resolved_model_type=model.model_type
            )
        except InvalidRequestError:
            return False
        if field == "warm_start_model_version_id" and params.get("model_scale") != model.model_scale:
            return False
        if field == "model_build_id":
            build = candidate["build"]
            for name in ("runtime_backend", "runtime_precision"):
                if params.get(name) and params[name] != getattr(build, name):
                    return False
    return True


def _resolver(versions, task, family):
    """选用对应任务已有的快照解析器，仅访问目标仓储及文件。"""
    from backend.service.application.models.evaluation.evaluation_runtime_target_resolvers import (
        get_detection_evaluation_runtime_target_resolver,
        get_segmentation_evaluation_runtime_target_resolver,
        get_yolo_evaluation_runtime_target_resolver,
    )

    settings = {"session_factory": versions.session_factory, "dataset_storage": versions.dataset_storage}
    if task == "anomaly":
        from backend.service.application.runtime.targets.anomaly import (
            SqlAlchemyAnomalyRuntimeTargetResolver,
        )

        return SqlAlchemyAnomalyRuntimeTargetResolver(**settings, model_type=family)
    resolve = {
        "detection": get_detection_evaluation_runtime_target_resolver,
        "segmentation": get_segmentation_evaluation_runtime_target_resolver,
    }.get(task, get_yolo_evaluation_runtime_target_resolver)
    return resolve(family)(**settings)


def validate_targets(service, uses, matches, chosen):
    """仅检查被选择的目标。草稿与发布版本复用相同来源时只解析一次。"""
    from backend.service.application.models.training.submission_checks import (
        validate_initialization,
    )
    from backend.service.application.runtime.targets.runtime_target import (
        RuntimeTargetResolveRequest,
    )

    checked = set()
    for key, references in uses.items():
        for path, field, params in references:
            if (
                field == "deployment_instance_id"
                or field == "model_version_id"
                and params.get("model_build_id")
            ):
                # 已建部署按其固定快照运行。版本与构建同时提供时由构建引用统一核对。
                continue
            task, family = params.get("task_type"), params.get("model_type")
            try:
                if field == "dataset_version_id":
                    from backend.service.application.models.anomaly.recalibration import (
                        calibration_dataset,
                    )

                    if key not in checked:
                        with service.versions._open_unit_of_work() as unit:
                            calibration_dataset(unit, service.project, matches[key])
                        checked.add(key)
                    continue
                if not family and task == "anomaly":
                    family = chosen[key]["model"].model_type
                if field == "warm_start_model_version_id":
                    identity = (key, task, family, params.get("model_scale"))
                    if identity not in checked:
                        with service.versions._open_unit_of_work() as unit:
                            validate_initialization(
                                unit,
                                service.versions.dataset_storage,
                                project_id=service.project,
                                task_type=task,
                                model_type=family,
                                model_scale=params.get("model_scale"),
                                version_id=matches[key],
                            )
                        checked.add(identity)
                    continue
                request = RuntimeTargetResolveRequest(
                    project_id=service.project,
                    model_version_id=matches.get(params.get("model_version_id"))
                    if field == "model_build_id"
                    else matches[key],
                    model_build_id=matches[key] if field == "model_build_id" else None,
                    runtime_backend=params.get("runtime_backend"),
                    runtime_precision=params.get("runtime_precision"),
                    runtime_profile_id=params.get("runtime_profile_id"),
                    device_name=params.get("device_name"),
                )
                identity = (task, family, request)
                if identity not in checked:
                    _resolver(service.versions, task, family).resolve_target(request)
                    checked.add(identity)
            except (ServiceError, OSError, ValueError) as exc:
                reason = exc.message if isinstance(exc, ServiceError) else "目标模型文件或配置不可用"
                yield {"key": key, "message": f"{path} · {reason}"}
