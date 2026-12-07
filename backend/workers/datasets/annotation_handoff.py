"""把冻结标注和原图打成 COCO 交接 ZIP。"""

from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from backend.contracts.annotation_handoff import HANDOFF_MAX_SAMPLES
from backend.contracts.annotations import Draft, Rules
from backend.contracts.datasets.exports.coco_detection_export import CocoDetectionAnnotation
from backend.service.application.annotation_handoff import canonical_coco, handoff_root
from backend.service.application.annotations import digest
from backend.service.application.datasets.exports.formats.common import _build_coco_annotation_entry
from backend.service.application.errors import InvalidRequestError
from backend.service.domain.annotations import validate_draft
from backend.service.domain.datasets.dataset_version import serialize_dataset_annotation
from backend.service.infrastructure.persistence.annotation_repository import AnnotationRepository, annotation_transaction
from backend.workers.datasets.annotation_publication import build_annotation


def export_handoff(operations, task, job, tick):
    """输出范围固定且包含草稿、规则、图像和版本身份。"""
    config = task.task_spec["config"]
    job_id = job["id"]
    with annotation_transaction(operations.factory) as repo:
        version = repo.version(job_id, config["version_id"])
    snapshot = version["snapshot"]
    requested = set(config["sample_ids"])
    rows = [row for row in snapshot["samples"] if row["draft"]["disposition"] != "skipped" and (not requested or row["id"] in requested)]
    if not rows or len(rows) > HANDOFF_MAX_SAMPLES or (requested and len(rows) != len(requested)):
        raise InvalidRequestError("交接需要从版本中选择 1 至 500 张可处理样本")
    rules = Rules.model_validate(snapshot["rules"])
    categories = [{"id": item.id, "name": item.name} for item in rules.categories if item.enabled]
    if job["task_type"] == "pose":
        for row in categories:
            row.update(keypoints=rules.keypoint_names, skeleton=[[a + 1, b + 1] for a, b in rules.skeleton])
    handoff_id = task.task_id
    prefix = handoff_root(job, handoff_id, task.current_attempt_no)
    operations.staged_prefixes.append(prefix)
    zip_path = operations.storage.resolve(f"{prefix}/handoff.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    images, annotations, entries = [], [], []
    with ZipFile(zip_path, "w", compression=ZIP_DEFLATED, compresslevel=1) as package:
        for index, row in enumerate(rows, 1):
            tick(index - 1, len(rows))
            source = operations.storage.resolve(row["image_key"])
            filename = f"images/{index:05d}{Path(source).suffix.lower()}"
            hasher = sha256()
            with source.open("rb") as reader, package.open(filename, "w", force_zip64=True) as writer:
                while chunk := reader.read(1024 * 1024):
                    hasher.update(chunk)
                    writer.write(chunk)
                    tick()
            if hasher.hexdigest() != row["image_digest"]:
                raise InvalidRequestError("交接原图与版本摘要不一致")
            images.append({"id": index, "file_name": filename, "width": row["width"], "height": row["height"],
                           "amvision_sample_id": row["id"], "amvision_handoff_id": handoff_id})
            draft = Draft.model_validate(row["draft"])
            validate_draft(draft, job["task_type"], rules, row["width"], row["height"])
            signatures = {}
            for obj in draft.objects:
                payload = serialize_dataset_annotation(build_annotation(obj, job["task_type"], obj.id, row["width"], row["height"]))
                metadata = {key: payload[key] for key in ("segmentation", "keypoints", "num_keypoints") if key in payload}
                bbox = tuple(payload["bbox_xywh"])
                area = payload["area"] if payload["area"] is not None else bbox[2] * bbox[3]
                item = _build_coco_annotation_entry(CocoDetectionAnnotation(
                    len(annotations) + 1, index, obj.category_id, bbox, area, payload["iscrowd"], metadata,
                ))
                item["amvision_annotation_id"] = obj.id
                annotations.append(item)
                signatures[obj.id] = digest(canonical_coco(item, obj.category_id))
            entries.append({
                "id": row["id"], "revision": row["revision"], "image_digest": row["image_digest"],
                "width": row["width"], "height": row["height"], "file_name": row["file_name"],
                "objects": signatures,
            })
        manifest = {
            "format_id": "amvision.annotation-workspace-handoff.v1", "job_id": job_id,
            "version_id": version["id"], "version_digest": version["digest"],
            "handoff_id": handoff_id, "rules_revision": snapshot["rules_revision"], "samples": entries,
        }
        package.writestr("annotations.json", json.dumps({"images": images, "annotations": annotations, "categories": categories}, ensure_ascii=False))
        package.writestr("annotation-handoff.json", json.dumps(manifest, ensure_ascii=False))
    operations.storage.write_json(f"{prefix}/manifest.json", manifest)
    result = {"handoff_id": handoff_id, "version_id": version["id"], "version_number": version["number"], "sample_count": len(rows)}

    def persist(unit):
        """交接只在后台任务原子成功后出现在历史中。"""
        AnnotationRepository(unit.session).event(job_id, "handoff.exported", task.created_by, result, handoff_id)

    return result, persist
