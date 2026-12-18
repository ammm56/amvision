"""平台训练与评估使用的数据集导出格式支持规则。"""

from __future__ import annotations

from backend.contracts.datasets.dataset_formats import (
    AMVISION_ANOMALY_DATASET_FORMAT,
    COCO_DETECTION_DATASET_FORMAT,
    COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    COCO_KEYPOINTS_DATASET_FORMAT,
    DOTA_OBB_DATASET_FORMAT,
    IMAGENET_CLASSIFICATION_DATASET_FORMAT,
    MVTEC_ANOMALY_DATASET_FORMAT,
    VOC_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    VOC_DETECTION_DATASET_FORMAT,
    YOLO_DETECTION_DATASET_FORMAT,
    YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    YOLO_OBB_DATASET_FORMAT,
    YOLO_POSE_DATASET_FORMAT,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.model_type_support import (
    normalize_optional_platform_model_type,
)
from backend.service.domain.models.model_task_types import (
    ANOMALY_TASK_TYPE,
    CLASSIFICATION_TASK_TYPE,
    DETECTION_TASK_TYPE,
    OBB_TASK_TYPE,
    POSE_TASK_TYPE,
    SEGMENTATION_TASK_TYPE,
)


_SUPPORTED_DATASET_EXPORT_FORMATS_BY_MODEL_TASK: dict[
    tuple[str, str], tuple[str, ...]
] = {
    ("yolox", DETECTION_TASK_TYPE): (
        COCO_DETECTION_DATASET_FORMAT,
        VOC_DETECTION_DATASET_FORMAT,
    ),
    (
        "yolov8",
        DETECTION_TASK_TYPE,
    ): (YOLO_DETECTION_DATASET_FORMAT, COCO_DETECTION_DATASET_FORMAT),
    (
        "yolo11",
        DETECTION_TASK_TYPE,
    ): (YOLO_DETECTION_DATASET_FORMAT, COCO_DETECTION_DATASET_FORMAT),
    (
        "yolo26",
        DETECTION_TASK_TYPE,
    ): (YOLO_DETECTION_DATASET_FORMAT, COCO_DETECTION_DATASET_FORMAT),
    (
        "yolov8",
        SEGMENTATION_TASK_TYPE,
    ): (
        YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
        COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    ),
    (
        "yolo11",
        SEGMENTATION_TASK_TYPE,
    ): (
        YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
        COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    ),
    (
        "yolo26",
        SEGMENTATION_TASK_TYPE,
    ): (
        YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
        COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    ),
    ("rfdetr", SEGMENTATION_TASK_TYPE): (COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,),
    ("yolov8", POSE_TASK_TYPE): (
        YOLO_POSE_DATASET_FORMAT,
        COCO_KEYPOINTS_DATASET_FORMAT,
    ),
    ("yolo11", POSE_TASK_TYPE): (
        YOLO_POSE_DATASET_FORMAT,
        COCO_KEYPOINTS_DATASET_FORMAT,
    ),
    ("yolo26", POSE_TASK_TYPE): (
        YOLO_POSE_DATASET_FORMAT,
        COCO_KEYPOINTS_DATASET_FORMAT,
    ),
    ("yolov8", OBB_TASK_TYPE): (YOLO_OBB_DATASET_FORMAT, DOTA_OBB_DATASET_FORMAT),
    ("yolo11", OBB_TASK_TYPE): (YOLO_OBB_DATASET_FORMAT, DOTA_OBB_DATASET_FORMAT),
    ("yolo26", OBB_TASK_TYPE): (YOLO_OBB_DATASET_FORMAT, DOTA_OBB_DATASET_FORMAT),
    ("yolov8", CLASSIFICATION_TASK_TYPE): (IMAGENET_CLASSIFICATION_DATASET_FORMAT,),
    ("yolo11", CLASSIFICATION_TASK_TYPE): (IMAGENET_CLASSIFICATION_DATASET_FORMAT,),
    ("yolo26", CLASSIFICATION_TASK_TYPE): (IMAGENET_CLASSIFICATION_DATASET_FORMAT,),
    ("rfdetr", DETECTION_TASK_TYPE): (COCO_DETECTION_DATASET_FORMAT,),
    ("patchcore", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("mh-patchcore", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("efficient-ad", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("supersimplenet", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("dinomaly", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("inp-former", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("fre", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("foundad", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("anomalyvfm", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
    ("glass", ANOMALY_TASK_TYPE): (
        AMVISION_ANOMALY_DATASET_FORMAT,
        MVTEC_ANOMALY_DATASET_FORMAT,
    ),
}


def build_supported_dataset_export_formats_by_task_and_model_type() -> dict[
    str, dict[str, list[str]]
]:
    """构建前端与外部客户端可直接消费的训练导出格式能力矩阵。"""

    result: dict[str, dict[str, list[str]]] = {}
    for (
        model_type,
        task_type,
    ), format_ids in _SUPPORTED_DATASET_EXPORT_FORMATS_BY_MODEL_TASK.items():
        result.setdefault(task_type, {})[model_type] = list(format_ids)
    return result


def resolve_supported_dataset_export_formats(
    *,
    model_type: str | None,
    task_type: str,
) -> tuple[str, ...]:
    """返回指定 model_type 与 task_type 当前真正接通的导出格式列表。"""

    normalized_model_type = normalize_optional_platform_model_type(model_type)
    if normalized_model_type is None:
        return ()
    return _SUPPORTED_DATASET_EXPORT_FORMATS_BY_MODEL_TASK.get(
        (normalized_model_type, task_type),
        (),
    )


def resolve_supported_dataset_export_format(
    *,
    model_type: str | None,
    task_type: str,
) -> str | None:
    """返回指定 model_type 与 task_type 当前首选的导出格式。"""

    supported_formats = resolve_supported_dataset_export_formats(
        model_type=model_type,
        task_type=task_type,
    )
    if not supported_formats:
        return None
    return supported_formats[0]


def require_supported_dataset_export_format(
    *,
    model_type: str | None,
    task_type: str,
    format_id: str,
    dataset_export_id: str | None = None,
    unsupported_message: str,
) -> str:
    """要求指定导出格式受当前 model_type 与 task_type 支持。"""

    normalized_model_type = normalize_optional_platform_model_type(model_type)
    supported_formats = resolve_supported_dataset_export_formats(
        model_type=normalized_model_type,
        task_type=task_type,
    )
    if not supported_formats:
        raise InvalidRequestError(
            "当前模型与任务类型缺少明确的数据集导出格式支持规则",
            details={
                "model_type": normalized_model_type,
                "task_type": task_type,
            },
        )
    if format_id in supported_formats:
        return format_id
    details: dict[str, object] = {
        "model_type": normalized_model_type,
        "task_type": task_type,
        "format_id": format_id,
        "preferred_format_id": supported_formats[0],
        "supported_format_ids": list(supported_formats),
    }
    if dataset_export_id is not None:
        details["dataset_export_id"] = dataset_export_id
    raise InvalidRequestError(
        unsupported_message,
        details=details,
    )
