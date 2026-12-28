"""COCO 数据集导出 payload 和文件写入。"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from backend.contracts.datasets.exports.coco_detection_export import (
    COCO_DETECTION_DATASET_FORMAT,
    CocoCategory,
    CocoDetectionAnnotation,
    CocoDetectionAnnotationPayload,
    CocoDetectionExportManifest,
    CocoDetectionSplit,
    CocoImage,
)
from backend.contracts.datasets.exports.coco_instance_segmentation_export import (
    COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT,
    CocoInstanceSegmentationExportManifest,
    CocoInstanceSegmentationSplit,
)
from backend.contracts.datasets.exports.coco_keypoints_export import (
    COCO_KEYPOINTS_DATASET_FORMAT,
    CocoKeypointsExportManifest,
    CocoKeypointsSplit,
)
from backend.service.application.datasets.exports.formats.common import (
    _build_collision_safe_image_names,
    _build_coco_annotation_entry,
    _build_version_image_relative_path,
    sample_file,
)
from backend.service.domain.datasets.dataset_version import (
    DatasetSample,
    DatasetVersion,
    DetectionAnnotation,
    InstanceSegmentationAnnotation,
    PoseAnnotation,
)

if TYPE_CHECKING:
    from backend.service.application.datasets.exports.contracts import (
        DatasetExportAnnotationPayload,
        DatasetExportFormatManifest,
        DatasetExportRequest,
        DatasetExportResult,
    )


class CocoExportMixin:
    """处理 COCO detection / instance segmentation / keypoints 导出。"""

    def _build_coco_format_payloads(
        self,
        *,
        request: DatasetExportRequest,
        dataset_version: DatasetVersion,
        split_samples: tuple[tuple[str, tuple[DatasetSample, ...]], ...],
        category_names: tuple[str, ...],
        metadata: dict[str, object],
        export_prefix: str,
    ) -> tuple[DatasetExportFormatManifest, dict[str, DatasetExportAnnotationPayload]]:
        """构建 COCO 系列导出 manifest 和 payload。"""

        self._validate_coco_export_samples(
            format_id=request.format_id,
            dataset_version=dataset_version,
            split_samples=split_samples,
        )

        if request.format_id == COCO_DETECTION_DATASET_FORMAT:
            detection_splits = tuple(
                CocoDetectionSplit(
                    name=split_name,
                    image_root=f"{export_prefix}/images/{split_name}",
                    annotation_file=(
                        f"{export_prefix}/annotations/instances_{split_name}.json"
                    ),
                    sample_count=len(samples),
                )
                for split_name, samples in split_samples
            )
            return (
                CocoDetectionExportManifest(
                    format_id=request.format_id,
                    dataset_version_id=request.dataset_version_id,
                    category_names=category_names,
                    splits=detection_splits,
                    metadata=metadata,
                ),
                self._build_coco_detection_payloads(
                    dataset_version=dataset_version,
                    split_samples=split_samples,
                ),
            )

        if request.format_id == COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT:
            seg_splits = tuple(
                CocoInstanceSegmentationSplit(
                    name=split_name,
                    image_root=f"{export_prefix}/images/{split_name}",
                    annotation_file=(
                        f"{export_prefix}/annotations/instances_{split_name}.json"
                    ),
                    sample_count=len(samples),
                )
                for split_name, samples in split_samples
            )
            return (
                CocoInstanceSegmentationExportManifest(
                    format_id=request.format_id,
                    dataset_version_id=request.dataset_version_id,
                    category_names=category_names,
                    splits=seg_splits,
                    metadata=metadata,
                ),
                self._build_coco_detection_payloads(
                    dataset_version=dataset_version,
                    split_samples=split_samples,
                ),
            )

        kpt_splits = tuple(
            CocoKeypointsSplit(
                name=split_name,
                image_root=f"{export_prefix}/images/{split_name}",
                annotation_file=(
                    f"{export_prefix}/annotations/person_keypoints_{split_name}.json"
                ),
                sample_count=len(samples),
            )
            for split_name, samples in split_samples
        )
        return (
            CocoKeypointsExportManifest(
                format_id=request.format_id,
                dataset_version_id=request.dataset_version_id,
                category_names=category_names,
                splits=kpt_splits,
                metadata=metadata,
            ),
            self._build_coco_detection_payloads(
                dataset_version=dataset_version,
                split_samples=split_samples,
            ),
        )

    def _validate_coco_export_samples(
        self,
        *,
        format_id: str,
        dataset_version: DatasetVersion,
        split_samples: tuple[tuple[str, tuple[DatasetSample, ...]], ...],
    ) -> None:
        """校验 COCO 任务标注类型、类别和几何数据。"""

        category_ids = {category.category_id for category in dataset_version.categories}
        expected_type = {
            COCO_DETECTION_DATASET_FORMAT: DetectionAnnotation,
            COCO_INSTANCE_SEGMENTATION_DATASET_FORMAT: InstanceSegmentationAnnotation,
            COCO_KEYPOINTS_DATASET_FORMAT: PoseAnnotation,
        }[format_id]
        for _, samples in split_samples:
            for sample in samples:
                if sample.width <= 0 or sample.height <= 0:
                    raise ValueError(f"COCO 图片尺寸无效: sample_id={sample.sample_id}")
                for annotation in sample.annotations:
                    if not isinstance(annotation, expected_type):
                        raise ValueError(
                            "COCO 导出发现与任务不匹配的标注: "
                            f"annotation_id={annotation.annotation_id}"
                        )
                    if annotation.category_id not in category_ids:
                        raise ValueError(
                            "COCO 标注引用了未定义类别: "
                            f"category_id={annotation.category_id}"
                        )
                    x, y, width, height = annotation.bbox_xywh
                    if not all(math.isfinite(value) for value in (x, y, width, height)):
                        raise ValueError("COCO bbox 必须是有限数字")
                    if width <= 0 or height <= 0:
                        raise ValueError("COCO bbox 必须是正面积框")
                    if x < 0 or y < 0 or x + width > sample.width or y + height > sample.height:
                        raise ValueError("COCO bbox 超出图片范围")
                    if annotation.area is not None and (
                        not math.isfinite(annotation.area) or annotation.area < 0
                    ):
                        raise ValueError("COCO area 必须是非负有限数字")
                    if isinstance(annotation, InstanceSegmentationAnnotation):
                        if annotation.segmentation is None:
                            raise ValueError("COCO segmentation 标注缺少 segmentation")
                        if isinstance(annotation.segmentation, list):
                            polygons = annotation.segmentation
                            if not polygons or any(
                                len(polygon) < 6 or len(polygon) % 2 != 0
                                for polygon in polygons
                            ):
                                raise ValueError("COCO segmentation polygon 结构无效")
                            if not all(
                                math.isfinite(float(value))
                                for polygon in polygons
                                for value in polygon
                            ):
                                raise ValueError("COCO segmentation polygon 必须是有限数字")
                        elif isinstance(annotation.segmentation, dict):
                            size = annotation.segmentation.get("size")
                            counts = annotation.segmentation.get("counts")
                            if size != [sample.height, sample.width] or not isinstance(
                                counts, (str, list)
                            ):
                                raise ValueError("COCO segmentation RLE 结构或尺寸无效")
                        else:
                            raise ValueError("COCO segmentation 类型无效")
                    if isinstance(annotation, PoseAnnotation):
                        if not annotation.keypoints or len(annotation.keypoints) % 3 != 0:
                            raise ValueError("COCO pose 标注缺少合法 keypoints")
                        if not all(
                            math.isfinite(float(value)) for value in annotation.keypoints
                        ):
                            raise ValueError("COCO pose keypoints 必须是有限数字")
                        visibility = [float(value) for value in annotation.keypoints[2::3]]
                        if any(value not in {0.0, 1.0, 2.0} for value in visibility):
                            raise ValueError("COCO pose visibility 必须是 0、1 或 2")
                        if annotation.num_keypoints != sum(
                            1 for value in visibility if value > 0
                        ):
                            raise ValueError("COCO pose num_keypoints 与 keypoints 不一致")

    def _build_coco_detection_payloads(
        self,
        *,
        dataset_version: DatasetVersion,
        split_samples: tuple[tuple[str, tuple[DatasetSample, ...]], ...],
    ) -> dict[str, CocoDetectionAnnotationPayload]:
        """构建每个 split 的 COCO annotation payload。"""

        pose_category_schemas = dataset_version.metadata.get("pose_category_schemas", {})
        if not isinstance(pose_category_schemas, dict):
            pose_category_schemas = {}
        pose_keypoint_counts: dict[int, int] = {}
        for _, samples in split_samples:
            for sample in samples:
                for annotation in sample.annotations:
                    if not isinstance(annotation, PoseAnnotation) or not annotation.keypoints:
                        continue
                    current_count = len(annotation.keypoints) // 3
                    previous_count = pose_keypoint_counts.get(annotation.category_id)
                    if previous_count is not None and previous_count != current_count:
                        raise ValueError("COCO pose 同一类别的关键点数量不一致")
                    pose_keypoint_counts[annotation.category_id] = current_count
        categories = tuple(
            self._build_coco_category(
                category_id=category.category_id,
                name=category.name,
                pose_category_schemas=pose_category_schemas,
                fallback_keypoint_count=pose_keypoint_counts.get(category.category_id, 0),
            )
            for category in sorted(
                dataset_version.categories,
                key=lambda item: item.category_id,
            )
        )
        payloads: dict[str, CocoDetectionAnnotationPayload] = {}
        for split_name, samples in split_samples:
            exported_file_names = _build_collision_safe_image_names(samples)
            images = tuple(
                CocoImage(
                    image_id=sample.image_id,
                    file_name=exported_file_names[sample.sample_id],
                    width=sample.width,
                    height=sample.height,
                )
                for sample in samples
            )
            annotations: list[CocoDetectionAnnotation] = []
            next_annotation_id = 1
            for sample in samples:
                for annotation in sample.annotations:
                    bbox_x, bbox_y, bbox_w, bbox_h = annotation.bbox_xywh
                    extra_meta = dict(annotation.metadata)
                    if (
                        isinstance(annotation, InstanceSegmentationAnnotation)
                        and annotation.segmentation is not None
                    ):
                        extra_meta["segmentation"] = annotation.segmentation
                    if isinstance(annotation, PoseAnnotation) and annotation.keypoints is not None:
                        extra_meta["keypoints"] = annotation.keypoints
                        extra_meta["num_keypoints"] = annotation.num_keypoints
                    annotations.append(
                        CocoDetectionAnnotation(
                            annotation_id=next_annotation_id,
                            image_id=sample.image_id,
                            category_id=annotation.category_id,
                            bbox_xywh=(bbox_x, bbox_y, bbox_w, bbox_h),
                            area=(
                                annotation.area
                                if annotation.area is not None
                                else bbox_w * bbox_h
                            ),
                            iscrowd=annotation.iscrowd,
                            metadata=extra_meta,
                        )
                    )
                    next_annotation_id += 1

            payloads[split_name] = CocoDetectionAnnotationPayload(
                split_name=split_name,
                images=images,
                annotations=tuple(annotations),
                categories=categories,
                info={
                    "dataset_version_id": dataset_version.dataset_version_id,
                    "dataset_id": dataset_version.dataset_id,
                    "task_type": dataset_version.task_type,
                },
            )

        return payloads

    def _build_coco_category(
        self,
        *,
        category_id: int,
        name: str,
        pose_category_schemas: dict[object, object],
        fallback_keypoint_count: int,
    ) -> CocoCategory:
        """构建类别，并在 pose 导出时恢复 keypoints 与 skeleton。"""

        raw_schema = pose_category_schemas.get(str(category_id), {})
        if not isinstance(raw_schema, dict):
            raw_schema = {}
        raw_keypoints = raw_schema.get("keypoints", [])
        raw_skeleton = raw_schema.get("skeleton", [])
        keypoints = tuple(
            str(value)
            for value in raw_keypoints
            if isinstance(value, str) and value
        ) if isinstance(raw_keypoints, list) else ()
        if not keypoints and fallback_keypoint_count > 0:
            keypoints = tuple(
                f"keypoint_{index}"
                for index in range(fallback_keypoint_count)
            )
        if keypoints and fallback_keypoint_count not in {0, len(keypoints)}:
            raise ValueError("COCO pose category keypoints 与 annotation 数量不一致")
        skeleton = tuple(
            (int(edge[0]), int(edge[1]))
            for edge in raw_skeleton
            if isinstance(edge, list)
            and len(edge) == 2
            and all(isinstance(value, int) for value in edge)
        ) if isinstance(raw_skeleton, list) else ()
        return CocoCategory(
            category_id=category_id,
            name=name,
            keypoints=keypoints,
            skeleton=skeleton,
        )

    def _write_coco_export_files(
        self,
        *,
        dataset_version: DatasetVersion,
        split_samples: tuple[tuple[str, tuple[DatasetSample, ...]], ...],
        export_result: DatasetExportResult,
    ) -> None:
        """把 COCO 系列导出结果写入 ObjectStore。"""

        if self.dataset_storage is None or export_result.export_path is None:
            return

        annotations_prefix = f"{export_result.export_path}/annotations"
        images_prefix = f"{export_result.export_path}/images"
        self.dataset_storage.prepare_prefix(annotations_prefix)
        self.dataset_storage.prepare_prefix(images_prefix)
        annotation_filename = (
            "person_keypoints"
            if export_result.format_id == COCO_KEYPOINTS_DATASET_FORMAT
            else "instances"
        )
        for split_name, payload in export_result.annotation_payloads_by_split.items():
            if not isinstance(payload, CocoDetectionAnnotationPayload):
                raise ValueError("COCO 导出结果缺少有效的 annotation payload")
            self.dataset_storage.write_json(
                f"{annotations_prefix}/{annotation_filename}_{split_name}.json",
                self._serialize_coco_annotation_payload(payload),
            )
        for split_name, samples in split_samples:
            exported_file_names = _build_collision_safe_image_names(samples)
            for sample in samples:
                source_relative_path = _build_version_image_relative_path(
                    dataset_version=dataset_version,
                    sample=sample,
                )
                self.dataset_storage.copy_file(
                    sample_file(self.dataset_storage, sample, source_relative_path),
                    f"{images_prefix}/{split_name}/"
                    f"{exported_file_names[sample.sample_id]}",
                )

    def _serialize_coco_annotation_payload(
        self,
        payload: CocoDetectionAnnotationPayload,
    ) -> dict[str, object]:
        """把 COCO payload 序列化为标准 annotation JSON。"""

        return {
            "info": dict(payload.info),
            "images": [
                {
                    "id": image.image_id,
                    "file_name": image.file_name,
                    "width": image.width,
                    "height": image.height,
                }
                for image in payload.images
            ],
            "annotations": [
                _build_coco_annotation_entry(annotation)
                for annotation in payload.annotations
            ],
            "categories": [
                {
                    "id": category.category_id,
                    "name": category.name,
                    "supercategory": category.supercategory,
                    **(
                        {
                            "keypoints": list(category.keypoints),
                            "skeleton": [list(edge) for edge in category.skeleton],
                        }
                        if category.keypoints
                        else {}
                    ),
                }
                for category in payload.categories
            ],
        }
