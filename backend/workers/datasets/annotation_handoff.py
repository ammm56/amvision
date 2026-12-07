"""把冻结标注和原图打成外部交接 ZIP（支持 COCO JSON、YOLO-OBB 与语义索引 PNG）。"""

import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from PIL import Image

from backend.contracts.annotation_handoff import (
    COCO_HANDOFF_FORMAT,
    HANDOFF_MAX_SAMPLES,
    OBB_HANDOFF_FORMAT,
    SEMANTIC_HANDOFF_FORMAT,
)
from backend.contracts.annotations import (
    SEMANTIC_BACKGROUND,
    SEMANTIC_IGNORE,
    Draft,
    Rules,
)
from backend.contracts.datasets.exports.coco_detection_export import (
    CocoDetectionAnnotation,
)
from backend.service.application.annotation_handoff import (
    canonical_coco,
    canonical_obb,
    handoff_root,
)
from backend.service.application.annotation_semantic_masks import checked_mask
from backend.service.application.annotations import digest
from backend.service.application.datasets.exports.formats.common import (
    _build_coco_annotation_entry,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.domain.annotation_obb import corners
from backend.service.domain.annotations import validate_draft
from backend.service.domain.datasets.dataset_version import serialize_dataset_annotation
from backend.service.infrastructure.persistence.annotation_repository import (
    AnnotationRepository,
    annotation_transaction,
)
from backend.workers.datasets.annotation_publication import build_annotation


def _copy_image_into_zip(storage, package: ZipFile, row: dict, filename: str, tick) -> None:
    """流式复制原图进交接 ZIP 并校验 SHA-256 与版本号一致。"""
    source = storage.resolve(row["image_key"])
    hasher = sha256()
    with source.open("rb") as reader, package.open(filename, "w", force_zip64=True) as writer:
        while chunk := reader.read(1024 * 1024):
            hasher.update(chunk)
            writer.write(chunk)
            tick()
    if hasher.hexdigest() != row["image_digest"]:
        raise InvalidRequestError("交接原图与版本摘要不一致")


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """将十六进制颜色字符串解析为 8-bit RGB 三元组。"""
    cleaned = (hex_color or "").strip().lstrip("#")
    if len(cleaned) != 6:
        return (51, 133, 255)
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return (51, 133, 255)


def _build_palette_bytes(enabled_categories) -> list[int]:
    """构建 256 项 Indexed PNG 调色板（0 为背景、id+1 为类别、255 为忽略区域）。"""
    palette = [0] * (256 * 3)
    for cat in enabled_categories:
        pixel_idx = cat.id + 1
        if 1 <= pixel_idx <= 254:
            r, g, b = _hex_to_rgb(cat.color)
            palette[pixel_idx * 3 : pixel_idx * 3 + 3] = [r, g, b]
    palette[255 * 3 : 255 * 3 + 3] = [128, 128, 128]
    return palette


def _export_coco(operations, package: ZipFile, job: dict, version: dict, rows: list[dict], rules: Rules, handoff_id: str, tick) -> dict:
    """导出检测、实例分割与关键点的标准 COCO ZIP 包。"""
    snapshot = version["snapshot"]
    categories = [{"id": item.id, "name": item.name} for item in rules.categories if item.enabled]
    if job["task_type"] == "pose":
        for row in categories:
            row.update(keypoints=rules.keypoint_names, skeleton=[[a + 1, b + 1] for a, b in rules.skeleton])
    images, annotations, entries = [], [], []
    for index, row in enumerate(rows, 1):
        tick(index - 1, len(rows))
        suffix = Path(operations.storage.resolve(row["image_key"])).suffix.lower()
        filename = f"images/{index:05d}{suffix}"
        _copy_image_into_zip(operations.storage, package, row, filename, tick)
        images.append({
            "id": index, "file_name": filename, "width": row["width"], "height": row["height"],
            "amvision_sample_id": row["id"], "amvision_handoff_id": handoff_id,
        })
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
        "format_id": COCO_HANDOFF_FORMAT, "job_id": job["id"],
        "version_id": version["id"], "version_digest": version["digest"],
        "handoff_id": handoff_id, "rules_revision": snapshot["rules_revision"], "samples": entries,
    }
    package.writestr("annotations.json", json.dumps({"images": images, "annotations": annotations, "categories": categories}, ensure_ascii=False))
    package.writestr("annotation-handoff.json", json.dumps(manifest, ensure_ascii=False))
    return manifest


def _export_obb(operations, package: ZipFile, job: dict, version: dict, rows: list[dict], rules: Rules, handoff_id: str, tick) -> dict:
    """导出旋转框标注为 YOLO-OBB ZIP（images + labels/*.txt + classes.txt + 清单）。"""
    snapshot = version["snapshot"]
    enabled = sorted([item for item in rules.categories if item.enabled], key=lambda item: item.id)
    cat_to_idx = {item.id: idx for idx, item in enumerate(enabled)}
    categories = [{"index": idx, "category_id": item.id, "name": item.name} for idx, item in enumerate(enabled)]
    entries = []
    for index, row in enumerate(rows, 1):
        tick(index - 1, len(rows))
        suffix = Path(operations.storage.resolve(row["image_key"])).suffix.lower()
        img_file = f"images/{index:05d}{suffix}"
        label_file = f"labels/{index:05d}.txt"
        _copy_image_into_zip(operations.storage, package, row, img_file, tick)
        width, height = row["width"], row["height"]
        draft = Draft.model_validate(row["draft"])
        validate_draft(draft, "obb", rules, width, height)
        lines = []
        signatures = {}
        for obj in draft.objects:
            pts = corners(obj.bbox, obj.rotation)
            norm = [coord for px, py in pts for coord in (px / width, py / height)]
            cls_idx = cat_to_idx[obj.category_id]
            coord_text = " ".join(f"{val:.8f}" for val in norm)
            lines.append(f"{cls_idx} {coord_text}")
            signatures[obj.id] = digest(canonical_obb(obj.category_id, norm))
        package.writestr(label_file, "\n".join(lines) + ("\n" if lines else ""))
        entries.append({
            "id": row["id"], "revision": row["revision"], "image_digest": row["image_digest"],
            "width": width, "height": height, "file_name": row["file_name"],
            "image_file": img_file, "label_file": label_file, "objects": signatures,
        })
    manifest = {
        "format_id": OBB_HANDOFF_FORMAT, "job_id": job["id"],
        "version_id": version["id"], "version_digest": version["digest"],
        "handoff_id": handoff_id, "rules_revision": snapshot["rules_revision"],
        "categories": categories, "samples": entries,
    }
    package.writestr("classes.txt", "\n".join(item.name for item in enabled) + ("\n" if enabled else ""))
    package.writestr("annotation-handoff.json", json.dumps(manifest, ensure_ascii=False))
    return manifest


def _export_semantic(operations, package: ZipFile, job: dict, version: dict, rows: list[dict], rules: Rules, handoff_id: str, tick) -> dict:
    """导出语义分割标注为索引 PNG 掩膜 ZIP（images + masks/*.png + palette.json + 清单）。"""
    snapshot = version["snapshot"]
    enabled = sorted([item for item in rules.categories if item.enabled], key=lambda item: item.id)
    max_cid = max((item.id for item in enabled), default=-1)
    bit_depth = 8 if max_cid + 1 <= 254 else 16
    ignore_index = 255 if bit_depth == 8 else SEMANTIC_IGNORE
    palette_bytes = _build_palette_bytes(enabled) if bit_depth == 8 else None
    categories = [
        {"index": item.id + 1, "category_id": item.id, "name": item.name, "color": item.color}
        for item in enabled
    ]
    entries = []
    for index, row in enumerate(rows, 1):
        tick(index - 1, len(rows))
        suffix = Path(operations.storage.resolve(row["image_key"])).suffix.lower()
        img_file = f"images/{index:05d}{suffix}"
        mask_file = f"masks/{index:05d}.png"
        _copy_image_into_zip(operations.storage, package, row, img_file, tick)
        width, height = row["width"], row["height"]
        draft = Draft.model_validate(row["draft"])
        validate_draft(draft, "semantic-segmentation", rules, width, height)
        raw = checked_mask(operations.storage, row, draft.semantic_mask) if draft.semantic_mask else bytes(width * height * 2)
        if bit_depth == 8:
            arr = np.frombuffer(raw, dtype="<u2").reshape((height, width)).copy()
            arr[arr == SEMANTIC_IGNORE] = ignore_index
            img = Image.fromarray(arr.astype(np.uint8), mode="P")
            img.putpalette(palette_bytes)
        else:
            img = Image.frombytes("I;16", (width, height), raw)
        png_buf = BytesIO()
        img.save(png_buf, format="PNG")
        package.writestr(mask_file, png_buf.getvalue())
        entries.append({
            "id": row["id"], "revision": row["revision"], "image_digest": row["image_digest"],
            "width": width, "height": height, "file_name": row["file_name"],
            "image_file": img_file, "mask_file": mask_file,
            "mask_sha256": draft.semantic_mask.sha256 if draft.semantic_mask else sha256(raw).hexdigest(),
        })
    palette_doc = {
        "bit_depth": bit_depth,
        "background_index": SEMANTIC_BACKGROUND,
        "ignore_index": ignore_index,
        "categories": categories,
    }
    manifest = {
        "format_id": SEMANTIC_HANDOFF_FORMAT, "job_id": job["id"],
        "version_id": version["id"], "version_digest": version["digest"],
        "handoff_id": handoff_id, "rules_revision": snapshot["rules_revision"],
        **palette_doc, "samples": entries,
    }
    package.writestr("palette.json", json.dumps(palette_doc, ensure_ascii=False, indent=2))
    package.writestr("annotation-handoff.json", json.dumps(manifest, ensure_ascii=False))
    return manifest


def export_handoff(operations, task, job, tick):
    """输出范围固定且包含草稿、规则、图像和版本身份，按任务类型选择导出格式。"""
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
    handoff_id = task.task_id
    prefix = handoff_root(job, handoff_id, task.current_attempt_no)
    operations.staged_prefixes.append(prefix)
    zip_path = operations.storage.resolve(f"{prefix}/handoff.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(zip_path, "w", compression=ZIP_DEFLATED, compresslevel=1) as package:
        if job["task_type"] == "obb":
            manifest = _export_obb(operations, package, job, version, rows, rules, handoff_id, tick)
            fmt = "yolo-obb-zip"
        elif job["task_type"] == "semantic-segmentation":
            manifest = _export_semantic(operations, package, job, version, rows, rules, handoff_id, tick)
            fmt = "semantic-mask-zip"
        else:
            manifest = _export_coco(operations, package, job, version, rows, rules, handoff_id, tick)
            fmt = "coco-json"
    operations.storage.write_json(f"{prefix}/manifest.json", manifest)
    result = {
        "handoff_id": handoff_id,
        "version_id": version["id"],
        "version_number": version["number"],
        "sample_count": len(rows),
        "format": fmt,
    }

    def persist(unit):
        """交接只在后台任务原子成功后出现在历史中。"""
        AnnotationRepository(unit.session).event(job_id, "handoff.exported", task.created_by, result, handoff_id)

    return result, persist
