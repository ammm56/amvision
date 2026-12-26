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
    project = require_str_parameter(request, "project_id")
    scale = require_str_parameter(request, "model_scale")
    name = require_str_parameter(request, "output_model_name")
    options = get_optional_dict_parameter(request, "extra_options") or {}
    epochs = get_optional_int_parameter(request, "max_epochs")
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
                max_epochs=10 if epochs is None else epochs,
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

    from backend.contracts.anomaly_operations import AnomalyModelEvaluationCreateRequestBody

    body = _operation_body(
        AnomalyModelEvaluationCreateRequestBody, request,
        model_version_id=require_str_parameter(request, "model_version_id"),
        dataset_version_id=get_optional_str_parameter(request, "dataset_version_id"),
        dataset_export_id=get_optional_str_parameter(request, "dataset_export_id"),
    )
    return _receipt(
        submit_anomaly_model_evaluation(
            context.session_factory,
            context.dataset_storage,
            created_by=resolve_created_by(request),
            request=AnomalyEvaluationTaskRequest(
                expected_model_type=require_str_parameter(request, "model_type"),
                **body.model_dump(),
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
    from backend.contracts.anomaly_operations import AnomalyConversionTaskCreateRequestBody

    body = _operation_body(
        AnomalyConversionTaskCreateRequestBody, request,
        source_model_version_id=require_str_parameter(request, "source_model_version_id"),
        target_format=formats[0], runtime_profile_id=get_optional_str_parameter(request, "runtime_profile_id"),
    )
    service = SqlAlchemyAnomalyConversionTaskService(
        session_factory=context.session_factory,
        dataset_storage=context.dataset_storage,
    )
    return _receipt(
        service.submit_conversion_task(
            AnomalyConversionTaskRequest(
                expected_model_type=require_str_parameter(request, "model_type"),
                **body.model_dump(),
            ),
            created_by=resolve_created_by(request),
        )
    )

def _operation_body(schema, request, **bindings):
    """附加参数使用工作台相同的默认值与校验，不允许改写资源绑定。"""
    from pydantic import ValidationError

    fields = dict(project_id=require_str_parameter(request, "project_id"),
                  display_name=resolve_display_name(request), **bindings)
    options = get_optional_dict_parameter(request, "extra_options")
    if fields.keys() & options.keys():
        raise InvalidRequestError("附加参数不能覆盖节点已绑定的字段")
    try:
        return schema.model_validate({**fields, **options})
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        raise InvalidRequestError("异常检测提交参数无效", details={"field": error["loc"], "reason": error["type"]}) from exc
