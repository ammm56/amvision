"""重标定只运行已有权重的验证前向，沿用训练队列和版本登记。"""

import json
from contextlib import closing
from dataclasses import replace
from time import monotonic

from backend.service.application.anomaly_decision import require_anomaly_label
from backend.service.application.datasets.content import (
    content_access,
    require_revision,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

from .artifact_metadata import (
    AnomalyActiveThresholds,
    read_anomaly_artifact_metadata,
    write_anomaly_artifact_metadata,
)
from .evaluation_task_service import resolve_anomaly_source


def calibration_dataset(unit, project_id, dataset_version_id):
    """提交、执行和应用包预检只接受有正常图的显式验证集。"""
    dataset = unit.datasets.get_dataset_version(dataset_version_id)
    if not dataset or dataset.project_id != project_id:
        raise ResourceNotFoundError("找不到当前项目的标定数据集版本")
    if dataset.task_type != "anomaly":
        raise InvalidRequestError("重标定需要异常检测数据集版本")
    samples = tuple(s for s in dataset.samples if s.split == "val")
    labels = [
        require_anomaly_label(s.metadata.get("sample_media", {}), s.sample_id)
        for s in samples
    ]
    if "normal" not in labels:
        raise InvalidRequestError(
            "重标定需要验证集（val）中至少一张正常图片，不使用训练集或测试集"
        )
    return replace(dataset, samples=samples)


def _source(service, project_id, model_version_id, dataset_version_id):
    """提交和执行时分别检查项目权限范围、源文件和明确的 val 划分。"""
    storage = service.dataset_storage
    with closing(
        SqlAlchemyUnitOfWork(service.session_factory.create_session())
    ) as unit:
        version, model, checkpoint, meta = resolve_anomaly_source(
            unit, storage, project_id, model_version_id
        )
        dataset = calibration_dataset(unit, project_id, dataset_version_id)
    metadata = read_anomaly_artifact_metadata(
        storage.resolve_filesystem_path(meta.storage_uri)
    )
    if (model.model_type, model.model_scale) != (
        metadata.model_type,
        metadata.model_scale,
    ):
        raise InvalidRequestError("模型标定信息与登记的算法或规格不符")
    return model, checkpoint.storage_uri, metadata, dataset, version.metadata.get("checkpoint_sha256")


def calibration_spec(service, project_id, model_version_id, dataset_version_id):
    """锁定来源版本和数据修订，输入契约一律取自原模型。"""
    model, _, meta, dataset, _ = _source(
        service, project_id, model_version_id, dataset_version_id
    )
    return {
        "operation": "recalibrate",
        "task_type": "anomaly",
        "model_type": model.model_type,
        "model_scale": model.model_scale,
        "model_version_id": model_version_id,
        "output_model_name": model.model_name,
        "dataset_version_id": dataset_version_id,
        "content_revision": dataset.metadata.get("content_revision", ""),
        "dataset_export_id": None,
        "dataset_export_manifest_key": None,
        "input_size": meta.to_model_input_spec().spatial_size.to_payload(),
        "training_mode": meta.training_mode,
        "split_name": "val",
    }


def run_recalibration(service, project_id, spec, prefix, progress, cancelled):
    """只读源版本，复制实际参与前向的权重，新版标定参数独立保存。"""
    import numpy as np

    from .dataset_loader import (
        AnomalyPreflightResult,
        AnomalyTorchDataset,
        load_anomaly_samples_from_dataset_version,
    )
    from .postprocessor import calibrate_anomaly_outputs, summarize_calibration
    from .trainer import (
        AnomalyTrainingOutcome,
        _predict_dataset_raw,
        _predict_tiled_samples_raw,
        load_anomaly_torch_checkpoint,
        resolve_torch_device,
        verify_file_sha256,
    )

    start = monotonic()
    storage = service.dataset_storage
    version_id = spec["dataset_version_id"]
    device = resolve_torch_device("cpu")
    scores, maps, labels, masks = [], [], [], []
    with content_access(storage, version_id):
        model, key, meta, dataset, expected_sha256 = _source(
            service, project_id, spec["model_version_id"], version_id
        )
        require_revision(dataset, spec["content_revision"])
        if model.model_name != spec["output_model_name"]:
            raise InvalidRequestError("源模型名称已变化，请重新提交标定")
        samples = load_anomaly_samples_from_dataset_version(dataset, storage).val
        if cancelled():
            raise InterruptedError("重标定已取消")
        checkpoint_key = f"{prefix}/model_checkpoint.pt"
        storage.copy_object(key, checkpoint_key)
        checkpoint = storage.resolve_filesystem_path(checkpoint_key)
        if expected_sha256:
            verify_file_sha256(checkpoint, expected_sha256)
        network, payload = load_anomaly_torch_checkpoint(
            checkpoint,
            device=device,
            storage_root=storage.root_dir,
        )
        crop = meta.center_crop.model_dump(mode="json") if meta.center_crop else None
        if (
            payload["model_type"],
            payload["model_scale"],
            payload["input_spec"],
            payload.get("center_crop"),
        ) != (meta.model_type, meta.model_scale, meta.input_spec, crop):
            raise InvalidRequestError("源权重与标定元数据的输入契约不一致")
        input_spec = meta.to_model_input_spec()
        for i, item in enumerate(samples):
            if cancelled():
                raise InterruptedError("重标定已取消")
            if i % max(1, len(samples) // 20) == 0:
                progress(
                    "calibrating",
                    5 + 85 * i / len(samples),
                    {"completed": i, "total": len(samples)},
                )
            if meta.tiling:
                raw = _predict_tiled_samples_raw(
                    network,
                    (item,),
                    input_spec=input_spec,
                    tiling=meta.tiling,
                    device=device,
                    batch_size=1,
                )
            else:
                validation = AnomalyTorchDataset(
                    (item,), input_spec=input_spec, center_crop=meta.center_crop
                )
                raw = _predict_dataset_raw(
                    network, validation, device=device, batch_size=1
                )
            for dest, values in zip((scores, maps, labels, masks), raw, strict=True):
                dest.extend(values)
    progress("calibrating", 92, {"completed": len(samples), "total": len(samples)})
    raw_calibration = calibrate_anomaly_outputs(
        raw_scores=scores,
        raw_maps=maps,
        labels=labels,
        pixel_masks=masks,
        validation_split_used="val",
        normal_quantile=meta.raw_calibration.normal_quantile or 0.99,
        spatial_support=bool(payload["model_init_kwargs"].get("spatial_support")),
        conditional_localization=meta.model_type == "patchcore"
        and meta.tiling is None
        and (not any(labels) or any(m is not None and np.any(m) for m in masks)),
    )
    updated = meta.model_copy(
        update={
            "raw_calibration": raw_calibration,
            "active_thresholds": AnomalyActiveThresholds(updated_from="recalibration"),
        }
    )
    summary = summarize_calibration(scores, labels, raw_calibration)
    summary["localization"] = raw_calibration.localization
    if summary["normal_upper_bound"]:
        highest = samples[int(np.argmax(scores))]
        summary.update(
            normal_max_sample_id=highest.sample_id,
            normal_max_file=highest.image_path.name,
        )
    warnings = () if any(labels) else ("验证集仅含正常样本，无法估计漏检率。",)
    preflight = AnomalyPreflightResult(
        (),
        samples,
        "val",
        0,
        warnings,
        {
            "validation_split_used": "val",
            "val_sample_count": len(samples),
            "val_anomaly_count": sum(labels),
            "val_normal_count": len(labels) - sum(labels),
        },
    )
    metrics = {
        "recalibration": {
            "operation": "recalibrate",
            "source_model_version_id": spec["model_version_id"],
            "calibration_revision": spec["content_revision"],
        },
        "calibration_sample_ids": [s.sample_id for s in samples],
        "preflight": preflight.summary,
        "fit_metrics": {"calibration_summary": summary},
        "raw_calibration": raw_calibration.model_dump(mode="json"),
        "active_thresholds": updated.active_thresholds.model_dump(mode="json"),
        "device": str(device),
        "warnings": warnings,
    }
    metadata_path = write_anomaly_artifact_metadata(
        checkpoint.with_name("metadata.json"), updated
    )
    metrics_path = checkpoint.with_name("training_metrics.json")
    metrics_path.write_text(json.dumps(metrics, ensure_ascii=False), encoding="utf8")
    return AnomalyTrainingOutcome(
        checkpoint,
        metadata_path,
        metrics_path,
        updated,
        metrics,
        preflight,
        monotonic() - start,
        warnings,
    )
