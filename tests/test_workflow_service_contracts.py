"""工作流服务参数以工作台业务契约为准。"""

from dataclasses import replace
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from backend.nodes.core_nodes.support.service.parameters import package_output_key
from backend.service.application.errors import InvalidRequestError, OperationTimeoutError
from backend.service.application.models.evaluation.packages import package_evaluation_result
from backend.service.application.workflows.host_operations.service.model_tasks import (
    model_evaluation_submit as evaluation,
    model_inference_submit as inference,
    model_training_submit as training,
)
from backend.service.application.workflows.host_operations.service.tasks import task_wait
from backend.service.application.workflows.host_operations.service.tasks.task_result import output_refs
from backend.service.infrastructure.object_store.local_dataset_storage import DatasetStorageSettings, LocalDatasetStorage
from tests.test_workflow_project_scope import submission


def request_for(module, **params):
    """使用正式节点声明，模拟项目内调用。"""
    return replace(submission(params, {}), node_definition=module.CORE_NODE_SPEC.node_definition)


@pytest.mark.parametrize("task,expected", [("pose", 0.001), ("obb", 0.01)])
def test_evaluation_thresholds(task, expected):
    """默认阈值与评估接口一致，明确传入零也应生效。"""
    for params, value in (({}, expected), ({"score_threshold": 0}, 0)):
        req = request_for(evaluation, model_version_id="m", **params)
        body = evaluation._build_platform_evaluation_request(req, task_type=task, model_type="yolo11")
        assert body.score_threshold == value


@pytest.mark.parametrize("task,model,preview", [
    ("classification", "yolo11", False), ("detection", "yolo11", True),
    ("segmentation", "yolo11", False), ("pose", "yolo11", False),
    ("obb", "yolo11", False), ("anomaly", "patchcore", True),
])
def test_async_request_defaults(task, model, preview):
    """默认保存策略、灰区和零阈值与工作台一致。"""
    body = inference._build_inference_task_request(
        request=request_for(inference, model_type=model, mask_threshold=0, gray_zone_margin=0.1),
        task_type=task, project_id="current", deployment_instance_id="d", input_file_id=None,
        input_uri="sample.jpg", input_source_kind="input_uri",
    )
    # 预检前仅构造任务参数，调度归属由通道准备成功后提供。
    assert body.async_inference_owner_id is None
    assert body.save_result_image is preview
    if task == "segmentation":
        assert body.mask_threshold == 0
    if task == "pose":
        assert body.keypoint_confidence_threshold == 0.3
    if task == "anomaly":
        assert body.gray_zone_margin == 0.1


@pytest.mark.parametrize("task", ["classification", "pose", "segmentation", "obb"])
@pytest.mark.parametrize("model", ["yolov8", "yolo11", "yolo26"])
def test_training_keeps_model_reference(task, model):
    """不同模型的续训参数均进入正式训练请求。"""
    req = request_for(training, recipe_id="default", model_scale="s", output_model_name="demo",
                      warm_start_model_version_id="initial", dataset_export_id="export")
    body, _ = training._build_platform_training_request(req, task_type=task, model_type=model)
    assert body.warm_start_model_version_id == "initial"


@pytest.mark.parametrize("field", ["timeout_seconds", "poll_interval_seconds"])
def test_wait_zero_rejected_before_poll(monkeypatch, field):
    """明确的无效时间不能退回默认等待周期。"""
    monkeypatch.setattr(task_wait, "require_workflow_service_node_runtime", lambda req: object())
    with pytest.raises(OperationTimeoutError):
        task_wait.CORE_NODE_SPEC.handler(request_for(task_wait, **{field: 0}))


def test_import_ref_and_private_package():
    """导入完成可接导出，临时文件不能覆盖其他资源。"""
    task = SimpleNamespace(task_spec={"dataset_id": "d"}, result={"dataset_version_id": "v"})
    assert output_refs(task) == {"dataset_id": "d", "dataset_version_id": "v"}
    req = submission({"package_object_key": "a.zip"}, {})
    req.execution_metadata["workflow_run_id"] = "run"
    assert package_output_key(req, "default.zip", temporary=True) == "workflows/runtime/run/export/a.zip"
    for key in ("../target.zip", "projects/other/a.zip", "C:/samples/x.zip", "report.json"):
        req.parameters["package_object_key"] = key
        with pytest.raises(InvalidRequestError):
            package_output_key(req, "default.zip", temporary=True)


def test_anomaly_package_is_bound_to_attempt(tmp_path):
    """拒绝非成功、错项目和错类型的任务，按本次尝试打包。"""
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=str(tmp_path)))
    task = SimpleNamespace(task_id="t", task_kind="anomaly-evaluation", state="failed", project_id="current",
                           result={"report_object_key": "attempt-2/report.json",
                                   "predictions_object_key": "attempt-2/predictions.json"})
    with pytest.raises(InvalidRequestError):
        package_evaluation_result(storage, task, task_type="anomaly")
    task.state = "succeeded"
    with pytest.raises(InvalidRequestError):
        package_evaluation_result(storage, task, task_type="anomaly", expected_project_id="other")
    with pytest.raises(InvalidRequestError):
        package_evaluation_result(storage, task, task_type="pose")
    for path in task.result.values():
        storage.write_bytes(path, path.encode())
    result = package_evaluation_result(storage, task, task_type="anomaly")
    assert result.package_object_key.startswith("attempt-2/")
    with ZipFile(storage.resolve(result.package_object_key)) as archive:
        assert archive.read("predictions.json") == b"attempt-2/predictions.json"


@pytest.mark.parametrize("task", ["classification", "segmentation", "pose", "obb"])
def test_evaluation_rejects_other_model_family(task, monkeypatch):
    """已选 YOLOv8，实际版本属于 YOLO11 时必须在创建任务前拒绝。"""
    from backend.service.application.workflows.service_runtime.context import WorkflowServiceNodeRuntimeContext
    from importlib import import_module

    request = request_for(evaluation, model_version_id="v", dataset_export_id="export")
    body = evaluation._build_platform_evaluation_request(request, task_type=task, model_type="yolov8")
    context = WorkflowServiceNodeRuntimeContext(
        session_factory=SimpleNamespace(create_session=lambda: None), dataset_storage=None,
    )
    service = context.build_evaluation_task_service(task_type=task)
    models = SimpleNamespace(
        get_visible_model_version=lambda *_: SimpleNamespace(model_id="m"),
        get_visible_model=lambda *_: SimpleNamespace(model_type="yolo11"),
    )
    unit = SimpleNamespace(models=models, close=lambda: None)
    monkeypatch.setattr(import_module(type(service).__module__), "SqlAlchemyUnitOfWork", lambda _: unit)
    with pytest.raises(InvalidRequestError, match="模型系列"):
        service.submit_evaluation_task(body, created_by="operator")


def test_anomaly_evaluation_respects_explicit_overrides(monkeypatch):
    """工作台与节点共用异常评估契约，不丢弃零阈值。"""
    from backend.nodes.core_nodes.support.service.anomaly import evaluate
    from backend.service.application.models.anomaly import evaluation_task_service as module

    def submit(*args, request, **kw):
        assert request.image_threshold_override == 0
        assert request.pixel_threshold_override == 0.4
        return SimpleNamespace(task_id="t", state="queued"), "q"

    monkeypatch.setattr(module, "submit_anomaly_model_evaluation", submit)
    context = SimpleNamespace(session_factory=None, dataset_storage=None)
    req = request_for(evaluation, task_type="anomaly", model_type="patchcore", model_version_id="v",
                      extra_options={"image_threshold_override": 0, "pixel_threshold_override": 0.4})
    assert evaluate(context, req)["body"]["task_id"] == "t"
    req.parameters["extra_options"]["pixel_threshold_override"] = 1.1
    with pytest.raises(InvalidRequestError):
        evaluate(context, req)


def test_export_selection_reaches_task(monkeypatch):
    """下游分别保留划分、样本选择、类别和下载文件名。"""
    from backend.service.application.workflows.host_operations.service.datasets import dataset_export_submit as export

    def submit(body, **kwargs):
        assert body.included_splits == ("train",)
        assert body.source_category_ids == (1,)
        assert body.package_name == "train.zip"
        assert body.selection["sample_ids"] == ["sample"]
        return {"task_id": "t"}

    service = SimpleNamespace(submit_export_task=submit)
    context = SimpleNamespace(build_dataset_export_task_service=lambda: service)
    monkeypatch.setattr(export, "require_workflow_service_node_runtime", lambda _: context)
    req = request_for(export, dataset_id="d", dataset_version_id="v", format_id="coco-detection-v1",
                      included_splits=["train"], source_category_ids=[1], package_name="train.zip",
                      selection={"mode": "ids", "sample_ids": ["sample"]})
    assert export.CORE_NODE_SPEC.handler(req)["body"] == {"task_id": "t"}
