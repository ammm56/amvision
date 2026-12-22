"""Phase 1 异常检测端到端 API、Worker、工业评估报告与操作阈值更新测试。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import torch
from PIL import Image

from backend.service.application.datasets.imports.service import (
    DatasetImportRequest,
    SqlAlchemyDatasetImportService,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    read_anomaly_artifact_metadata,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_MODEL_TYPES,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.workers.evaluation.anomaly_evaluation_queue_worker import (
    AnomalyEvaluationQueueWorker,
)
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend
from backend.workers.training.anomaly_training_queue_worker import (
    AnomalyTrainingQueueWorker,
)
from tests.api_test_support import (
    build_test_headers,
    create_api_test_context,
    dispatch_queue_outbox,
)


def _png_bytes(img: Image.Image) -> bytes:
    """将 PIL 图像编码为 PNG 字节流。"""

    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_rgb_image(seed: int, *, with_defect: bool = False, size: int = 128) -> Image.Image:
    """生成带明显高对比缺陷块的工业测试图，保证异常模型具备可测分离度。"""

    rng = np.random.default_rng(seed)
    base = np.full((size, size, 3), 115, dtype=np.int16)
    noise = rng.integers(-6, 7, size=(size, size, 3), dtype=np.int16)
    arr = np.clip(base + noise, 0, 255).astype(np.uint8)
    if with_defect:
        arr[36:76, 36:76] = np.array([250, 20, 20], dtype=np.uint8)
    return Image.fromarray(arr, mode="RGB")


def _make_mask_image(*, size: int = 128) -> Image.Image:
    """生成与高对比缺陷块精确对齐的二值掩膜。"""

    arr = np.zeros((size, size), dtype=np.uint8)
    arr[36:76, 36:76] = 255
    return Image.fromarray(arr, mode="L")


def _build_multi_sku_mvtec_zip(path: Path) -> Path:
    """构造含两个 SKU（metal_plate、ceramic_tile）的标准多 SKU MVTec ZIP。"""

    with ZipFile(path, "w") as zf:
        for sku_idx, sku in enumerate(("metal_plate", "ceramic_tile")):
            for i in range(3):
                zf.writestr(
                    f"{sku}/train/good/ok_{i}.png",
                    _png_bytes(_make_rgb_image(100 * sku_idx + i, with_defect=False)),
                )
            for i in range(2):
                zf.writestr(
                    f"{sku}/test/good/test_ok_{i}.png",
                    _png_bytes(_make_rgb_image(200 * sku_idx + i, with_defect=False)),
                )
            for defect_idx, defect in enumerate(("scratch", "crack")):
                zf.writestr(
                    f"{sku}/test/{defect}/ng_{defect_idx}.png",
                    _png_bytes(_make_rgb_image(500 + 50 * sku_idx + defect_idx, with_defect=True)),
                )
                zf.writestr(
                    f"{sku}/ground_truth/{defect}/ng_{defect_idx}_mask.png",
                    _png_bytes(_make_mask_image()),
                )
    return path


def test_end_to_end_anomaly_training_evaluation_and_threshold_update_flow(tmp_path: Path) -> None:
    """验证多 SKU 导入 → 训练 API/Worker → 工业评估 API/Worker → 报告/样本/图层 → 阈值定稿全闭环。"""

    ctx = create_api_test_context(
        tmp_path,
        database_name="anomaly_e2e.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    factory, storage = ctx.session_factory, ctx.dataset_storage
    claiming_queue = TaskAttemptClaimingQueueBackend(
        queue_backend=ctx.queue_backend,
        session_factory=factory,
    )
    train_worker = AnomalyTrainingQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=claiming_queue,
    )
    eval_worker = AnomalyEvaluationQueueWorker(
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=claiming_queue,
    )
    headers = build_test_headers(
        scopes="models:read,models:write,datasets:read,datasets:write,tasks:read,tasks:write"
    )
    device = "cuda:0" if torch.cuda.is_available() else "cpu"

    try:
        # 1. 导入多 SKU MVTec ZIP 生成 DatasetVersion
        zip_path = _build_multi_sku_mvtec_zip(tmp_path / "multi_sku_mvtec.zip")
        import_service = SqlAlchemyDatasetImportService(
            session_factory=factory,
            dataset_storage=storage,
        )
        import_result = import_service.import_dataset(
            DatasetImportRequest(
                project_id="project-1",
                dataset_id="ds-anomaly-multi",
                package_file_name=zip_path.name,
                task_type="anomaly",
                format_type=None,
            ),
            package_file=BytesIO(zip_path.read_bytes()),
        )
        dataset_version_id = import_result.dataset_version.dataset_version_id

        with ctx.client as client:
            # 2. 校验 training-parameter-schemas 目录已包含全部 5 个异常检测模型
            schema_resp = client.get(
                "/api/v1/models/training-parameter-schemas",
                params={"task_type": "anomaly"},
                headers=headers,
            )
            assert schema_resp.status_code == 200, schema_resp.text
            schema_items = schema_resp.json()["items"]
            assert {item["model_type"] for item in schema_items} == set(ANOMALY_MODEL_TYPES)
            assert all(item["capabilities"]["postprocess_mode"] == "anomaly_threshold" for item in schema_items)

            # 3. 提交 PatchCore 异常训练任务并由正式 Worker 执行
            submit_train = client.post(
                "/api/v1/models/anomaly/training-tasks",
                json={
                    "project_id": "project-1",
                    "model_type": "patchcore",
                    "model_scale": "default",
                    "dataset_version_id": dataset_version_id,
                    "output_model_name": "multi-sku-patchcore",
                    "execution": {
                        "max_epochs": 1,
                        "input_size": {"width": 128, "height": 128},
                        "batch": {"mode": "fixed", "size": 4},
                    },
                    "parameters": {
                        "runtime": {"device": device, "seed": 42},
                        "model": {"coreset_sampling_ratio": 0.2, "num_neighbors": 5},
                    },
                },
                headers=headers,
            )
            assert submit_train.status_code == 202, submit_train.text
            train_task_id = submit_train.json()["task_id"]

            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            assert train_worker.run_once() is True

            train_detail_resp = client.get(
                f"/api/v1/models/anomaly/training-tasks/{train_task_id}",
                headers=headers,
            )
            assert train_detail_resp.status_code == 200, train_detail_resp.text
            train_detail = train_detail_resp.json()
            assert train_detail["state"] == "succeeded", train_detail
            train_result = train_detail["result"]
            model_id = train_result["model_id"]
            model_version_id = train_result["model_version_id"]
            assert model_id and model_version_id
            assert train_result["validation_split_used"] == "test"

            # 核对 ModelFile 已原子登记 checkpoint + metadata + metrics
            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                version_files = uow.model_files.list_model_files(model_version_id=model_version_id)
                file_types = {f.file_type for f in version_files}
                assert {"anomaly-checkpoint", "anomaly-metadata", "anomaly-training-metrics"}.issubset(file_types)
                metadata_file = next(f for f in version_files if f.file_type == "anomaly-metadata")
            finally:
                uow.close()

            initial_metadata = read_anomaly_artifact_metadata(storage.resolve(metadata_file.storage_uri))
            initial_raw_cal = initial_metadata.raw_calibration.model_dump(mode="json")

            # 4. 提交基于已训练 ModelVersion 的工业评估任务并由 Worker 执行
            submit_eval = client.post(
                "/api/v1/models/anomaly/evaluation-tasks/from-model",
                json={
                    "project_id": "project-1",
                    "model_version_id": model_version_id,
                    "dataset_version_id": dataset_version_id,
                    "split_name": "test",
                    "device": device,
                    "display_name": "多SKU测试集评估",
                },
                headers=headers,
            )
            assert submit_eval.status_code == 202, submit_eval.text
            eval_task_id = submit_eval.json()["task_id"]

            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            assert eval_worker.run_once() is True

            # 5. 通过既有 dense_routes & reports 路由读取任务状态、报告、样本和三图层 PNG
            eval_status = client.get(
                f"/api/v1/models/anomaly/evaluation-tasks/{eval_task_id}",
                headers=headers,
            )
            assert eval_status.status_code == 200, eval_status.text
            assert eval_status.json()["state"] == "succeeded", eval_status.json()

            report_resp = client.get(
                f"/api/v1/models/anomaly/evaluation-tasks/{eval_task_id}/report",
                headers=headers,
            )
            assert report_resp.status_code == 200, report_resp.text
            report = report_resp.json()["payload"]
            assert report["sample_count"] == 8
            assert report["normal_count"] == 4
            assert report["anomaly_count"] == 4
            assert report["image_auroc"] is not None and report["image_auroc"] >= 0.75
            assert report["pixel_auroc"] is not None
            assert set(report["aupro"].keys()) == {"0.05", "0.10", "0.30"}
            assert report["aupro"]["0.30"] is not None

            op_points = report["operating_points"]
            assert [p["label"] for p in op_points] == [
                "FPR@Recall=95%",
                "FPR@Recall=99%",
                "FPR@Recall=100%",
            ]
            assert {row["category"] for row in report["per_category_metrics"]} == {
                "ceramic_tile",
                "metal_plate",
            }
            assert {row["defect"] for row in report["per_defect_metrics"]} == {"scratch", "crack"}

            samples_resp = client.get(
                f"/api/v1/models/anomaly/evaluation-tasks/{eval_task_id}/samples",
                params={"limit": 8},
                headers=headers,
            )
            assert samples_resp.status_code == 200, samples_resp.text
            samples_items = samples_resp.json()["items"]
            assert len(samples_items) == 8
            anomaly_sample = next(item for item in samples_items if item["label"] == "anomaly")
            assert anomaly_sample["name"].endswith(("/scratch/ng_0.png", "/crack/ng_1.png"))
            assert anomaly_sample["has_truth"] is True
            assert anomaly_sample["has_prediction"] is True

            for layer in ("original", "truth", "prediction"):
                img_resp = client.get(
                    f"/api/v1/models/anomaly/evaluation-tasks/{eval_task_id}/samples/{anomaly_sample['index']}/image",
                    params={"layer": layer},
                    headers=headers,
                )
                assert img_resp.status_code == 200, f"layer={layer} failed: {img_resp.text}"
                assert img_resp.content.startswith(b"\x89PNG")

            # 6. 调用 PATCH .../anomaly-thresholds 更新操作阈值，验证 raw_calibration 永久不可变
            chosen_point = op_points[1]  # FPR@Recall=99%
            patch_resp = client.patch(
                f"/api/v1/models/catalog/{model_id}/versions/{model_version_id}/anomaly-thresholds",
                params={"project_id": "project-1"},
                json={
                    "image_threshold": chosen_point["threshold"],
                    "pixel_threshold": 0.62,
                    "updated_from": chosen_point["label"],
                },
                headers=headers,
            )
            assert patch_resp.status_code == 200, patch_resp.text
            patch_body = patch_resp.json()
            assert patch_body["raw_calibration"] == initial_raw_cal
            assert patch_body["active_thresholds"]["image_threshold"] == chosen_point["threshold"]
            assert patch_body["active_thresholds"]["pixel_threshold"] == 0.62
            assert patch_body["active_thresholds"]["updated_from"] == "FPR@Recall=99%"

            # 验证磁盘 metadata.json 与数据库 ModelVersion.metadata 双双同步更新且 raw_calibration 未变
            reloaded_disk_meta = read_anomaly_artifact_metadata(storage.resolve(metadata_file.storage_uri))
            assert reloaded_disk_meta.raw_calibration.model_dump(mode="json") == initial_raw_cal
            assert reloaded_disk_meta.active_thresholds.image_threshold == chosen_point["threshold"]
            assert reloaded_disk_meta.active_thresholds.pixel_threshold == 0.62

            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                updated_version = uow.models.get_model_version(model_version_id)
                assert updated_version is not None
                artifact_meta = updated_version.metadata["anomaly_artifact"]
                assert artifact_meta["raw_calibration"] == initial_raw_cal
                assert artifact_meta["active_thresholds"]["image_threshold"] == chosen_point["threshold"]
                assert artifact_meta["active_thresholds"]["pixel_threshold"] == 0.62
            finally:
                uow.close()
    finally:
        factory.engine.dispose()
