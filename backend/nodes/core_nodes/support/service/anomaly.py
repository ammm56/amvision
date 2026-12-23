"""把工作流参数转换为现有异常检测业务请求。训练服务负责标定和登记模型。"""

from backend.service.application.errors import InvalidRequestError

from .parameters import (
    get_optional_dict_parameter,
    get_optional_int_pair_parameter,
    get_optional_int_parameter,
    get_optional_str_parameter,
    require_str_parameter,
    resolve_created_by,
    resolve_display_name,
)


def _receipt(submission):
    """与任务完成入口共用正式任务编号。"""
    task, queue_id = submission
    return {
        "body": {
            "task_id": task.task_id,
            "queue_task_id": queue_id,
            "state": task.state,
        }
    }


def train(context, request, model_type):
    """使用当前项目的版本或导出数据，保留工作台的同名模型检查。"""
    from backend.service.application.models.anomaly.training_task_service import (
        AnomalyTrainingTaskRequest,
        SqlAlchemyAnomalyTrainingService,
    )
    from backend.service.application.models.training.submission_checks import (
        check_output_model_identity,
    )

    project = require_str_parameter(request, "project_id")
    scale = require_str_parameter(request, "model_scale")
    name = require_str_parameter(request, "output_model_name")
    check_output_model_identity(
        session_factory=context.session_factory,
        project_id=project,
        task_type="anomaly",
        model_type=model_type,
        model_scale=scale,
        output_model_name=name,
    )
    options = get_optional_dict_parameter(request, "extra_options") or {}
    size = get_optional_int_parameter(request, "batch_size")
    if size is not None:
        options = {"batch_mode": "fixed", **options}
    service = SqlAlchemyAnomalyTrainingService(
        session_factory=context.session_factory,
        dataset_storage=context.dataset_storage,
    )
    return _receipt(
        service.submit_training_task(
            AnomalyTrainingTaskRequest(
                project_id=project,
                model_type=model_type,
                model_scale=scale,
                output_model_name=name,
                recipe_id=require_str_parameter(request, "recipe_id"),
                dataset_version_id=get_optional_str_parameter(
                    request, "dataset_version_id"
                ),
                dataset_export_id=get_optional_str_parameter(
                    request, "dataset_export_id"
                ),
                dataset_export_manifest_key=get_optional_str_parameter(
                    request, "dataset_export_manifest_key"
                ),
                warm_start_model_version_id=get_optional_str_parameter(
                    request, "warm_start_model_version_id"
                ),
                max_epochs=get_optional_int_parameter(request, "max_epochs") or 10,
                batch_size=size,
                input_size=get_optional_int_pair_parameter(request, "input_size"),
                extra_options=options,
                display_name=resolve_display_name(request),
            ),
            created_by=resolve_created_by(request),
        )
    )


def evaluate(context, request):
    """评估本次训练产生的模型和样本，默认沿用模型标定。"""
    from backend.service.application.models.anomaly.evaluation_task_service import (
        AnomalyEvaluationTaskRequest,
        submit_anomaly_model_evaluation,
    )

    options = get_optional_dict_parameter(request, "extra_options") or {}
    if options.get("split_name", "test") not in ("test", "val"):
        raise InvalidRequestError("异常评估只能选择验证集或测试集")
    return _receipt(
        submit_anomaly_model_evaluation(
            context.session_factory,
            context.dataset_storage,
            created_by=resolve_created_by(request),
            request=AnomalyEvaluationTaskRequest(
                expected_model_type=require_str_parameter(request, "model_type"),
                project_id=require_str_parameter(request, "project_id"),
                model_version_id=require_str_parameter(request, "model_version_id"),
                dataset_version_id=get_optional_str_parameter(
                    request, "dataset_version_id"
                ),
                dataset_export_id=get_optional_str_parameter(
                    request, "dataset_export_id"
                ),
                split_name=options.get("split_name", "test"),
                device=options.get("device", "auto"),
                display_name=resolve_display_name(request),
            ),
        )
    )


def convert(context, request, formats):
    """一次转换对应一个构建产物，不静默丢弃多选的格式。"""
    from backend.service.application.models.anomaly.conversion_task_service import (
        AnomalyConversionTaskRequest,
        SqlAlchemyAnomalyConversionTaskService,
    )

    if len(formats) != 1:
        raise InvalidRequestError("异常检测每个转换节点请选择一种目标格式")
    options = get_optional_dict_parameter(request, "extra_options") or {}
    for key, low, high in (("opset_version", 14, 20), ("workspace_gib", 1, 32)):
        if key in options and (
            type(options[key]) is not int or not low <= options[key] <= high
        ):
            raise InvalidRequestError(f"{key} 必须是 {low} 至 {high} 的整数")
    if options.get("input_shape_mode", "static") not in ("static", "dynamic-batch"):
        raise InvalidRequestError("输入形状模式只支持 static 或 dynamic-batch")
    service = SqlAlchemyAnomalyConversionTaskService(
        session_factory=context.session_factory,
        dataset_storage=context.dataset_storage,
    )
    return _receipt(
        service.submit_conversion_task(
            AnomalyConversionTaskRequest(
                expected_model_type=require_str_parameter(request, "model_type"),
                project_id=require_str_parameter(request, "project_id"),
                source_model_version_id=require_str_parameter(
                    request, "source_model_version_id"
                ),
                target_format=formats[0],
                precision=options.get("precision", "fp32"),
                opset_version=options.get("opset_version", 17),
                workspace_gib=options.get("workspace_gib", 2),
                input_shape_mode=options.get("input_shape_mode", "static"),
                runtime_profile_id=get_optional_str_parameter(
                    request, "runtime_profile_id"
                ),
                display_name=resolve_display_name(request),
            ),
            created_by=resolve_created_by(request),
        )
    )
