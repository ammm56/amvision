"""从固定标注版本物化数据集，输出图片与来源文件独立。"""

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

from backend.contracts.annotations import Draft, Rules
from backend.contracts.datasets.workspace_jobs import DatasetDerivation
from backend.service.application.annotation_semantic_masks import (
    dataset_mask_metadata,
    write_dataset_mask,
)
from backend.service.application.annotation_versions import (
    publication_rows,
    publication_splits,
    publication_summary,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.domain.annotation_obb import corners
from backend.service.domain.annotation_pose import pose_schemas
from backend.service.domain.annotations import validate_draft
from backend.service.domain.datasets.dataset_version import (
    ClassificationAnnotation,
    DatasetCategory,
    DatasetSample,
    DatasetVersion,
    DetectionAnnotation,
    ObbAnnotation,
    PoseAnnotation,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    AnnotationRepository,
    annotation_transaction,
)


def build_annotation(obj, task_type, identity, width, height):
    """将已验证草稿转换为既有数据集领域类型。"""
    common = {"annotation_id": identity, "category_id": obj.category_id}
    if task_type == "classification":
        return ClassificationAnnotation(**common)
    if task_type == "segmentation":
        from backend.service.application.annotation_instance_masks import (
            dataset_instance,
        )

        return dataset_instance(obj, identity, width, height)
    bbox = obj.bbox
    if bbox is None:
        if obj.polygons:
            xs = [v for p in obj.polygons for v in p[::2]]
            ys = [v for p in obj.polygons for v in p[1::2]]
            bbox = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
        else:
            bbox = (0, 0, obj.rle["size"][1], obj.rle["size"][0])
    if task_type == "pose":
        return PoseAnnotation(
            **common,
            bbox_xywh=bbox,
            keypoints=[v for p in obj.keypoints for v in p],
            num_keypoints=sum(p[2] > 0 for p in obj.keypoints),
        )
    if task_type == "obb":
        points = corners(bbox, obj.rotation)
        xs, ys = zip(*points)
        envelope = (min(xs), min(ys), max(xs)-min(xs), max(ys)-min(ys))
        return ObbAnnotation(**common, bbox_xywh=envelope, polygon_xy=tuple(v for point in points for v in point))
    if task_type != "detection":
        raise InvalidRequestError("当前标注类型的数据集发布尚不可用")
    return DetectionAnnotation(**common, bbox_xywh=bbox)


def publish(operations, task, job, tick):
    """持久化结果完成后由上层任务 CAS 原子登记。"""
    config = task.task_spec["config"]
    with annotation_transaction(operations.factory) as repo:
        version = repo.version(job["id"], config["version_id"])
    return publish_version_record(operations, task, job, version, tick)


def publish_version_record(operations, task, job, version, tick):
    """基于固定版本快照物化数据集版本并返回提交回调。"""
    config = task.task_spec["config"]
    snapshot = version["snapshot"]
    summary = publication_summary(version, job["task_type"], config, operations.storage)
    rows, annotated = publication_rows(
        snapshot, job["task_type"], config["mode"], operations.storage
    )
    rules = Rules.model_validate(snapshot["rules"])
    version_id = "dataset-version-" + uuid4().hex
    samples, images, masks = [], {}, {}
    anomaly_masks = {}
    category_ids = {category.name: category.id for category in rules.categories}
    assignment = publication_splits(rows, config)
    for index, row in enumerate(rows):
        tick(index, len(rows))
        draft = Draft.model_validate(row["draft"])
        validate_draft(
            draft,
            job["task_type"],
            rules,
            row["width"],
            row["height"],
            complete=row["id"] in annotated,
        )
        if draft.semantic_mask is not None:
            masks[row["id"]] = (row, draft.semantic_mask)
        anomaly_metadata = {}
        if job["task_type"] == "anomaly":
            from backend.service.application.annotation_anomaly import anomaly_output

            annotations, anomaly_metadata = anomaly_output(
                draft, row, category_ids, f"annotation-{version_id}-{index}", inherited=row["id"] not in annotated,
            )
            if draft.objects:
                anomaly_masks[row["id"]] = row
        else:
            annotations = tuple(
                build_annotation(
                    obj, job["task_type"], f"annotation-{version_id}-{index}-{number}",
                    row["width"], row["height"],
                )
                for number, obj in enumerate(draft.objects)
            )
        split = assignment[row["id"]]
        samples.append(
            DatasetSample(
                sample_id=row["id"],
                image_id=index + 1,
                file_name=row["file_name"],
                width=row["width"],
                height=row["height"],
                split=split,
                annotations=annotations,
                metadata={
                    **dataset_mask_metadata(draft),
                    **anomaly_metadata,
                    "annotation_job_id": job["id"],
                    "annotation_version_id": version["id"],
                    "annotation_sample_id": row["id"],
                    "image_digest": row["image_digest"],
                },
            )
        )
        images[row["id"]] = operations.storage.resolve(row["image_key"])
    planned = DatasetVersion(
        dataset_version_id=version_id,
        dataset_id=config["dataset_id"],
        project_id=job["project_id"],
        categories=tuple(DatasetCategory(category_id, name) for name, category_id in category_ids.items()),
        samples=tuple(samples),
        task_type=job["task_type"],
        metadata={"pose_category_schemas": pose_schemas(rules)} if job["task_type"] == "pose" else {},
    )
    request = SimpleNamespace(
        operation="annotation-publish",
        config=DatasetDerivation(description=config.get("description", "")[:500]),
    )
    layout = operations.storage.version_layout(
        project_id=job["project_id"],
        dataset_id=config["dataset_id"],
        dataset_version_id=version_id,
    )
    operations.stage_publication(layout.version_path)

    def write_sample_assets(sample, target_key):
        """发布索引或异常二值 PNG 到独立的数据集版本。"""
        if entry := masks.get(sample.sample_id):
            write_dataset_mask(operations.storage, *entry, target_key)
        if row := anomaly_masks.get(sample.sample_id):
            from backend.service.application.annotation_anomaly import (
                write_anomaly_assets,
            )

            write_anomaly_assets(operations.storage, row, Draft.model_validate(row["draft"]), target_key)

    derived = operations.jobs.write_version(
        planned, planned, version_id, request, task.task_id, tick, image_sources=images,
        sample_asset_writer=write_sample_assets if masks or anomaly_masks else None,
    )
    provenance = {
        "job_id": job["id"],
        "version_id": version["id"],
        "digest": version["digest"],
        "mode": config["mode"],
        "annotated_count": len(annotated),
        "sample_count": len(rows),
    }
    derived = replace(
        derived,
        metadata={
            **derived.metadata,
            "source_kind": "annotation",
            "annotation_source": provenance,
            "content_digest": summary["content_digest"],
            "annotation_publication": summary,
        },
    )
    operations.storage.write_json(
        layout.dataset_version_path,
        {
            "dataset_version_id": version_id,
            "dataset_id": config["dataset_id"],
            "project_id": job["project_id"],
            "task_type": job["task_type"],
            "sample_count": len(rows),
            **derived.metadata,
        },
    )

    def persist(unit):
        if config.get("dataset_name"):
            from backend.service.infrastructure.persistence.dataset_catalog_repository import DatasetCatalogRepository

            DatasetCatalogRepository(unit.session).ensure(
                job["project_id"], config["dataset_id"], job["task_type"], display_name=config["dataset_name"]
            )
        unit.datasets.save_dataset_version(derived)
        AnnotationRepository(unit.session).event(
            job["id"],
            "version.published",
            task.created_by,
            {
                **provenance,
                "dataset_id": config["dataset_id"],
                "dataset_version_id": version_id,
                "summary": summary,
            },
            task.task_id,
        )

    return {
        "job_id": job["id"],
        "dataset_id": config["dataset_id"],
        "dataset_version_id": version_id,
        **provenance,
    }, persist
