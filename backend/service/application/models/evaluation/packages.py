"""评估任务与工作流共用的结果包生成与读取。"""

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from backend.service.application.errors import InvalidRequestError, ResourceNotFoundError
from backend.service.infrastructure.filesystem.atomic_files import replace_path_with_retry


@dataclass(frozen=True)
class EvaluationTaskPackage:
    """已完成评估的任务编号、文件位置、大小和生成时间。"""

    task_id: str
    package_object_key: str
    package_file_name: str
    package_size: int
    packaged_at: str


def write_result_package(storage, package_key, report_key, results_key, *, detection=False):
    """先完成临时 ZIP 再替换，打包失败时保留上一份完整文件。"""
    target = storage.resolve(package_key)
    report, results = storage.resolve(report_key), storage.resolve(results_key)
    if target in (report, results) or target.suffix.lower() != ".zip":
        raise InvalidRequestError("评估结果包必须是独立的 ZIP 文件")
    if not report.is_file() or not results.is_file():
        raise ResourceNotFoundError("评估报告或预测文件不存在")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with ZipFile(temp, "x", compression=ZIP_DEFLATED) as archive:
            archive.write(report, "report.json")
            archive.write(results, "detections.json" if detection else "predictions.json")
        replace_path_with_retry(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def package_evaluation_result(storage, task, *, task_type, expected_project_id=None,
                              rebuild=False, package_object_key=None):
    """只打包所属项目中成功任务的本次结果，不复用上次尝试的文件。"""
    if expected_project_id is not None and task.project_id != expected_project_id:
        raise InvalidRequestError("评估任务不属于当前工作流项目")
    if task.task_kind != f"{task_type}-evaluation":
        raise InvalidRequestError("评估任务与指定任务类型不匹配")
    if task.state == "cancelled":
        raise ResourceNotFoundError("已取消的评估没有可用的结果包")
    if task.state != "succeeded":
        raise InvalidRequestError("仅可打包已成功的评估任务")
    result = task.result
    detection = task_type == "detection"
    report = result.get("report_object_key")
    predictions = result.get("detections_object_key" if detection else "predictions_object_key")
    if not report or not predictions:
        raise InvalidRequestError("当前评估任务缺少结果文件引用")
    prefix = result.get("output_object_prefix") or f"task-runs/evaluation/{task.task_id}"
    if task_type == "anomaly":
        prefix = report.rsplit("/", 1)[0]
    key = (package_object_key or "").strip() or result.get("result_package_object_key")
    if not key:
        key = f"{prefix}/artifacts/packages/result-package.zip"
    path = storage.resolve(key)
    if rebuild or not path.is_file() or not result.get("result_package_object_key") or package_object_key:
        write_result_package(storage, key, report, predictions, detection=detection)
    stat = path.stat()
    return EvaluationTaskPackage(
        task_id=task.task_id, package_object_key=key, package_file_name=path.name,
        package_size=stat.st_size, packaged_at=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
    )
