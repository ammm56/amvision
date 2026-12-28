"""数据集导出最小行为测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.contracts.datasets.dataset_formats import (
    DOTA_OBB_DATASET_FORMAT,
    IMAGENET_CLASSIFICATION_DATASET_FORMAT,
    YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    YOLO_OBB_DATASET_FORMAT,
    YOLO_POSE_DATASET_FORMAT,
)
from backend.contracts.datasets.exports.coco_detection_export import (
    COCO_DETECTION_DATASET_FORMAT,
)
from backend.contracts.datasets.exports.coco_instance_segmentation_export import (
    COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
)
from backend.contracts.datasets.exports.voc_detection_export import (
    VOC_DETECTION_DATASET_FORMAT,
)
from backend.service.application.auth.default_local_auth_seeder import (
    DEFAULT_LOCAL_AUTH_USERNAME,
)
from backend.service.application.datasets.exports import (
    DatasetExportRequest,
    SqlAlchemyDatasetExporter,
)
from backend.service.application.datasets.tasks import (
    DATASET_EXPORT_QUEUE_NAME,
    SqlAlchemyDatasetExportTaskService,
)
from backend.service.application.models.yolo11_core.training.obb_manifest import (
    load_yolo11_obb_training_manifest,
)
from backend.service.application.models.yolo26_core.training.obb_manifest import (
    load_yolo26_obb_training_manifest,
)
from backend.service.application.models.yolov8_core.training.obb_execution import (
    _load_obb_manifest,
)
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.application.tasks.task_service import SqlAlchemyTaskService
from backend.service.domain.datasets.dataset_version import (
    ClassificationAnnotation,
    DatasetCategory,
    DatasetSample,
    DatasetVersion,
    DetectionAnnotation,
    InstanceSegmentationAnnotation,
    ObbAnnotation,
    PoseAnnotation,
)
from backend.service.domain.tasks.yolox_task_specs import YoloXTrainingTaskSpec
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from backend.service.infrastructure.persistence.base import Base
from backend.service.infrastructure.queue.local_file import (
    LocalFileQueueBackend,
    LocalFileQueueSettings,
)
from backend.workers.datasets.dataset_export_queue_worker import (
    DatasetExportQueueWorker,
)
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend


@pytest.mark.parametrize("missing", [True, False])
def test_full_export_identifies_bad_sample(tmp_path, missing):
    """全量导出也要指出源图片问题，不能把空文件写入结果。"""
    from backend.service.application.errors import InvalidRequestError
    from tests.test_dataset_export_api import _build_dataset_version

    version = _build_dataset_version(dataset_version_id="broken")
    exporter, storage = _create_exporter_with_storage(tmp_path, version)
    sample = version.samples[0]
    source = next(storage.root_dir.rglob(sample.file_name))
    if missing:
        source.unlink()
    else:
        source.write_bytes(b"")
    with pytest.raises(InvalidRequestError) as error:
        exporter.export_dataset(
            DatasetExportRequest(version.project_id, version.dataset_id, version.dataset_version_id)
        )
    for part in (sample.sample_id, sample.split, sample.file_name):
        assert part in str(error.value)


def test_export_dataset_generates_minimal_coco_detection_payload(tmp_path: Path) -> None:
    """验证数据集导出会生成最小 COCO detection payload。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-1",
        dataset_id="dataset-1",
        project_id="project-1",
        task_type="detection",
        categories=(
            DatasetCategory(category_id=0, name="bolt"),
            DatasetCategory(category_id=1, name="nut"),
        ),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="train-1.jpg",
                width=1280,
                height=720,
                split="train",
                annotations=(
                    DetectionAnnotation(
                        annotation_id="ann-1",
                        category_id=0,
                        bbox_xywh=(10.0, 20.0, 30.0, 40.0),
                    ),
                ),
            ),
            DatasetSample(
                sample_id="sample-2",
                image_id=2,
                file_name="val-1.jpg",
                width=1280,
                height=720,
                split="val",
            ),
            DatasetSample(
                sample_id="sample-3",
                image_id=3,
                file_name="test-1.jpg",
                width=1280,
                height=720,
                split="test",
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-1",
            dataset_version_id="dataset-version-1",
            include_test_split=False,
        )
    )

    assert export_result.sample_count == 2
    assert export_result.split_names == ("train", "val")
    assert export_result.category_names == ("bolt", "nut")
    assert export_result.dataset_export_id is not None
    assert export_result.export_path is not None
    assert export_result.manifest_object_key == f"{export_result.export_path}/manifest.json"
    assert export_result.format_manifest is not None
    assert export_result.format_manifest.splits[0].image_root == f"{export_result.export_path}/images/train"
    assert export_result.format_manifest.splits[0].annotation_file == f"{export_result.export_path}/annotations/instances_train.json"
    train_payload = export_result.annotation_payloads_by_split["train"]
    assert train_payload.images[0].file_name == "train-1.jpg"
    assert train_payload.annotations[0].bbox_xywh == (10.0, 20.0, 30.0, 40.0)
    assert train_payload.annotations[0].area == 1200.0
    assert tuple(category.name for category in train_payload.categories) == ("bolt", "nut")

    manifest_payload = json.loads(
        dataset_storage.resolve(export_result.manifest_object_key).read_text(encoding="utf-8")
    )
    train_annotation_payload = json.loads(
        dataset_storage.resolve(
            f"{export_result.export_path}/annotations/instances_train.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest_payload["dataset_version_id"] == "dataset-version-1"
    assert train_annotation_payload["annotations"][0]["bbox"] == [10.0, 20.0, 30.0, 40.0]
    assert dataset_storage.resolve(f"{export_result.export_path}/images/train/train-1.jpg").is_file()
    assert dataset_storage.resolve(f"{export_result.export_path}/images/val/val-1.jpg").is_file()


def test_export_dataset_supports_custom_prefix_and_test_split(tmp_path: Path) -> None:
    """验证数据集导出支持自定义输出前缀并保留 test split。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-2",
        dataset_id="dataset-2",
        project_id="project-1",
        task_type="detection",
        categories=(DatasetCategory(category_id=0, name="gear"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="test-1.jpg",
                width=640,
                height=480,
                split="test",
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-2",
            dataset_version_id="dataset-version-2",
            output_object_prefix="task-runs/training/task-1/dataset-export",
            include_test_split=True,
        )
    )

    assert export_result.sample_count == 1
    assert export_result.split_names == ("test",)
    assert export_result.dataset_export_id is None
    assert export_result.export_path == "task-runs/training/task-1/dataset-export"
    assert export_result.manifest_object_key == "task-runs/training/task-1/dataset-export/manifest.json"
    assert export_result.format_manifest is not None
    assert export_result.format_manifest.splits[0].annotation_file == "task-runs/training/task-1/dataset-export/annotations/instances_test.json"
    assert dataset_storage.resolve(export_result.manifest_object_key).is_file()
    assert dataset_storage.resolve("task-runs/training/task-1/dataset-export/images/test/test-1.jpg").is_file()


def test_export_dataset_generates_zero_based_voc_layout_and_xml(tmp_path: Path) -> None:
    """验证 VOC 导出使用项目默认 0-based、右下 exclusive 坐标。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-voc-1",
        dataset_id="dataset-voc-1",
        project_id="project-1",
        task_type="detection",
        categories=(DatasetCategory(category_id=0, name="bolt"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="train-1.jpg",
                width=320,
                height=240,
                split="train",
                annotations=(
                    DetectionAnnotation(
                        annotation_id="ann-1",
                        category_id=0,
                        bbox_xywh=(10.0, 20.0, 30.0, 40.0),
                    ),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-voc-1",
            dataset_version_id="dataset-version-voc-1",
            format_id=VOC_DETECTION_DATASET_FORMAT,
            include_test_split=False,
        )
    )

    assert export_result.format_id == VOC_DETECTION_DATASET_FORMAT
    assert export_result.split_names == ("train",)
    assert export_result.sample_count == 1
    assert export_result.export_path is not None
    assert export_result.format_manifest is not None

    train_payload = export_result.annotation_payloads_by_split["train"]
    assert train_payload.documents[0].file_name == "sample-1.jpg"
    assert train_payload.documents[0].annotation_relative_path == "Annotations/sample-1.xml"
    assert train_payload.documents[0].objects[0].bbox_xyxy == (10, 20, 40, 60)

    manifest_payload = json.loads(
        dataset_storage.resolve(export_result.manifest_object_key).read_text(encoding="utf-8")
    )
    annotation_xml = dataset_storage.resolve(
        f"{export_result.export_path}/Annotations/sample-1.xml"
    ).read_text(encoding="utf-8")
    image_set_file = dataset_storage.resolve(
        f"{export_result.export_path}/ImageSets/Main/train.txt"
    ).read_text(encoding="utf-8")

    assert manifest_payload["format_id"] == VOC_DETECTION_DATASET_FORMAT
    assert manifest_payload["coordinate_convention"] == "zero-based-exclusive"
    assert manifest_payload["splits"][0]["image_set_file"].endswith("/ImageSets/Main/train.txt")
    assert "<name>bolt</name>" in annotation_xml
    assert "<coordinateConvention>zero-based-exclusive</coordinateConvention>" in annotation_xml
    assert "<xmin>10</xmin>" in annotation_xml
    assert "<ymin>20</ymin>" in annotation_xml
    assert "<xmax>40</xmax>" in annotation_xml
    assert "<ymax>60</ymax>" in annotation_xml
    assert image_set_file == "sample-1\n"
    assert dataset_storage.resolve(f"{export_result.export_path}/JPEGImages/sample-1.jpg").is_file()


def test_export_dataset_generates_imagenet_classification_layout(tmp_path: Path) -> None:
    """验证导出支持 ImageNet 风格 classification 目录与标注文件。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-imagenet-1",
        dataset_id="dataset-imagenet-1",
        project_id="project-1",
        task_type="classification",
        categories=(
            DatasetCategory(category_id=0, name="ok"),
            DatasetCategory(category_id=1, name="ng"),
        ),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="ok-1.jpg",
                width=224,
                height=224,
                split="train",
                annotations=(
                    ClassificationAnnotation(
                        annotation_id="ann-1",
                        category_id=0,
                    ),
                ),
            ),
            DatasetSample(
                sample_id="sample-2",
                image_id=2,
                file_name="ng-1.jpg",
                width=224,
                height=224,
                split="val",
                annotations=(
                    ClassificationAnnotation(
                        annotation_id="ann-2",
                        category_id=1,
                    ),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-imagenet-1",
            dataset_version_id="dataset-version-imagenet-1",
            format_id=IMAGENET_CLASSIFICATION_DATASET_FORMAT,
            include_test_split=False,
        )
    )

    assert export_result.format_id == IMAGENET_CLASSIFICATION_DATASET_FORMAT
    assert export_result.split_names == ("train", "val")
    manifest_payload = json.loads(
        dataset_storage.resolve(export_result.manifest_object_key).read_text(encoding="utf-8")
    )
    train_annotation_payload = json.loads(
        dataset_storage.resolve(
            f"{export_result.export_path}/annotations/train.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest_payload["format_id"] == IMAGENET_CLASSIFICATION_DATASET_FORMAT
    assert manifest_payload["splits"][0]["image_root"].endswith("/train")
    assert train_annotation_payload["annotations"][0]["category_id"] == 0
    assert dataset_storage.resolve(f"{export_result.export_path}/train/ok/ok-1.jpg").is_file()
    assert dataset_storage.resolve(f"{export_result.export_path}/val/ng/ng-1.jpg").is_file()


def test_export_imagenet_preserves_same_file_name_images_across_classes(
    tmp_path: Path,
) -> None:
    """验证 classification 导出按 sample 存储键读取同名图片。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-imagenet-same-name",
        dataset_id="dataset-imagenet-same-name",
        project_id="project-1",
        task_type="classification",
        categories=(
            DatasetCategory(category_id=0, name="ok"),
            DatasetCategory(category_id=1, name="ng"),
        ),
        samples=(
            DatasetSample(
                sample_id="sample-ok",
                image_id=1,
                file_name="shared.png",
                width=32,
                height=24,
                split="train",
                annotations=(
                    ClassificationAnnotation(annotation_id="ann-ok", category_id=0),
                ),
            ),
            DatasetSample(
                sample_id="sample-ng",
                image_id=2,
                file_name="shared.png",
                width=32,
                height=24,
                split="train",
                annotations=(
                    ClassificationAnnotation(annotation_id="ann-ng", category_id=1),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)
    version_root = (
        "projects/project-1/datasets/dataset-imagenet-same-name/versions/"
        "dataset-version-imagenet-same-name"
    )
    dataset_storage.write_bytes(
        f"{version_root}/images/train/sample-ok/shared.png",
        b"ok-image",
    )
    dataset_storage.write_bytes(
        f"{version_root}/images/train/sample-ng/shared.png",
        b"ng-image",
    )

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-imagenet-same-name",
            dataset_version_id="dataset-version-imagenet-same-name",
            format_id=IMAGENET_CLASSIFICATION_DATASET_FORMAT,
            include_test_split=False,
        )
    )

    assert dataset_storage.resolve(
        f"{export_result.export_path}/train/ok/shared.png"
    ).read_bytes() == b"ok-image"
    assert dataset_storage.resolve(
        f"{export_result.export_path}/train/ng/shared.png"
    ).read_bytes() == b"ng-image"


def test_export_imagenet_renames_same_class_file_name_collisions(
    tmp_path: Path,
) -> None:
    """验证同一 split/class 的同名图片不会互相覆盖。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-imagenet-collision",
        dataset_id="dataset-imagenet-collision",
        project_id="project-1",
        task_type="classification",
        categories=(DatasetCategory(category_id=0, name="ok"),),
        samples=tuple(
            DatasetSample(
                sample_id=sample_id,
                image_id=index,
                file_name="shared.png",
                width=32,
                height=24,
                split="train",
                annotations=(
                    ClassificationAnnotation(
                        annotation_id=f"ann-{index}", category_id=0
                    ),
                ),
            )
            for index, sample_id in enumerate(("sample-a", "sample-b"), start=1)
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)
    version_root = (
        "projects/project-1/datasets/dataset-imagenet-collision/versions/"
        "dataset-version-imagenet-collision"
    )
    dataset_storage.write_bytes(
        f"{version_root}/images/train/sample-a/shared.png", b"image-a"
    )
    dataset_storage.write_bytes(
        f"{version_root}/images/train/sample-b/shared.png", b"image-b"
    )

    result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-imagenet-collision",
            dataset_version_id="dataset-version-imagenet-collision",
            format_id=IMAGENET_CLASSIFICATION_DATASET_FORMAT,
        )
    )

    assert dataset_storage.resolve(
        f"{result.export_path}/train/ok/sample-a.png"
    ).read_bytes() == b"image-a"
    assert dataset_storage.resolve(
        f"{result.export_path}/train/ok/sample-b.png"
    ).read_bytes() == b"image-b"


def test_export_dataset_generates_dota_obb_layout(tmp_path: Path) -> None:
    """验证导出支持 DOTA 风格 OBB 标注文件。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-dota-1",
        dataset_id="dataset-dota-1",
        project_id="project-1",
        task_type="obb",
        categories=(DatasetCategory(category_id=0, name="ship"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="ship-1.png",
                width=256,
                height=256,
                split="train",
                annotations=(
                    ObbAnnotation(
                        annotation_id="ann-1",
                        category_id=0,
                        bbox_xywh=(10.0, 20.0, 110.0, 80.0),
                        polygon_xy=(10.0, 20.0, 120.0, 20.0, 120.0, 100.0, 10.0, 100.0),
                        area=8800.0,
                    ),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-dota-1",
            dataset_version_id="dataset-version-dota-1",
            format_id=DOTA_OBB_DATASET_FORMAT,
            include_test_split=False,
        )
    )

    assert export_result.format_id == DOTA_OBB_DATASET_FORMAT
    annotation_payload = json.loads(
        dataset_storage.resolve(
            f"{export_result.export_path}/annotations/train.json"
        ).read_text(encoding="utf-8")
    )
    assert annotation_payload["annotations"][0]["poly"] == [
        10.0,
        20.0,
        120.0,
        20.0,
        120.0,
        100.0,
        10.0,
        100.0,
    ]
    assert dataset_storage.resolve(f"{export_result.export_path}/images/train/ship-1.png").is_file()
    assert dataset_storage.resolve(
        f"{export_result.export_path}/labels/train/ship-1.txt"
    ).read_text(encoding="utf-8") == (
        "10 20 120 20 120 100 10 100 ship 0"
    )


def test_export_dataset_generates_native_yolo_obb_layout(tmp_path: Path) -> None:
    """验证 YOLO OBB 写出归一化四角点并保留平台训练索引。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-yolo-obb-1",
        dataset_id="dataset-yolo-obb-1",
        project_id="project-1",
        task_type="obb",
        categories=(DatasetCategory(category_id=5, name="ship"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="ship-1.png",
                width=200,
                height=100,
                split="train",
                annotations=(
                    ObbAnnotation(
                        annotation_id="ann-1",
                        category_id=5,
                        bbox_xywh=(20.0, 10.0, 100.0, 60.0),
                        polygon_xy=(20.0, 10.0, 120.0, 10.0, 120.0, 70.0, 20.0, 70.0),
                        area=6000.0,
                    ),
                ),
            ),
            DatasetSample(
                sample_id="sample-2",
                image_id=2,
                file_name="ship-val.png",
                width=200,
                height=100,
                split="val",
                annotations=(),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-yolo-obb-1",
            dataset_version_id="dataset-version-yolo-obb-1",
            format_id=YOLO_OBB_DATASET_FORMAT,
            include_test_split=False,
        )
    )

    label = dataset_storage.resolve(
        f"{result.export_path}/labels/train/ship-1.txt"
    ).read_text(encoding="utf-8")
    manifest = dataset_storage.read_json(result.manifest_object_key)
    platform_index = dataset_storage.read_json(
        f"{result.export_path}/annotations/train.json"
    )
    assert label == (
        "0 0.100000 0.100000 0.600000 0.100000 "
        "0.600000 0.700000 0.100000 0.700000"
    )
    assert manifest["format_id"] == YOLO_OBB_DATASET_FORMAT
    assert manifest["splits"][0]["label_root"].endswith("/labels/train")
    assert manifest["splits"][0]["annotation_file"].endswith(
        "/annotations/train.json"
    )
    assert platform_index["annotations"][0]["poly"] == [
        20.0,
        10.0,
        120.0,
        10.0,
        120.0,
        70.0,
        20.0,
        70.0,
    ]
    yolov8_labels, yolov8_train, yolov8_val, _ = _load_obb_manifest(
        dataset_storage,
        manifest,
    )
    yolo11_manifest = load_yolo11_obb_training_manifest(
        dataset_storage=dataset_storage,
        manifest_payload=manifest,
    )
    yolo26_manifest = load_yolo26_obb_training_manifest(
        dataset_storage=dataset_storage,
        manifest_payload=manifest,
    )
    assert yolov8_labels == ("ship",)
    assert len(yolov8_train) == len(yolov8_val) == 1
    assert yolov8_train[0].class_ids == [0]
    assert yolo11_manifest.train_annotations[0].class_ids == [0]
    assert yolo26_manifest.train_annotations[0].class_ids == [0]


def test_yolo_obb_export_rejects_inconsistent_polygon_geometry(tmp_path: Path) -> None:
    """验证 OBB bbox/area 与 polygon 不一致时不会生成可疑训练产物。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-yolo-obb-invalid",
        dataset_id="dataset-yolo-obb-invalid",
        project_id="project-1",
        task_type="obb",
        categories=(DatasetCategory(category_id=0, name="ship"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="ship.png",
                width=100,
                height=100,
                split="train",
                annotations=(
                    ObbAnnotation(
                        annotation_id="ann-invalid",
                        category_id=0,
                        bbox_xywh=(10.0, 10.0, 30.0, 30.0),
                        polygon_xy=(10.0, 10.0, 30.0, 10.0, 30.0, 30.0, 10.0, 30.0),
                        area=999.0,
                    ),
                ),
            ),
        ),
    )
    exporter, _ = _create_exporter_with_storage(tmp_path, dataset_version)

    with pytest.raises(ValueError, match="bbox 必须与 polygon 外接框一致"):
        exporter.export_dataset(
            DatasetExportRequest(
                project_id="project-1",
                dataset_id="dataset-yolo-obb-invalid",
                dataset_version_id="dataset-version-yolo-obb-invalid",
                format_id=YOLO_OBB_DATASET_FORMAT,
            )
        )


def test_export_dataset_preserves_coco_rle_segmentation(tmp_path: Path) -> None:
    """验证 COCO RLE 经数据库持久化和导出后不会丢失。"""

    rle = {"size": [4, 4], "counts": "04<"}
    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-rle-1",
        dataset_id="dataset-rle-1",
        project_id="project-1",
        task_type="segmentation",
        categories=(DatasetCategory(category_id=0, name="part"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="part.png",
                width=4,
                height=4,
                split="train",
                annotations=(
                    InstanceSegmentationAnnotation(
                        annotation_id="ann-rle-1",
                        category_id=0,
                        bbox_xywh=(0.0, 0.0, 2.0, 2.0),
                        segmentation=rle,
                    ),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-rle-1",
            dataset_version_id="dataset-version-rle-1",
            format_id=COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
        )
    )

    payload = json.loads(
        dataset_storage.resolve(
            f"{export_result.export_path}/annotations/instances_train.json"
        ).read_text(encoding="utf-8")
    )
    assert payload["annotations"][0]["segmentation"] == rle


def test_export_yolo_segmentation_rejects_rle_without_partial_output(
    tmp_path: Path,
) -> None:
    """验证 YOLO 不会把无法无损表达的 RLE 错写成 detection 标签。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-yolo-rle-1",
        dataset_id="dataset-yolo-rle-1",
        project_id="project-1",
        task_type="segmentation",
        categories=(DatasetCategory(category_id=0, name="part"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="part.png",
                width=4,
                height=4,
                split="train",
                annotations=(
                    InstanceSegmentationAnnotation(
                        annotation_id="ann-rle-1",
                        category_id=0,
                        bbox_xywh=(0.0, 0.0, 2.0, 2.0),
                        segmentation={"size": [4, 4], "counts": "04<"},
                    ),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    with pytest.raises(ValueError, match="无法无损导出 COCO RLE"):
        exporter.export_dataset(
            DatasetExportRequest(
                project_id="project-1",
                dataset_id="dataset-yolo-rle-1",
                dataset_version_id="dataset-version-yolo-rle-1",
                format_id=YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
            )
        )

    exports_root = dataset_storage.resolve(
        "projects/project-1/datasets/dataset-yolo-rle-1/exports"
    )
    assert not exports_root.exists()


def test_export_dataset_generates_yolo_segmentation_layout(tmp_path: Path) -> None:
    """验证导出支持 YOLO instance segmentation 标签文件。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-yolo-seg-1",
        dataset_id="dataset-yolo-seg-1",
        project_id="project-1",
        task_type="segmentation",
        categories=(DatasetCategory(category_id=3, name="scratch"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="scratch-1.jpg",
                width=100,
                height=50,
                split="train",
                annotations=(
                    InstanceSegmentationAnnotation(
                        annotation_id="ann-1",
                        category_id=3,
                        bbox_xywh=(10.0, 10.0, 40.0, 20.0),
                        segmentation=[[
                            10.0,
                            10.0,
                            50.0,
                            10.0,
                            50.0,
                            30.0,
                            10.0,
                            30.0,
                        ]],
                    ),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-yolo-seg-1",
            dataset_version_id="dataset-version-yolo-seg-1",
            format_id=YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
            include_test_split=False,
        )
    )

    assert export_result.format_id == YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT
    label_payload = dataset_storage.resolve(
        f"{export_result.export_path}/labels/train/scratch-1.txt"
    ).read_text(encoding="utf-8")
    manifest_payload = json.loads(
        dataset_storage.resolve(export_result.manifest_object_key).read_text(encoding="utf-8")
    )

    assert label_payload == (
        "0 0.100000 0.200000 0.500000 0.200000 "
        "0.500000 0.600000 0.100000 0.600000"
    )
    assert manifest_payload["format_id"] == YOLO_INSTANCE_SEGMENTATION_DATASET_FORMAT
    assert dataset_storage.resolve(
        f"{export_result.export_path}/images/train/scratch-1.jpg"
    ).is_file()


def test_export_dataset_generates_yolo_pose_layout(tmp_path: Path) -> None:
    """验证导出支持 YOLO pose 标签文件和 kpt_shape 元数据。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-yolo-pose-1",
        dataset_id="dataset-yolo-pose-1",
        project_id="project-1",
        task_type="pose",
        metadata={"keypoint_flip_indices": [1, 0]},
        categories=(DatasetCategory(category_id=5, name="hand"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="hand-1.jpg",
                width=100,
                height=50,
                split="train",
                annotations=(
                    PoseAnnotation(
                        annotation_id="ann-1",
                        category_id=5,
                        bbox_xywh=(10.0, 10.0, 40.0, 20.0),
                        keypoints=[20.0, 15.0, 2.0, 40.0, 25.0, 1.0],
                        num_keypoints=2,
                    ),
                ),
            ),
        ),
    )
    exporter, dataset_storage = _create_exporter_with_storage(tmp_path, dataset_version)

    export_result = exporter.export_dataset(
        DatasetExportRequest(
            project_id="project-1",
            dataset_id="dataset-yolo-pose-1",
            dataset_version_id="dataset-version-yolo-pose-1",
            format_id=YOLO_POSE_DATASET_FORMAT,
            include_test_split=False,
        )
    )

    assert export_result.format_id == YOLO_POSE_DATASET_FORMAT
    label_payload = dataset_storage.resolve(
        f"{export_result.export_path}/labels/train/hand-1.txt"
    ).read_text(encoding="utf-8")
    manifest_payload = json.loads(
        dataset_storage.resolve(export_result.manifest_object_key).read_text(encoding="utf-8")
    )

    assert label_payload == (
        "0 0.300000 0.400000 0.400000 0.400000 "
        "0.200000 0.300000 2.000000 0.400000 0.500000 1.000000"
    )
    assert manifest_payload["format_id"] == YOLO_POSE_DATASET_FORMAT
    assert manifest_payload["metadata"]["kpt_shape"] == [2, 3]
    assert manifest_payload["metadata"]["keypoint_flip_indices"] == [1, 0]
    assert dataset_storage.resolve(
        f"{export_result.export_path}/images/train/hand-1.jpg"
    ).is_file()


def test_export_dataset_rejects_unknown_format_without_public_placeholder() -> None:
    """验证未实现格式不会进入公开格式集合。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-3",
        dataset_id="dataset-3",
        project_id="project-1",
        task_type="detection",
        categories=(DatasetCategory(category_id=0, name="gear"),),
        samples=(),
    )
    exporter = _create_exporter_with_dataset_versions(dataset_version)

    with pytest.raises(ValueError, match="未知的导出格式"):
        exporter.export_dataset(
            DatasetExportRequest(
                project_id="project-1",
                dataset_id="dataset-3",
                dataset_version_id="dataset-version-3",
                format_id="semantic-mask-dir-v1",
            )
        )

    assert COCO_DETECTION_DATASET_FORMAT == "coco-detection-v1"


def test_export_task_worker_persists_export_artifact_for_training_input_boundary(
    tmp_path: Path,
) -> None:
    """验证 DatasetExport 任务会把 export artifact 写成 training 唯一输入边界。"""

    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-task-1",
        dataset_id="dataset-9",
        project_id="project-1",
        task_type="detection",
        categories=(DatasetCategory(category_id=0, name="bolt"),),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="train-1.jpg",
                width=640,
                height=480,
                split="train",
                annotations=(
                    DetectionAnnotation(
                        annotation_id="ann-1",
                        category_id=0,
                        bbox_xywh=(1.0, 2.0, 3.0, 4.0),
                    ),
                ),
            ),
        ),
    )
    export_task_service, session_factory, dataset_storage, queue_backend = (
        _create_export_task_service_with_storage(tmp_path, dataset_version)
    )
    try:
        submission = export_task_service.submit_export_task(
            DatasetExportRequest(
                project_id="project-1",
                dataset_id="dataset-9",
                dataset_version_id="dataset-version-task-1",
                format_id=COCO_DETECTION_DATASET_FORMAT,
            ),
            created_by=DEFAULT_LOCAL_AUTH_USERNAME,
        )

        queued_task = SqlAlchemyTaskService(session_factory).get_task(
            submission.task_id,
            include_events=True,
        )
        unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
        try:
            queued_export = unit_of_work.dataset_exports.get_dataset_export(submission.dataset_export_id)
            queued_outbox = unit_of_work.queue_outbox.get_message(
                submission.queue_task_id
            )
        finally:
            unit_of_work.close()

        assert submission.queue_name == DATASET_EXPORT_QUEUE_NAME
        assert submission.status == "queued"
        assert queued_task.task.task_kind == "dataset-export"
        assert queued_task.task.state == "queued"
        assert queued_task.task.task_spec["dataset_export_id"] == submission.dataset_export_id
        assert queued_task.task.task_spec["dataset_version_id"] == "dataset-version-task-1"
        assert queued_task.task.task_spec["format_id"] == COCO_DETECTION_DATASET_FORMAT
        assert queued_task.task.result == {}
        assert queued_export is not None
        assert queued_export.status == "queued"
        assert queued_export.task_id == submission.task_id
        assert queued_export.metadata["queue_task_id"] == submission.queue_task_id
        assert queued_outbox is not None
        assert queued_outbox.payload["dataset_export_id"] == submission.dataset_export_id
        assert queue_backend.get_task(
            queue_name=DATASET_EXPORT_QUEUE_NAME,
            task_id=submission.queue_task_id,
        ) is None

        assert _run_export_worker_once(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
            queue_backend=queue_backend,
        ) is True

        completed_task = SqlAlchemyTaskService(session_factory).get_task(
            submission.task_id,
            include_events=True,
        )
        unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
        try:
            completed_export = unit_of_work.dataset_exports.get_dataset_export(submission.dataset_export_id)
        finally:
            unit_of_work.close()

        assert completed_task.task.state == "succeeded"
        assert completed_task.task.result["dataset_id"] == "dataset-9"
        assert completed_task.task.result["dataset_version_id"] == "dataset-version-task-1"
        assert completed_task.task.result["format_id"] == COCO_DETECTION_DATASET_FORMAT
        assert completed_task.task.result["manifest_object_key"].endswith("/manifest.json")
        assert completed_task.task.result["export_path"]
        assert dataset_storage.resolve(completed_task.task.result["manifest_object_key"]).is_file()
        assert any(event.message == "dataset export completed" for event in completed_task.events)
        assert completed_export is not None
        assert completed_export.status == "completed"
        assert completed_export.manifest_object_key == completed_task.task.result["manifest_object_key"]
        assert completed_export.export_path == completed_task.task.result["export_path"]
        assert completed_export.sample_count == 1
        assert completed_export.category_names == ("bolt",)

        training_task_spec = YoloXTrainingTaskSpec(
            project_id="project-1",
            dataset_export_manifest_key=completed_task.task.result["manifest_object_key"],
            recipe_id="yolox-default",
            model_scale="s",
            output_model_name="yolox-s-bolt",
        )
        assert (
            training_task_spec.dataset_export_manifest_key
            == completed_task.task.result["manifest_object_key"]
        )
    finally:
        session_factory.engine.dispose()


def _create_exporter_with_dataset_versions(
    *dataset_versions: DatasetVersion,
) -> SqlAlchemyDatasetExporter:
    """创建写入测试数据后的 SQLAlchemy 数据集导出器。

    参数：
    - dataset_versions：初始化要写入数据库的 DatasetVersion 列表。

    返回：
    - 已写入测试数据的 SqlAlchemyDatasetExporter。
    """

    session_factory = SessionFactory(DatabaseSettings(url="sqlite+pysqlite:///:memory:"))
    Base.metadata.create_all(session_factory.engine)
    unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        for dataset_version in dataset_versions:
            unit_of_work.datasets.save_dataset_version(dataset_version)
        unit_of_work.commit()
    finally:
        unit_of_work.close()

    return SqlAlchemyDatasetExporter(session_factory=session_factory)


def _create_exporter_with_storage(
    tmp_path: Path,
    *dataset_versions: DatasetVersion,
) -> tuple[SqlAlchemyDatasetExporter, LocalDatasetStorage]:
    """创建同时绑定本地文件存储的 SQLAlchemy 数据集导出器。

    参数：
    - tmp_path：当前测试使用的临时目录。
    - dataset_versions：初始化要写入数据库的 DatasetVersion 列表。

    返回：
    - 已写入测试数据的 SqlAlchemyDatasetExporter 和 LocalDatasetStorage。
    """

    session_factory = SessionFactory(DatabaseSettings(url="sqlite+pysqlite:///:memory:"))
    Base.metadata.create_all(session_factory.engine)
    unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        for dataset_version in dataset_versions:
            unit_of_work.datasets.save_dataset_version(dataset_version)
        unit_of_work.commit()
    finally:
        unit_of_work.close()

    dataset_storage = LocalDatasetStorage(
        DatasetStorageSettings(root_dir=str(tmp_path / "dataset-files"))
    )
    for dataset_version in dataset_versions:
        _seed_dataset_version_files(dataset_storage=dataset_storage, dataset_version=dataset_version)

    return (
        SqlAlchemyDatasetExporter(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
        ),
        dataset_storage,
    )


def _create_export_task_service_with_storage(
    tmp_path: Path,
    *dataset_versions: DatasetVersion,
) -> tuple[
    SqlAlchemyDatasetExportTaskService,
    SessionFactory,
    LocalDatasetStorage,
    LocalFileQueueBackend,
]:
    """创建绑定队列后端的 DatasetExport 任务服务。

    参数：
    - tmp_path：当前测试使用的临时目录。
    - dataset_versions：初始化要写入数据库的 DatasetVersion 列表。

    返回：
    - DatasetExport 任务服务、SessionFactory、本地文件存储与队列后端。
    """

    session_factory = SessionFactory(DatabaseSettings(url="sqlite+pysqlite:///:memory:"))
    Base.metadata.create_all(session_factory.engine)
    unit_of_work = SqlAlchemyUnitOfWork(session_factory.create_session())
    try:
        for dataset_version in dataset_versions:
            unit_of_work.datasets.save_dataset_version(dataset_version)
        unit_of_work.commit()
    finally:
        unit_of_work.close()

    dataset_storage = LocalDatasetStorage(
        DatasetStorageSettings(root_dir=str(tmp_path / "dataset-files"))
    )
    for dataset_version in dataset_versions:
        _seed_dataset_version_files(dataset_storage=dataset_storage, dataset_version=dataset_version)

    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue-files"))
    )
    return (
        SqlAlchemyDatasetExportTaskService(
            session_factory=session_factory,
            dataset_storage=dataset_storage,
        ),
        session_factory,
        dataset_storage,
        queue_backend,
    )


def _run_export_worker_once(
    *,
    session_factory: SessionFactory,
    dataset_storage: LocalDatasetStorage,
    queue_backend: LocalFileQueueBackend,
) -> bool:
    """执行一次 DatasetExport 队列 worker。

    参数：
    - session_factory：数据库会话工厂。
    - dataset_storage：本地数据集文件存储服务。
    - queue_backend：本地任务队列后端。

    返回：
    - 当成功处理一条导出任务时返回 True；否则返回 False。
    """

    QueueOutboxDispatcher(
        session_factory=session_factory,
        queue_backend=queue_backend,
    ).dispatch_once()
    worker = DatasetExportQueueWorker(
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=TaskAttemptClaimingQueueBackend(
            queue_backend=queue_backend,
            session_factory=session_factory,
        ),
    )
    return worker.run_once()


def _seed_dataset_version_files(
    *,
    dataset_storage: LocalDatasetStorage,
    dataset_version: DatasetVersion,
) -> None:
    """为测试 DatasetVersion 写入最小图片文件。

    参数：
    - dataset_storage：本地数据集文件存储服务。
    - dataset_version：要写入文件的 DatasetVersion。
    """

    for sample in dataset_version.samples:
        image_object_key = str(
            sample.metadata.get("image_object_key")
            or f"images/{sample.split}/{sample.sample_id}/{sample.file_name}"
        ).lstrip("/")
        dataset_storage.write_bytes(
            (
                f"projects/{dataset_version.project_id}/datasets/{dataset_version.dataset_id}/versions/"
                f"{dataset_version.dataset_version_id}/{image_object_key}"
            ),
            b"fake-image",
        )
