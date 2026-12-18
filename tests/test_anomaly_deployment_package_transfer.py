"""Phase 2 异常检测部署迁移包（含 metadata.json 完整性与锁定阈值跨项目恢复）测试。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from PIL import Image

from backend.contracts.deployments.model_package import (
    ImportOptions,
    ModelDeploymentPackage,
)
from backend.service.application.datasets.imports.service import (
    DatasetImportRequest,
    SqlAlchemyDatasetImportService,
)
from backend.service.application.deployments.anomaly_deployment_service import (
    AnomalyDeploymentInstanceCreateRequest,
    SqlAlchemyAnomalyDeploymentService,
)
from backend.service.application.deployments.package_manifest import (
    compile_deployment_package,
)
from backend.service.application.deployments.transfer_service import (
    ModelDeploymentTransferService,
)
from backend.service.application.models.anomaly.artifact_metadata import (
    read_anomaly_artifact_metadata,
)
from backend.service.application.runtime.anomaly.runtime import (
    AnomalyPredictionRequest,
    DefaultAnomalyModelRuntime,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.workers.conversion.anomaly_conversion_queue_worker import (
    AnomalyConversionQueueWorker,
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


def _make_rgb(seed: int, *, with_defect: bool = False, size: int = 128) -> np.ndarray:
    """生成带高对比缺陷块的合成工业图。"""

    rng = np.random.default_rng(seed)
    base = np.full((size, size, 3), 120, dtype=np.int16)
    noise = rng.integers(-6, 7, size=(size, size, 3), dtype=np.int16)
    arr = np.clip(base + noise, 0, 255).astype(np.uint8)
    if with_defect:
        arr[40:76, 40:76] = np.array([248, 22, 22], dtype=np.uint8)
    return arr


def _png_bytes(arr: np.ndarray) -> bytes:
    """将数组编码为 PNG 字节流。"""

    buf = BytesIO()
    Image.fromarray(arr, mode="RGB" if arr.ndim == 3 else "L").save(buf, format="PNG")
    return buf.getvalue()


def test_anomaly_deployment_package_export_import_preserves_metadata_and_thresholds(
    tmp_path: Path,
) -> None:
    """验证异常检测 ONNX 部署包导出 → 跨项目导入 → 恢复 metadata.json 与部署覆写阈值且推理一致。"""

    ctx = create_api_test_context(
        tmp_path,
        database_name="phase2_transfer.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    factory, storage = ctx.session_factory, ctx.dataset_storage
    headers = build_test_headers(
        scopes="models:read,models:write,datasets:read,datasets:write,tasks:read,tasks:write"
    )
    source_project_id = "project-1"
    target_project_id = "project-2"

    try:
        # 1. 导入数据并训练 patchcore + 转换 ONNX
        zip_path = tmp_path / "mvtec_transfer.zip"
        with ZipFile(zip_path, "w") as zf:
            for i in range(4):
                zf.writestr(f"train/good/ok_{i}.png", _png_bytes(_make_rgb(i)))
            for i in range(2):
                zf.writestr(f"test/good/ok_{i}.png", _png_bytes(_make_rgb(30 + i)))
                zf.writestr(f"test/scratch/ng_{i}.png", _png_bytes(_make_rgb(80 + i, with_defect=True)))
                mask = np.zeros((128, 128), dtype=np.uint8)
                mask[40:76, 40:76] = 255
                zf.writestr(f"ground_truth/scratch/ng_{i}_mask.png", _png_bytes(mask))

        imp = SqlAlchemyDatasetImportService(
            session_factory=factory,
            dataset_storage=storage,
        ).import_dataset(
            DatasetImportRequest(
                project_id=source_project_id,
                dataset_id="ds-phase2-transfer",
                package_file_name=zip_path.name,
                task_type="anomaly",
                format_type=None,
            ),
            package_file=BytesIO(zip_path.read_bytes()),
        )
        dataset_version_id = imp.dataset_version.dataset_version_id
        claiming_queue = TaskAttemptClaimingQueueBackend(
            queue_backend=ctx.queue_backend,
            session_factory=factory,
        )

        with ctx.client as client:
            train_resp = client.post(
                "/api/v1/models/anomaly/training-tasks",
                headers=headers,
                json={
                    "project_id": source_project_id,
                    "dataset_version_id": dataset_version_id,
                    "model_type": "patchcore",
                    "model_scale": "default",
                    "output_model_name": "transfer-patchcore",
                    "execution": {
                        "max_epochs": 1,
                        "input_size": {"width": 128, "height": 128},
                        "batch": {"mode": "fixed", "size": 2},
                    },
                    "parameters": {
                        "runtime": {"device": "cpu", "seed": 42},
                        "model": {"coreset_sampling_ratio": 0.5, "num_neighbors": 3},
                    },
                },
            )
            assert train_resp.status_code == 202, train_resp.text
            train_task_id = train_resp.json()["task_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            assert (
                AnomalyTrainingQueueWorker(
                    session_factory=factory,
                    dataset_storage=storage,
                    queue_backend=claiming_queue,
                ).run_once()
                is True
            )
            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                model_version_id = str(uow.tasks.get_task(train_task_id).result["model_version_id"])
            finally:
                uow.close()

            conv_resp = client.post(
                "/api/v1/models/anomaly/conversion-tasks",
                headers=headers,
                json={
                    "project_id": source_project_id,
                    "source_model_version_id": model_version_id,
                    "target_format": "onnx-optimized",
                    "precision": "fp32",
                },
            )
            assert conv_resp.status_code == 202, conv_resp.text
            conv_task_id = conv_resp.json()["task_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            assert (
                AnomalyConversionQueueWorker(
                    session_factory=factory,
                    dataset_storage=storage,
                    queue_backend=claiming_queue,
                ).run_once()
                is True
            )
            conv_detail = client.get(
                f"/api/v1/models/anomaly/conversion-tasks/{conv_task_id}",
                headers=headers,
            )
            assert conv_detail.status_code == 200, conv_detail.text
            conv_body = conv_detail.json()
            assert conv_body["state"] == "succeeded", conv_body
            onnx_build_id = str(conv_body["result"]["model_build_id"])

            # 2. 创建带显式部署级阈值覆写的源部署实例
            dep_service = SqlAlchemyAnomalyDeploymentService(
                session_factory=factory,
                dataset_storage=storage,
            )
            source_dep = dep_service.create_deployment_instance(
                AnomalyDeploymentInstanceCreateRequest(
                    project_id=source_project_id,
                    model_type="patchcore",
                    model_build_id=onnx_build_id,
                    device_name="cpu",
                    display_name="source-patchcore-override",
                    anomaly_thresholds_override={
                        "image_threshold": 0.73,
                        "pixel_threshold": 0.61,
                    },
                ),
                created_by="test-user",
            )

            # 3. 验证 compile_deployment_package 生成的 manifest 包含 metadata_file 与完整 SHA-256，不泄露本机 URI
            manifest, sources = compile_deployment_package(
                factory,
                storage,
                source_dep.deployment_instance_id,
                source_project_id,
            )
            assert manifest.model.task_type == "anomaly"
            assert manifest.inference.metadata_file == "anomaly-metadata"
            assert "anomaly-metadata" in sources
            meta_file_entry = next(f for f in manifest.files if f.key == "anomaly-metadata")
            assert meta_file_entry.owner == "version"
            assert meta_file_entry.file_type == "anomaly-metadata"
            assert len(meta_file_entry.sha256) == 64
            assert "anomaly_metadata_storage_uri" not in manifest.inference.model_options
            assert manifest.inference.model_options["anomaly_thresholds_override"] == {
                "image_threshold": 0.73,
                "pixel_threshold": 0.61,
            }

            # 验证契约拒绝缺少 metadata_file 的异常检测包
            bad_dict = manifest.model_dump(by_alias=True)
            bad_dict["inference"]["metadata_file"] = None
            with pytest.raises(ValueError, match="metadata_file"):
                ModelDeploymentPackage.model_validate(bad_dict)

            # 4. 通过 ModelDeploymentTransferService 完整执行导出 ZIP → 跨项目分析 → 提交导入
            transfer = ModelDeploymentTransferService(factory, storage)
            export_op = transfer.create(
                source_project_id,
                "export",
                deployment_id=source_dep.deployment_instance_id,
                actor="test-user",
            )
            assert transfer.run(export_op["operation_id"]) is True
            export_done = transfer.get(export_op["operation_id"])
            assert export_done["state"] == "completed", export_done
            exported_zip = storage.resolve(f"{transfer.root(export_done)}/package.zip")
            assert exported_zip.is_file()

            # 模拟把导出 ZIP 上传至目标项目的导入操作
            import_op = transfer.create(target_project_id, "import", actor="test-user")
            target_zip = storage.resolve(f"{transfer.root(import_op)}/package.zip")
            target_zip.parent.mkdir(parents=True, exist_ok=True)
            target_zip.write_bytes(exported_zip.read_bytes())
            transfer.uploaded(import_op["operation_id"])
            assert transfer.run(import_op["operation_id"]) is True

            analyzed = transfer.get(import_op["operation_id"])
            # 同库已有源 ID，默认 create_copy=False 时应报告 id_conflict (needs_attention)
            assert analyzed["state"] == "needs_attention", analyzed

            # 开启 create_copy=True 在目标项目创建独立部署副本
            transfer.analyze(import_op["operation_id"], ImportOptions(create_copy=True))
            assert transfer.run(import_op["operation_id"]) is True
            analyzed_copy = transfer.get(import_op["operation_id"])
            assert analyzed_copy["state"] == "ready", analyzed_copy

            transfer.commit(
                import_op["operation_id"],
                ImportOptions(
                    create_copy=True,
                    analysis_revision=analyzed_copy["analysis_revision"],
                    idempotency_key="idem-anomaly-transfer-001",
                ),
            )
            assert transfer.run(import_op["operation_id"]) is True
            import_done = transfer.get(import_op["operation_id"])
            assert import_done["state"] == "completed", import_done
            imported_dep_id = str(import_done["deployment_id"])
            assert imported_dep_id != source_dep.deployment_instance_id

            # 5. 验证导入后经公开 API 读到的锁定阈值摘要正确，且 DefaultAnomalyModelRuntime 推理完全一致
            imported_resp = client.get(
                f"/api/v1/models/anomaly/deployment-instances/{imported_dep_id}",
                headers=headers,
            )
            assert imported_resp.status_code == 200, imported_resp.text
            imported_body = imported_resp.json()
            assert imported_body["decision_threshold"] == pytest.approx(0.73)
            assert imported_body["pixel_threshold"] == pytest.approx(0.61)
            assert imported_body["threshold_override_active"] is True

            source_target = dep_service.resolve_inference_target(source_dep.deployment_instance_id)
            imported_target = dep_service.resolve_inference_target(imported_dep_id)
            imported_meta_uri = str(imported_target.model_config["anomaly_metadata_storage_uri"])
            assert imported_meta_uri.startswith(f"projects/{target_project_id}/models/imported/")
            imported_meta_obj = read_anomaly_artifact_metadata(storage.resolve(imported_meta_uri))
            assert imported_meta_obj.schema_version == "amvar.anomaly-artifact.v1"

            runtime = DefaultAnomalyModelRuntime()
            src_session = runtime.load_session(
                dataset_storage=storage,
                runtime_target=source_target,
            )
            dst_session = runtime.load_session(
                dataset_storage=storage,
                runtime_target=imported_target,
            )
            assert dst_session.session_info.decision_threshold == pytest.approx(0.73)
            assert dst_session.session_info.pixel_threshold == pytest.approx(0.61)
            assert dst_session.session_info.threshold_override_active is True

            probe_bytes = _png_bytes(_make_rgb(777, with_defect=True))
            src_out = src_session.predict(AnomalyPredictionRequest(input_image_bytes=probe_bytes))
            dst_out = dst_session.predict(AnomalyPredictionRequest(input_image_bytes=probe_bytes))
            assert dst_out.decision_threshold == pytest.approx(src_out.decision_threshold)
            assert dst_out.pixel_threshold == pytest.approx(src_out.pixel_threshold)
            assert abs(dst_out.anomaly_score - src_out.anomaly_score) <= 1e-6
            assert dst_out.is_anomalous == src_out.is_anomalous
    finally:
        factory.engine.dispose()


def test_anomalyvfm_option_a_deployment_package_export_import_and_isolated_inference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 AnomalyVFM 方案 A：轻量引用打包自动携带外部 safetensors，跨项目离线导入后脱离预置目录仍可一致推理。"""

    import torch

    from backend.service.application.models.anomaly import trainer as anomaly_trainer

    ctx = create_api_test_context(
        tmp_path,
        database_name="phase_b2_vfm_transfer.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    factory, storage = ctx.session_factory, ctx.dataset_storage
    headers = build_test_headers(
        scopes="models:read,models:write,datasets:read,datasets:write,tasks:read,tasks:write"
    )
    source_project_id = "project-1"
    target_project_id = "project-2"
    device_name = "cuda:0" if torch.cuda.is_available() else "cpu"

    try:
        zip_path = tmp_path / "vfm_transfer_ds.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("train/good/ok_0.png", _png_bytes(_make_rgb(1, size=128)))
            zf.writestr("test/good/ok_0.png", _png_bytes(_make_rgb(2, size=128)))

        imp = SqlAlchemyDatasetImportService(
            session_factory=factory,
            dataset_storage=storage,
        ).import_dataset(
            DatasetImportRequest(
                project_id=source_project_id,
                dataset_id="ds-vfm-transfer",
                package_file_name=zip_path.name,
                task_type="anomaly",
                format_type=None,
            ),
            package_file=BytesIO(zip_path.read_bytes()),
        )
        claiming_queue = TaskAttemptClaimingQueueBackend(
            queue_backend=ctx.queue_backend,
            session_factory=factory,
        )

        with ctx.client as client:
            train_resp = client.post(
                "/api/v1/models/anomaly/training-tasks",
                headers=headers,
                json={
                    "project_id": source_project_id,
                    "dataset_version_id": imp.dataset_version.dataset_version_id,
                    "model_type": "anomalyvfm",
                    "model_scale": "default",
                    "output_model_name": "transfer-anomalyvfm",
                    "execution": {
                        "max_epochs": 1,
                        "input_size": {"width": 128, "height": 128},
                        "batch": {"mode": "fixed", "size": 1},
                    },
                    "parameters": {
                        "runtime": {"device": device_name, "seed": 42},
                        "model": {"calibration_mode": "sigmoid_default"},
                    },
                },
            )
            assert train_resp.status_code == 202, train_resp.text
            train_task_id = train_resp.json()["task_id"]
            dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
            assert (
                AnomalyTrainingQueueWorker(
                    session_factory=factory,
                    dataset_storage=storage,
                    queue_backend=claiming_queue,
                ).run_once()
                is True
            )

            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                train_task = uow.tasks.get_task(train_task_id)
                assert train_task is not None and train_task.state == "succeeded"
                model_version_id = str(train_task.result["model_version_id"])
            finally:
                uow.close()

            # 1. 创建 PyTorch 源部署实例（AnomalyVFM 仅支持 PyTorch 直接部署）
            dep_service = SqlAlchemyAnomalyDeploymentService(
                session_factory=factory,
                dataset_storage=storage,
            )
            source_dep = dep_service.create_deployment_instance(
                AnomalyDeploymentInstanceCreateRequest(
                    project_id=source_project_id,
                    model_type="anomalyvfm",
                    model_version_id=model_version_id,
                    runtime_backend="pytorch",
                    device_name=device_name,
                    display_name="source-vfm-deploy",
                ),
                created_by="test-user",
            )
            source_target = dep_service.resolve_inference_target(source_dep.deployment_instance_id)
            assert source_target.runtime_artifact_path.stat().st_size < 64 * 1024

            # 2. 编译部署包清单并校验方案 A 外部权重条目
            manifest, sources = compile_deployment_package(
                factory,
                storage,
                source_dep.deployment_instance_id,
                source_project_id,
            )
            assert manifest.inference.external_weights_file == "anomaly-external-weights"
            assert "anomaly-external-weights" in sources
            ext_entry = next(f for f in manifest.files if f.key == "anomaly-external-weights")
            assert ext_entry.owner == "version"
            assert ext_entry.path == "anomalyvfm_weights.safetensors"
            assert ext_entry.file_type == "anomaly-external-weights"
            assert ext_entry.byte_size > 100 * 1024 * 1024
            assert "anomaly_external_weights_storage_uri" not in manifest.inference.model_options

            # 校验契约拒绝 external_weights_file 归属错误
            bad_dict = manifest.model_dump(by_alias=True)
            bad_dict["inference"]["external_weights_file"] = "missing-key"
            with pytest.raises(ValueError, match="missing-key"):
                ModelDeploymentPackage.model_validate(bad_dict)

            # 3. 执行完整 ZIP 导出 → 跨项目分析 → 提交导入
            transfer = ModelDeploymentTransferService(factory, storage)
            export_op = transfer.create(
                source_project_id,
                "export",
                deployment_id=source_dep.deployment_instance_id,
                actor="test-user",
            )
            assert transfer.run(export_op["operation_id"]) is True
            export_done = transfer.get(export_op["operation_id"])
            assert export_done["state"] == "completed", export_done
            exported_zip = storage.resolve(f"{transfer.root(export_done)}/package.zip")
            assert exported_zip.is_file()

            import_op = transfer.create(target_project_id, "import", actor="test-user")
            target_zip = storage.resolve(f"{transfer.root(import_op)}/package.zip")
            target_zip.parent.mkdir(parents=True, exist_ok=True)
            # 移动而非复制以节省 1.2GB 磁盘 I/O
            exported_zip.replace(target_zip)
            transfer.uploaded(import_op["operation_id"])
            assert transfer.run(import_op["operation_id"]) is True
            transfer.analyze(import_op["operation_id"], ImportOptions(create_copy=True))
            assert transfer.run(import_op["operation_id"]) is True
            analyzed_copy = transfer.get(import_op["operation_id"])
            assert analyzed_copy["state"] == "ready", analyzed_copy

            transfer.commit(
                import_op["operation_id"],
                ImportOptions(
                    create_copy=True,
                    analysis_revision=analyzed_copy["analysis_revision"],
                    idempotency_key="idem-vfm-transfer-001",
                ),
            )
            assert transfer.run(import_op["operation_id"]) is True
            import_done = transfer.get(import_op["operation_id"])
            assert import_done["state"] == "completed", import_done
            imported_dep_id = str(import_done["deployment_id"])

            # 4. 校验导入后模型外部权重已独立落盘，且脱离本机默认预置目录仍能正常推理并结果一致
            imported_target = dep_service.resolve_inference_target(imported_dep_id)
            imported_ext_uri = str(
                imported_target.model_config["anomaly_external_weights_storage_uri"]
            )
            assert imported_ext_uri.startswith(f"projects/{target_project_id}/models/imported/")
            assert imported_ext_uri.endswith("/anomalyvfm_weights.safetensors")
            assert storage.resolve(imported_ext_uri).is_file()

            runtime = DefaultAnomalyModelRuntime()
            probe_bytes = _png_bytes(_make_rgb(888, with_defect=True, size=128))
            src_session = runtime.load_session(
                dataset_storage=storage,
                runtime_target=source_target,
            )
            src_out = src_session.predict(AnomalyPredictionRequest(input_image_bytes=probe_bytes))
            del src_session
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            # 切断对本机默认 data/files/models/pretrained/anomaly 目录的回退，验证离线自包含运行
            orig_resolver = anomaly_trainer.resolve_zero_shot_external_weights_path

            def _isolated_resolver(
                *,
                checkpoint_path: Path,
                payload: dict[str, object],
                explicit_weights_path: Path | None = None,
                storage_root: Path | None = None,
            ) -> Path:
                stripped = dict(payload)
                stripped["external_weights_relative_path"] = "nonexistent/should_not_use_default.safetensors"
                return orig_resolver(
                    checkpoint_path=checkpoint_path,
                    payload=stripped,
                    explicit_weights_path=explicit_weights_path,
                    storage_root=storage_root,
                )

            monkeypatch.setattr(
                anomaly_trainer,
                "resolve_zero_shot_external_weights_path",
                _isolated_resolver,
            )

            dst_session = runtime.load_session(
                dataset_storage=storage,
                runtime_target=imported_target,
            )
            dst_out = dst_session.predict(AnomalyPredictionRequest(input_image_bytes=probe_bytes))
            assert abs(dst_out.anomaly_score - src_out.anomaly_score) <= 1e-5
            assert dst_out.is_anomalous == src_out.is_anomalous
    finally:
        factory.engine.dispose()
