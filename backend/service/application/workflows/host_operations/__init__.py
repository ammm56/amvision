"""固定宿主操作签名。仅由受管节点包显式绑定。"""

from functools import lru_cache
from importlib import import_module

_MODULES = (
    "io.image.image_preview",
    "io.preview.table_preview",
    "io.preview.value_display",
    "io.preview.value_preview",
    "service.datasets.annotation_get",
    "service.datasets.annotation_publish",
    "service.datasets.dataset_export_package",
    "service.datasets.dataset_export_submit",
    "service.datasets.dataset_import_submit",
    "service.datasets.dataset_version_get",
    "service.deployment.model_deployment_create",
    "service.deployment.model_deployment_health",
    "service.deployment.model_deployment_reset",
    "service.deployment.model_deployment_start",
    "service.deployment.model_deployment_status",
    "service.deployment.model_deployment_stop",
    "service.deployment.model_deployment_warmup",
    "service.model_tasks.model_conversion_submit",
    "service.model_tasks.model_recalibration_submit",
    "service.model_tasks.model_evaluation_package",
    "service.model_tasks.model_evaluation_submit",
    "service.model_tasks.model_inference_submit",
    "service.model_tasks.model_training_submit",
    "service.model_tasks.model_validation_session_create",
    "service.tasks.task_get",
    "service.tasks.task_result",
    "service.tasks.task_wait",
    "service.tasks.workflow_invoke",
    "video.windows.frame_window_preview",
)


@lru_cache(maxsize=1)
def operation_specs():
    """不扫描外部目录，也不执行包提供的模块路径。"""
    return tuple(import_module(f"{__name__}.{name}").CORE_NODE_SPEC for name in _MODULES)
