"""从项目指定的训练版本和原数据集取样，比较 PyTorch 和正式转换运行时的 FP32 输出。"""

import json
import math
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from backend.service.application.runtime.contracts.detection.prediction import (
    DetectionPredictionRequest,
)
from backend.service.application.runtime.tasks.detection_model_runtime import (
    DefaultDetectionModelRuntime,
)
from tests.integration import test_non_detection_runtime_backend_smoke_matrix as matrix
from tests.integration.test_classification_conversion_publication_chain import (
    _copy_training_version,
)


def _mask(result, instance):
    """按返回轮廓还原图像分辨率下的掩膜。"""
    mask = np.zeros((result.image_height, result.image_width), np.uint8)
    for polygon in instance.segments:
        cv2.fillPoly(mask, [np.rint(polygon).astype(np.int32)], 1)
    return mask


def _compare(task, ref, output):
    """按类别和框匹配实例，忽略同分实例的返回次序。"""
    assert (ref.image_width, ref.image_height) == (
        output.image_width,
        output.image_height,
    )
    if task == "classification":
        assert [(c.class_id, c.class_name) for c in ref.categories] == [
            (c.class_id, c.class_name) for c in output.categories
        ]
        return [
            abs(a.probability - b.probability)
            for a, b in zip(ref.categories, output.categories, strict=True)
        ]
    field = "detections" if task == "detection" else "instances"
    rows = list(getattr(output, field))
    assert len(rows) == len(getattr(ref, field))
    differences = []
    for a in getattr(ref, field):
        matches = [
            b for b in rows if b.class_id == a.class_id and b.class_name == a.class_name
        ]
        assert matches
        b = min(
            matches, key=lambda x: np.linalg.norm(np.subtract(x.bbox_xyxy, a.bbox_xyxy))
        )
        rows.remove(b)
        np.testing.assert_allclose(a.bbox_xyxy, b.bbox_xyxy, atol=1, rtol=0)
        differences.append(abs(a.score - b.score))
        if task == "obb":
            np.testing.assert_allclose(
                a.bbox_xywhr[:4], b.bbox_xywhr[:4], atol=1, rtol=0
            )
            assert (
                abs(math.remainder(a.bbox_xywhr[-1] - b.bbox_xywhr[-1], math.pi))
                <= 0.01
            )
        if task == "pose":
            assert a.keypoints and a.kpt_shape == b.kpt_shape
            for x, y in zip(a.keypoints, b.keypoints, strict=True):
                np.testing.assert_allclose([x.x, x.y], [y.x, y.y], atol=1, rtol=0)
                assert (x.confidence is None) == (y.confidence is None)
                if x.confidence is not None:
                    differences.append(abs(x.confidence - y.confidence))
        if task == "segmentation":
            left, right = _mask(ref, a), _mask(output, b)
            assert (left | right).any() and (left & right).sum() / (
                left | right
            ).sum() >= 0.99
    return differences


def _predict(runtime, target, storage, requests):
    """一个会话按固定顺序处理输入，释放资源后再切换后端。"""
    session = runtime.load_session(dataset_storage=storage, runtime_target=target)
    try:
        return [session.predict(r) for r in requests]
    finally:
        if hasattr(session, "close"):
            session.close()


def _segmentation_probe(factory, storage, checkpoint):
    """单独登记 YOLO11n-seg 的 80 类预置权重，专测掩膜还原，不参与原模型的质量统计。"""
    from backend.service.domain.models.model_input_spec import (
        SpatialSize,
        build_yolo_model_input_spec,
    )

    size = SpatialSize(width=320, height=320)
    labels = [str(i) for i in range(80)]
    with Path(checkpoint).open("rb") as stream:
        storage.write_stream("probe/model.pt", stream)
    storage.write_text("probe/labels.txt", "\n".join(labels) + "\n")
    return matrix.SqlAlchemyYolo11ModelService(
        session_factory=factory
    ).register_training_output(
        matrix.TrainingOutputRegistration(
            project_id="project-1",
            training_task_id="positive",
            model_name="positive",
            model_scale="nano",
            task_type="segmentation",
            dataset_version_id="probe",
            checkpoint_file_id="probe-weight",
            checkpoint_file_uri="probe/model.pt",
            labels_file_id="probe-labels",
            labels_file_uri="probe/labels.txt",
            metadata={
                "category_names": labels,
                "input_size": size.to_payload(),
                "model_input_spec": build_yolo_model_input_spec(
                    spatial_size=size, task_type="segmentation"
                ).to_payload(),
            },
        )
    )


@pytest.mark.parametrize(
    "task", ["classification", "detection", "pose", "obb", "segmentation", "mask-probe"]
)
@pytest.mark.parametrize("backend", ["onnxruntime", "openvino", "tensorrt"])
def test_real_yolo11_fp32(tmp_path, task, backend):
    """只读原项目，注册和转换限于临时测试库。"""
    probe = task == "mask-probe"
    if probe:
        task = "segmentation"
        checkpoint = os.getenv("AMVAR_SEGMENTATION_PROBE")
        if not checkpoint:
            pytest.skip("未提供补测用的 YOLO11n-seg 预训练权重")
    version = json.loads(os.getenv("AMVAR_PARITY_VERSIONS", "{}")).get(task)
    if not version:
        pytest.skip("未指定项目训练版本")
    factory = matrix._create_session_factory()
    storage = matrix._create_dataset_storage(tmp_path)
    try:
        vid, labels, _, samples = _copy_training_version(
            factory, storage, version, task_type=task, sample_limit=5
        )
        if task == "detection":
            spec = matrix._build_yolo_model_smoke_spec(
                task_type=task,
                model_type="yolo11",
                runtime_cls=DefaultDetectionModelRuntime,
                category_names=labels,
            )
            requests = [
                DetectionPredictionRequest(
                    score_threshold=0.01,
                    save_result_image=False,
                    input_image_bytes=s.read_bytes(),
                )
                for s in samples
            ]
        else:
            spec = next(
                s
                for s in matrix._SMOKE_SPECS
                if s.task_type == task and s.model_type == "yolo11"
            )
            requests = [
                matrix._build_prediction_request(spec=spec, image_bytes=s.read_bytes())
                for s in samples
            ]
        if probe:
            vid = _segmentation_probe(factory, storage, checkpoint)
            requests = [
                matrix.SegmentationPredictionRequest(
                    score_threshold=0.25,
                    mask_threshold=0.5,
                    save_result_image=False,
                    input_image_bytes=s.read_bytes(),
                )
                for s in samples
            ]
        source = spec.runtime_resolver_cls(
            session_factory=factory, dataset_storage=storage
        ).resolve_target(
            matrix.RuntimeTargetResolveRequest(
                project_id="project-1",
                model_version_id=vid,
                runtime_backend="pytorch",
                device_name="cpu",
            )
        )
        reference = _predict(spec.runtime_cls(), source, storage, requests)
        assert all(r.runtime_session_info.backend_name == "pytorch" for r in reference)
        target = matrix._build_runtime_target_from_conversion(
            session_factory=factory,
            dataset_storage=storage,
            spec=spec,
            model_version_id=vid,
            target_format=matrix._TARGET_FORMAT_BY_BACKEND[backend],
            runtime_backend=backend,
        )
        results = _predict(spec.runtime_cls(), target, storage, requests)
        assert all(r.runtime_session_info.backend_name == backend for r in results)
        errors = [
            e
            for a, b in zip(reference, results, strict=True)
            for e in _compare(task, a, b)
        ]
        print(
            "parity",
            "mask-probe" if probe else task,
            backend,
            len(samples),
            len(errors),
            max(errors, default=None),
            flush=True,
        )
        if not errors and not probe:
            pytest.skip("参考与目标均无实例，未验收定位结果，需补测有效样本")
        assert errors and all(e <= 0.001 for e in errors)
    finally:
        factory.engine.dispose()


def _project_store():
    """读取本机开发库和文件根目录，调用方只读现有版本。"""
    config = json.loads(
        (Path(__file__).resolve().parents[2] / "config/backend-service.json").read_text(
            "utf8"
        )
    )
    return (
        matrix.SessionFactory(matrix.DatabaseSettings(**config["database"])),
        matrix.LocalDatasetStorage(
            matrix.DatasetStorageSettings(**config["dataset_storage"])
        ),
    )


def test_replay_patchcore_normal_calibration():
    """从已登记权重和原任务复算纯正常标定，测试集与拟合样本均不得参与。"""
    vid = os.getenv("AMVAR_PATCHCORE_CALIBRATION_VERSION")
    if not vid:
        pytest.skip("未指定真实 PatchCore 训练版本")
    from contextlib import closing

    import torch

    from backend.service.application.datasets.content import content_access
    from backend.service.application.models.anomaly.artifact_metadata import (
        read_anomaly_artifact_metadata,
    )
    from backend.service.application.models.anomaly.dataset_loader import (
        AnomalyTorchDataset,
        inspect_anomaly_training_dataset,
        load_anomaly_samples_from_dataset_version,
    )
    from backend.service.application.models.anomaly.postprocessor import (
        calibrate_anomaly_outputs,
    )
    from backend.service.application.models.anomaly.trainer import (
        _predict_dataset_raw,
        load_anomaly_torch_checkpoint,
    )
    from backend.service.domain.files.anomaly_model_file_types import (
        ANOMALY_MODEL_FILE_TYPES as types,
    )
    from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork

    factory, storage = _project_store()
    try:
        with closing(SqlAlchemyUnitOfWork(factory.create_session())) as unit:
            version = unit.models.get_model_version(vid)
            task = unit.tasks.get_task(version.training_task_id)
            files = {
                f.file_type: storage.resolve_filesystem_path(f.storage_uri)
                for f in unit.model_files.list_model_files(model_version_id=vid)
            }
        spec = task.task_spec
        assert (
            spec["model_type"] == "patchcore"
            and spec["dataset_version_id"] == version.dataset_version_id
        )
        opts = spec["extra_options"]
        metadata = read_anomaly_artifact_metadata(files[types.metadata_file_type])
        assert (
            metadata.tiling is None
            and metadata.raw_calibration.validation_split_used == "train_split"
        )
        metrics = json.loads(files[types.training_metrics_file_type].read_text("utf8"))
        model, payload = load_anomaly_torch_checkpoint(
            files[types.checkpoint_file_type], device="cpu"
        )
        with content_access(storage, version.dataset_version_id):
            with closing(SqlAlchemyUnitOfWork(factory.create_session())) as unit:
                dataset = unit.datasets.get_dataset_version(version.dataset_version_id)
            assert task.project_id == dataset.project_id
            bundle = load_anomaly_samples_from_dataset_version(dataset, storage)
            split = inspect_anomaly_training_dataset(
                bundle,
                model_type=spec["model_type"],
                seed=opts["seed"],
                val_split_ratio=opts["val_split_ratio"],
                val_fallback_strategy=opts["val_fallback_strategy"],
            )
            assert split.validation_split_used == "train_split"
            assert len(split.val_samples) == metrics["preflight"]["val_sample_count"]
            excluded = {s.sample_id for s in (*split.train_samples, *bundle.test)}
            assert all(
                not s.is_anomaly and s.sample_id not in excluded
                for s in split.val_samples
            )
            validation = AnomalyTorchDataset(
                split.val_samples,
                input_spec=metadata.to_model_input_spec(),
                center_crop=metadata.center_crop,
            )
            scores, maps, labels, masks = _predict_dataset_raw(
                model,
                validation,
                device=torch.device("cpu"),
                batch_size=min(16, metrics["batch_resolution"]["batch_size"]),
            )
        highest = split.val_samples[int(np.argmax(scores))]
        assert (
            highest.sample_id
            == metrics["fit_metrics"]["calibration_summary"]["normal_max_sample_id"]
        )
        replay = calibrate_anomaly_outputs(
            raw_scores=scores,
            raw_maps=maps,
            labels=labels,
            pixel_masks=masks,
            validation_split_used=split.validation_split_used,
            normal_quantile=opts["normal_quantile"],
            spatial_support=payload["model_init_kwargs"]["spatial_support"],
            conditional_localization=True,
        )
        print(
            "calibration",
            len(scores),
            replay.raw_image_threshold,
            replay.raw_pixel_threshold,
        )
        for name, expected in metadata.raw_calibration.model_dump().items():
            if isinstance(expected, float):
                expected = pytest.approx(expected, abs=1e-5, rel=1e-5)
            assert getattr(replay, name) == expected, name
    finally:
        factory.engine.dispose()


def test_real_patchcore_fp32():
    """对同一来源版本的全部测试图核对异常判定、得分以及像素区域。"""
    build_id = json.loads(os.getenv("AMVAR_PARITY_VERSIONS", "{}")).get("anomaly")
    if not build_id:
        pytest.skip("未指定项目 PatchCore 构建")
    from backend.service.application.datasets.content import content_key
    from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
        SqlAlchemyAnomalyModelService,
    )
    from backend.service.application.runtime.anomaly.runtime import (
        DefaultAnomalyModelRuntime,
    )
    from backend.service.application.runtime.contracts.anomaly.prediction import (
        AnomalyPredictionRequest,
    )
    from backend.service.application.runtime.targets.anomaly import (
        SqlAlchemyAnomalyRuntimeTargetResolver,
    )
    from backend.service.infrastructure.persistence.dataset_repository import (
        SqlAlchemyDatasetVersionRepository,
    )

    factory, storage = _project_store()
    try:
        service = SqlAlchemyAnomalyModelService(factory, model_type="patchcore")
        build = service.get_model_build(build_id)
        assert (
            build.runtime_backend == "onnxruntime" and build.runtime_precision == "fp32"
        )
        version = service.get_model_version(build.source_model_version_id)
        with factory.create_session() as session:
            dataset = SqlAlchemyDatasetVersionRepository(session).get_dataset_version(
                version.dataset_version_id
            )
        root = content_key(
            dataset.project_id,
            dataset.dataset_id,
            dataset.dataset_version_id,
            dataset.metadata,
        )
        samples = [s for s in dataset.samples if s.split == "test"]
        assert samples
        resolver = SqlAlchemyAnomalyRuntimeTargetResolver(
            session_factory=factory, dataset_storage=storage, model_type="patchcore"
        )

        def run(**source):
            target = resolver.resolve_target(
                matrix.RuntimeTargetResolveRequest(
                    project_id=dataset.project_id, device_name="cpu", **source
                )
            )
            assert target.model_version_id == build.source_model_version_id

            def images():
                for s in samples:
                    path = storage.resolve(f"{root}/{s.metadata['image_object_key']}")
                    assert path.is_relative_to(storage.resolve(root))
                    yield AnomalyPredictionRequest(input_image_bytes=path.read_bytes())

            return _predict(DefaultAnomalyModelRuntime(), target, storage, images())

        reference = run(
            model_version_id=version.model_version_id, runtime_backend="pytorch"
        )
        outputs = run(model_build_id=build_id, runtime_backend="onnxruntime")
        errors = []
        heatmap_errors = []
        overlaps = []
        mismatches = []
        for s, a, b in zip(samples, reference, outputs, strict=True):
            assert a.verdict == b.verdict and a.is_anomalous == b.is_anomalous, s.sample_id
            assert (a.decision_threshold, a.pixel_threshold) == (
                b.decision_threshold,
                b.pixel_threshold,
            )
            errors.append(abs(a.anomaly_score - b.anomaly_score))
            # 两端均为原图尺寸的 8 位灰度热图，比较原始图层，避免预览叠色掩盖误差。
            heatmaps = [
                cv2.imdecode(np.frombuffer(x.heatmap_png_bytes, np.uint8), cv2.IMREAD_GRAYSCALE)
                for x in (a, b)
            ]
            assert all(h.shape == (a.image_height, a.image_width) for h in heatmaps), s.sample_id
            heatmap_errors.append(int(cv2.absdiff(*heatmaps).max()))
            assert heatmap_errors[-1] <= 1, s.sample_id
            left, right = [
                cv2.imdecode(np.frombuffer(x.mask_png_bytes, np.uint8), 0) > 0
                for x in (a, b)
            ]
            if (left | right).any():
                overlaps.append((left & right).sum() / (left | right).sum())
            if a.is_anomalous != (s.metadata["sample_media"]["label"] != "normal"):
                mismatches.append((s.sample_id, a.verdict))
        print(
            "anomaly",
            build.source_model_version_id,
            build_id,
            len(samples),
            max(errors),
            max(heatmap_errors),
            min(overlaps, default=None),
            mismatches,
            flush=True,
        )
        assert max(errors) <= 0.001 and overlaps and min(overlaps) >= 0.99
    finally:
        factory.engine.dispose()
