"""外部标注交接历史、多格式差异预览（COCO / YOLO-OBB / 语义掩膜 PNG）与草稿 CAS 应用。"""

import json
from collections import defaultdict
from gzip import compress
from io import BytesIO
from math import isfinite
from pathlib import PurePosixPath
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import numpy as np
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import func, select

from backend.contracts.annotation_handoff import (
    COCO_HANDOFF_FORMAT,
    HANDOFF_MAX_ZIP_MEMBERS,
    HANDOFF_MAX_ZIP_UNCOMPRESSED_BYTES,
    HANDOFF_TYPES,
    OBB_HANDOFF_FORMAT,
    SEMANTIC_HANDOFF_FORMAT,
    CocoReturn,
)
from backend.contracts.annotations import (
    SEMANTIC_BACKGROUND,
    SEMANTIC_IGNORE,
    Draft,
    Rules,
)
from backend.service.application.annotation_semantic_masks import (
    checked_mask,
    inspect_mask,
    mask_key,
)
from backend.service.application.annotation_sources import source_draft
from backend.service.application.annotations import AnnotationService, digest
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceConflictError,
    ResourceNotFoundError,
)
from backend.service.domain.annotation_obb import from_polygon_with_tolerance
from backend.service.domain.annotations import validate_draft
from backend.service.infrastructure.persistence.annotation_orm import (
    AnnotationEventRecord,
)
from backend.service.infrastructure.persistence.annotation_repository import (
    annotation_transaction,
)


def handoff_root(job: dict, handoff_id: str, attempt: int) -> str:
    """按服务端项目、作业、交接身份和执行次数定位受管目录。"""
    return f"projects/{job['project_id']}/annotations/{job['id']}/handoffs/{handoff_id}/{attempt}"


def canonical_coco(obj: dict, category_id: int) -> dict:
    """比较图形字段，忽略工具重排的 COCO 身份、面积和展示属性。"""
    return {"category_id": category_id, "bbox": obj.get("bbox"), "segmentation": obj.get("segmentation"), "keypoints": obj.get("keypoints") or []}


def canonical_obb(category_id: int, norm_coords: list[float]) -> dict:
    """按 6 位小数精度生成规范 OBB 签名，避免文本序列化舍入造成假变更。"""
    return {"category_id": category_id, "polygon": [round(float(val), 6) for val in norm_coords]}


def _read_bounded_zip(content: bytes) -> dict[str, bytes]:
    """安全解压回传 ZIP，限制成员数量、总大小与路径穿越。"""
    try:
        with ZipFile(BytesIO(content)) as archive:
            infos = [info for info in archive.infolist() if not info.is_dir()]
            if len(infos) > HANDOFF_MAX_ZIP_MEMBERS:
                raise InvalidRequestError("回传压缩包内文件数量超出限制")
            total_uncompressed = 0
            files: dict[str, bytes] = {}
            for info in infos:
                norm_name = info.filename.replace("\\", "/").lstrip("/")
                parts = PurePosixPath(norm_name).parts
                if not norm_name or ".." in parts or ":" in parts[0]:
                    raise InvalidRequestError("回传压缩包包含非法文件路径")
                total_uncompressed += max(0, info.file_size)
                if total_uncompressed > HANDOFF_MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise InvalidRequestError("回传压缩包解压后体积超出限制")
                data = archive.read(info)
                if len(data) + sum(len(item) for item in files.values()) > HANDOFF_MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise InvalidRequestError("回传压缩包实际解压内容超出限制")
                files[norm_name] = data
            return files
    except BadZipFile as exc:
        raise InvalidRequestError("请上传有效的 ZIP 回传压缩包") from exc


def _validate_zip_manifest(files: dict[str, bytes], manifest: dict, expected_format: str) -> dict:
    """确认回传 ZIP 内的清单归属当前交接版本且格式一致。"""
    raw = files.get("annotation-handoff.json")
    if raw is None:
        raise InvalidRequestError("回传 ZIP 缺少 annotation-handoff.json 身份清单")
    try:
        returned = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise InvalidRequestError("annotation-handoff.json 格式无效") from exc
    if not isinstance(returned, dict) or returned.get("format_id") != expected_format:
        raise InvalidRequestError("回传 ZIP 格式与交接类型不匹配")
    for field in ("handoff_id", "job_id", "version_id", "version_digest"):
        if returned.get(field) != manifest.get(field):
            raise InvalidRequestError("回传 ZIP 不属于当前交接包或版本")
    return returned


class AnnotationHandoffs:
    """只从成功交接和对应份额创建回传预览。"""

    def __init__(self, factory, storage):
        self.factory = factory
        self.storage = storage
        self.service = AnnotationService(factory, storage)

    def list(self, job_id: str, *, offset: int, limit: int) -> dict:
        """从成功任务的原子回执分页读取交接历史。"""
        with annotation_transaction(self.factory) as repo:
            event = AnnotationEventRecord
            where = (event.job_id == job_id, event.action == "handoff.exported")
            total = repo.session.scalar(select(func.count()).select_from(event).where(*where))
            rows = repo.session.scalars(select(event).where(*where).order_by(event.created_at.desc(), event.id.desc()).offset(offset).limit(limit)).all()
            items = [{**row.payload, "created_at": row.created_at, "created_by": row.actor} for row in rows]
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def export(self, job: dict, body, actor: str) -> dict:
        """创建异步导出任务，冻结既有标注版本与指定范围。"""
        if job["task_type"] not in HANDOFF_TYPES:
            raise InvalidRequestError("当前标注类型不支持外部交接")
        self.service.require_available(job)
        with annotation_transaction(self.factory) as repo:
            repo.require_version(job["id"], body.version_id)
        task = self.service.submit(job["id"], "handoff", body.request_id, body.model_dump(mode="json"), actor)
        return {"task_id": task.task_id}

    def resolve(self, job: dict, handoff_id: str) -> str:
        """只开放当前作业成功交接的文件，路径完全由受管任务身份决定。"""
        task = self.service.jobs.tasks.get_task(handoff_id).task
        if (task.project_id != job["project_id"] or task.task_kind != "annotation-workspace"
                or task.task_spec.get("job_id") != job["id"] or task.task_spec.get("operation") != "handoff"
                or task.state != "succeeded"):
            raise ResourceNotFoundError("找不到已完成的交接")
        return handoff_root(job, handoff_id, task.current_attempt_no)

    def preview(self, job: dict, handoff_id: str, content: bytes, actor: str) -> dict:
        """按交接格式分发预览逻辑：校验身份、类别、几何与修订，不直接写草稿。"""
        root = self.resolve(job, handoff_id)
        manifest = self.storage.read_json(f"{root}/manifest.json")
        format_id = manifest.get("format_id", COCO_HANDOFF_FORMAT)
        if format_id == OBB_HANDOFF_FORMAT:
            return self._preview_obb(job, handoff_id, root, manifest, content, actor)
        if format_id == SEMANTIC_HANDOFF_FORMAT:
            return self._preview_semantic(job, handoff_id, root, manifest, content, actor)
        return self._preview_coco(job, handoff_id, root, manifest, content, actor)

    def _preview_coco(self, job: dict, handoff_id: str, root: str, manifest: dict, content: bytes, actor: str) -> dict:
        """校验 COCO JSON 回传并生成差异预览。"""
        try:
            external = CocoReturn.model_validate_json(content)
        except ValidationError as exc:
            fields = [".".join(str(part) for part in error["loc"]) for error in exc.errors(include_input=False)[:5]]
            raise InvalidRequestError("回传需要含交接身份的 COCO JSON", details={"fields": fields}) from exc
        expected = {entry["id"]: entry for entry in manifest["samples"]}
        images = {}
        returned_ids = set()
        for row in external.images:
            identity = row.amvision_sample_id
            if row.amvision_handoff_id != handoff_id or identity not in expected:
                raise InvalidRequestError("回传包含不属于本交接的样本身份")
            if identity in returned_ids or row.id in images:
                raise InvalidRequestError("回传包含重复的图片身份")
            images[row.id] = row
            returned_ids.add(identity)
        grouped = defaultdict(list)
        object_ids = set()
        for obj in external.annotations:
            if obj.id in object_ids or obj.image_id not in images:
                raise InvalidRequestError("回传存在重复对象或未知图片引用")
            grouped[obj.image_id].append(obj)
            object_ids.add(obj.id)
        with annotation_transaction(self.factory) as repo:
            job = repo.job(job["id"])
            self.service.require_available(job)
            version = repo.version(job["id"], manifest["version_id"])
            if version["digest"] != manifest["version_digest"]:
                raise ResourceConflictError("交接所用标注版本已变化")
            baseline = {row["id"]: row["draft"] for row in version["snapshot"]["samples"] if row["id"] in expected}
            samples = {identity: repo.sample(job["id"], identity) for identity in returned_ids}
        rules = Rules.model_validate(version["snapshot"]["rules"])
        name_to_category = {category.name: category.id for category in rules.categories if category.enabled}
        mapping = {}
        used_categories = set()
        for category in external.categories:
            if category.id in mapping or category.name not in name_to_category or category.name in used_categories:
                raise InvalidRequestError("回传类别重复或不在交接规则中")
            mapping[category.id] = name_to_category[category.name]
            used_categories.add(category.name)

        changes, rows = {}, []
        incoming = {row.amvision_sample_id: row for row in images.values()}
        for identity, entry in expected.items():
            row = {"sample_id": identity, "file_name": entry["file_name"], "base_revision": entry["revision"]}
            if identity not in incoming:
                rows.append({**row, "state": "missing"})
                continue
            image, sample = incoming[identity], samples[identity]
            row["current_revision"] = sample["revision"]
            if (image.width, image.height) != (entry["width"], entry["height"]):
                rows.append({**row, "state": "invalid", "reason": "图片尺寸与交接快照不一致"})
                continue
            if (job["rules_revision"] != manifest["rules_revision"] or sample["revision"] != entry["revision"]
                    or sample["image_digest"] != entry["image_digest"]):
                rows.append({**row, "state": "conflict", "reason": "本地样本或规则已变化"})
                continue
            try:
                draft, difference = return_draft(grouped[image.id], baseline[identity], mapping, entry, handoff_id)
                validate_draft(draft, job["task_type"], rules, entry["width"], entry["height"])
                if job["task_type"] == "segmentation":
                    from backend.service.application.annotation_instance_masks import (
                        instance_mask,
                    )

                    for obj in draft.objects:
                        instance_mask(obj, entry["width"], entry["height"])
            except (InvalidRequestError, ValidationError, KeyError, IndexError, TypeError, OverflowError) as exc:
                reason = str(exc) if isinstance(exc, InvalidRequestError) else "回传对象类别或几何无效"
                rows.append({**row, "state": "invalid", "reason": reason})
                continue
            changed = any(difference.values())
            rows.append({**row, **difference, "state": "ready" if changed else "unchanged"})
            if changed:
                changes[identity] = {"revision": entry["revision"], "image_digest": entry["image_digest"], "draft": draft.model_dump(mode="json")}
        preview_id = uuid4().hex
        self.storage.write_json(f"{root}/returns/{preview_id}.json", {
            "rules_revision": manifest["rules_revision"], "job_revision": job["revision"], "changes": changes,
            "version_id": version["id"], "creator": actor,
        })
        return {"preview_id": preview_id, "expected_revision": job["revision"], "rows": rows}

    def _preview_obb(self, job: dict, handoff_id: str, root: str, manifest: dict, content: bytes, actor: str) -> dict:
        """校验 YOLO-OBB ZIP 回传，恢复旋转框参数并生成差异预览。"""
        files = _read_bounded_zip(content)
        _validate_zip_manifest(files, manifest, OBB_HANDOFF_FORMAT)
        expected = {entry["id"]: entry for entry in manifest["samples"]}
        with annotation_transaction(self.factory) as repo:
            job = repo.job(job["id"])
            self.service.require_available(job)
            version = repo.version(job["id"], manifest["version_id"])
            if version["digest"] != manifest["version_digest"]:
                raise ResourceConflictError("交接所用标注版本已变化")
            baseline = {row["id"]: row["draft"] for row in version["snapshot"]["samples"] if row["id"] in expected}
            samples = {identity: repo.sample(job["id"], identity) for identity in expected}
        rules = Rules.model_validate(version["snapshot"]["rules"])
        idx_to_cat = {
            int(item["index"]): int(item["category_id"])
            for item in manifest.get("categories", [])
        }
        enabled_ids = {cat.id for cat in rules.categories if cat.enabled}
        changes, rows = {}, []
        for identity, entry in expected.items():
            row = {"sample_id": identity, "file_name": entry["file_name"], "base_revision": entry["revision"]}
            label_file = entry["label_file"]
            if label_file not in files:
                rows.append({**row, "state": "missing"})
                continue
            sample = samples[identity]
            row["current_revision"] = sample["revision"]
            if (job["rules_revision"] != manifest["rules_revision"] or sample["revision"] != entry["revision"]
                    or sample["image_digest"] != entry["image_digest"]):
                rows.append({**row, "state": "conflict", "reason": "本地样本或规则已变化"})
                continue
            try:
                text_body = files[label_file].decode("utf-8")
                draft, difference = return_obb_draft(
                    text_body, baseline[identity], entry, idx_to_cat, enabled_ids, handoff_id
                )
                validate_draft(draft, "obb", rules, entry["width"], entry["height"])
            except (InvalidRequestError, ValidationError, UnicodeDecodeError, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
                reason = str(exc) if isinstance(exc, InvalidRequestError) else "回传 OBB 标注格式或旋转矩形几何无效"
                rows.append({**row, "state": "invalid", "reason": reason})
                continue
            changed = any(difference.values())
            rows.append({**row, **difference, "state": "ready" if changed else "unchanged"})
            if changed:
                changes[identity] = {"revision": entry["revision"], "image_digest": entry["image_digest"], "draft": draft.model_dump(mode="json")}
        preview_id = uuid4().hex
        self.storage.write_json(f"{root}/returns/{preview_id}.json", {
            "rules_revision": manifest["rules_revision"], "job_revision": job["revision"], "changes": changes,
            "version_id": version["id"], "creator": actor,
        })
        return {"preview_id": preview_id, "expected_revision": job["revision"], "rows": rows}

    def _preview_semantic(self, job: dict, handoff_id: str, root: str, manifest: dict, content: bytes, actor: str) -> dict:
        """校验索引 PNG 掩膜 ZIP 回传并计算像素级变化。"""
        files = _read_bounded_zip(content)
        _validate_zip_manifest(files, manifest, SEMANTIC_HANDOFF_FORMAT)
        expected = {entry["id"]: entry for entry in manifest["samples"]}
        with annotation_transaction(self.factory) as repo:
            job = repo.job(job["id"])
            self.service.require_available(job)
            version = repo.version(job["id"], manifest["version_id"])
            if version["digest"] != manifest["version_digest"]:
                raise ResourceConflictError("交接所用标注版本已变化")
            baseline_rows = {row["id"]: row for row in version["snapshot"]["samples"] if row["id"] in expected}
            samples = {identity: repo.sample(job["id"], identity) for identity in expected}
        rules = Rules.model_validate(version["snapshot"]["rules"])
        ignore_index = int(manifest.get("ignore_index", SEMANTIC_IGNORE))
        allowed_pixels = {SEMANTIC_BACKGROUND, SEMANTIC_IGNORE} | {cat.id + 1 for cat in rules.categories if cat.enabled}
        preview_id = uuid4().hex
        changes, rows = {}, []

        for identity, entry in expected.items():
            row = {"sample_id": identity, "file_name": entry["file_name"], "base_revision": entry["revision"]}
            mask_file = entry["mask_file"]
            if mask_file not in files:
                rows.append({**row, "state": "missing"})
                continue
            sample = samples[identity]
            row["current_revision"] = sample["revision"]
            if (job["rules_revision"] != manifest["rules_revision"] or sample["revision"] != entry["revision"]
                    or sample["image_digest"] != entry["image_digest"]):
                rows.append({**row, "state": "conflict", "reason": "本地样本或规则已变化"})
                continue
            width, height = entry["width"], entry["height"]
            try:
                with Image.open(BytesIO(files[mask_file])) as png:
                    if png.format != "PNG":
                        raise InvalidRequestError("语义掩膜必须为 PNG 格式")
                    if png.size != (width, height):
                        raise InvalidRequestError("回传掩膜尺寸与原图不一致")
                    if png.mode not in {"L", "P", "I;16", "I"}:
                        raise InvalidRequestError("回传掩膜必须为单通道索引或 16 位灰度 PNG")
                    arr = np.asarray(png, dtype=np.int64)
                if arr.ndim != 2:
                    raise InvalidRequestError("回传掩膜不能包含多通道颜色数据")
                if ignore_index != SEMANTIC_IGNORE:
                    arr = np.where(arr == ignore_index, SEMANTIC_IGNORE, arr)
                unique_vals = {int(v) for v in np.unique(arr)}
                if not unique_vals <= allowed_pixels:
                    raise InvalidRequestError("回传掩膜包含未定义或已停用的类别索引")
                raw_u16 = arr.astype("<u2").tobytes()
                gz_bytes = compress(raw_u16, compresslevel=1, mtime=0)
                mask_obj, _ = inspect_mask(gz_bytes, width, height)
                draft = Draft.model_validate({"semantic_mask": mask_obj.model_dump(mode="json")})
                validate_draft(draft, "semantic-segmentation", rules, width, height)
                base_row = baseline_rows[identity]
                base_draft = Draft.model_validate(base_row["draft"])
                base_raw = checked_mask(self.storage, base_row, base_draft.semantic_mask) if base_draft.semantic_mask else bytes(width * height * 2)
                changed_pixels = int(
                    np.count_nonzero(np.frombuffer(raw_u16, dtype="<u2") != np.frombuffer(base_raw, dtype="<u2"))
                )
            except (InvalidRequestError, ValidationError, OSError, ValueError, TypeError) as exc:
                reason = str(exc) if isinstance(exc, InvalidRequestError) else "回传语义掩膜 PNG 无效"
                rows.append({**row, "state": "invalid", "reason": reason})
                continue

            if changed_pixels == 0:
                rows.append({**row, "changed_pixels": 0, "changed_ratio": 0.0, "state": "unchanged"})
            else:
                staged_mask_key = f"{root}/returns/{preview_id}/masks/{identity}.gz"
                self.storage.write_bytes(staged_mask_key, gz_bytes)
                rows.append({
                    **row,
                    "changed_pixels": changed_pixels,
                    "changed_ratio": round(changed_pixels / max(1, width * height), 6),
                    "state": "ready",
                })
                changes[identity] = {
                    "revision": entry["revision"],
                    "image_digest": entry["image_digest"],
                    "draft": draft.model_dump(mode="json"),
                    "staged_mask_key": staged_mask_key,
                }
        self.storage.write_json(f"{root}/returns/{preview_id}.json", {
            "rules_revision": manifest["rules_revision"], "job_revision": job["revision"], "changes": changes,
            "version_id": version["id"], "creator": actor,
        })
        return {"preview_id": preview_id, "expected_revision": job["revision"], "rows": rows}

    def apply(self, job: dict, handoff_id: str, preview_id: str, body, actor: str) -> dict:
        """所选回传样本在一个事务中更新，清空旧审核并保留幂等回执。"""
        root = self.resolve(job, handoff_id)
        key = f"{root}/returns/{preview_id}.json"
        if not self.storage.resolve(key).is_file():
            raise ResourceNotFoundError("找不到回传预览")
        preview = self.storage.read_json(key)
        selected = set(body.sample_ids)
        changes = preview["changes"]
        if not selected <= changes.keys():
            raise InvalidRequestError("仅能应用预览中可用且有变化的样本")
        signature = digest({"handoff": handoff_id, "preview": preview_id, "request": body.model_dump(mode="json")})
        with annotation_transaction(self.factory) as repo:
            repo.lock_job(job["id"])
            if receipt := repo.receipt(job["id"], body.request_id):
                if receipt["action"] != "handoff.applied" or receipt["payload"].get("signature") != signature:
                    raise ResourceConflictError("请求身份与原操作不一致")
                return receipt["payload"]["result"]
            job = repo.job(job["id"])
            self.service.require_available(job)
            if job["revision"] != body.expected_revision or body.expected_revision != preview["job_revision"] or job["rules_revision"] != preview["rules_revision"]:
                raise ResourceConflictError("作业已变化，请重新预览回传文件")
            if repo.active_writers(job["id"], job["project_id"], operations={"restore"}):
                raise ResourceConflictError("作业正在恢复，请稍后重新预览")
            sample_rows = {}
            for identity in body.sample_ids:
                sample = repo.sample(job["id"], identity)
                if sample["revision"] != changes[identity]["revision"] or sample["image_digest"] != changes[identity]["image_digest"]:
                    raise ResourceConflictError("回传样本已变化，请重新预览", details={"sample_id": identity})
                sample_rows[identity] = sample
            for identity in body.sample_ids:
                change = changes[identity]
                staged_mask_key = change.get("staged_mask_key")
                if staged_mask_key:
                    sample = sample_rows[identity]
                    gz_bytes = self.storage.resolve(staged_mask_key).read_bytes()
                    mask_meta = change["draft"]["semantic_mask"]
                    actual, _ = inspect_mask(gz_bytes, sample["width"], sample["height"])
                    if actual.sha256 != mask_meta["sha256"]:
                        raise InvalidRequestError("暂存语义掩膜已损坏，请重新预览")
                    self.storage.write_bytes_if_absent(mask_key(sample, actual.sha256), gz_bytes)
            repo.cas_job(job["id"], body.expected_revision)
            for identity in body.sample_ids:
                change = changes[identity]
                repo.update_sample(job["id"], identity, change["revision"], draft=change["draft"], status="draft", review={})
            result = {"applied": len(selected), "job_revision": body.expected_revision + 1}
            repo.event(job["id"], "handoff.applied", actor, {
                "signature": signature, "result": result, "handoff_id": handoff_id,
                "preview_id": preview_id, "version_id": preview["version_id"], "sample_ids": body.sample_ids,
            }, body.request_id)
        return result


def return_draft(objects, baseline: dict, category_mapping: dict, entry: dict, handoff_id: str) -> tuple[Draft, dict]:
    """保留未变对象的原编辑数据；转换新增及修改的 COCO 几何。"""
    previous = {obj["id"]: obj for obj in baseline["objects"]}
    replacements = {}
    for ordinal, item in enumerate(objects):
        category_id = category_mapping[item.category_id]
        identity = item.amvision_annotation_id
        if identity:
            if identity not in previous:
                raise InvalidRequestError("回传引用原图中不存在的对象")
        else:
            identity = f"external-{digest([handoff_id, entry['id'], item.id, ordinal])[:32]}"
        if identity in replacements:
            raise InvalidRequestError("回传包含同一样本中的重复对象身份")
        if entry["objects"].get(identity) == digest(canonical_coco(item.model_dump(), category_id)):
            replacements[identity] = previous[identity]
        else:
            replacements[identity] = source_draft([{
                "annotation_id": identity, "category_id": category_id, "bbox_xywh": item.bbox,
                "segmentation": item.segmentation, "keypoints": item.keypoints,
            }])["objects"][0]
    difference = {
        "added": len(replacements.keys() - previous.keys()),
        "removed": len(previous.keys() - replacements.keys()),
        "modified": sum(previous[key] != replacements[key] for key in previous.keys() & replacements.keys()),
    }
    if not any(difference.values()):
        return Draft.model_validate(baseline), difference
    order = dict.fromkeys([*previous, *replacements])
    result = Draft.model_validate({"objects": [replacements[key] for key in order if key in replacements]})
    return result, difference


def return_obb_draft(
    text_body: str,
    baseline: dict,
    entry: dict,
    idx_to_cat: dict[int, int],
    enabled_ids: set[int],
    handoff_id: str,
) -> tuple[Draft, dict]:
    """解析 YOLO-OBB 标签文本，匹配基线未变对象并恢复修改/新增的旋转框。"""
    width, height = entry["width"], entry["height"]
    sig_to_baseline_ids: dict[str, list[str]] = defaultdict(list)
    prev_by_id = {obj["id"]: obj for obj in baseline["objects"]}
    for obj in baseline["objects"]:
        sig = entry["objects"].get(obj["id"])
        if sig:
            sig_to_baseline_ids[sig].append(obj["id"])

    parsed_items = []
    for raw_line in text_body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 9:
            raise InvalidRequestError("YOLO-OBB 标签每行必须包含类别编号与 8 个归一化角点坐标")
        cls_idx = int(parts[0])
        if cls_idx not in idx_to_cat or idx_to_cat[cls_idx] not in enabled_ids:
            raise InvalidRequestError("YOLO-OBB 标签包含无效或已停用类别编号")
        category_id = idx_to_cat[cls_idx]
        norm_coords = [float(token) for token in parts[1:]]
        if not all(isfinite(v) and -0.01 <= v <= 1.01 for v in norm_coords):
            raise InvalidRequestError("YOLO-OBB 归一化角点坐标越界或无效")
        sig = digest(canonical_obb(category_id, norm_coords))
        parsed_items.append((category_id, norm_coords, sig))

    matched_objs: dict[str, dict] = {}
    used_baseline_ids: set[str] = set()
    unmatched_items = []
    for ordinal, (category_id, norm_coords, sig) in enumerate(parsed_items):
        pool = sig_to_baseline_ids.get(sig)
        if pool:
            oid = pool.pop(0)
            used_baseline_ids.add(oid)
            matched_objs[oid] = prev_by_id[oid]
        else:
            unmatched_items.append((ordinal, category_id, norm_coords))

    remaining_baseline_ids = [obj["id"] for obj in baseline["objects"] if obj["id"] not in used_baseline_ids]
    modified_count = min(len(remaining_baseline_ids), len(unmatched_items))
    added_count = max(0, len(unmatched_items) - len(remaining_baseline_ids))
    removed_count = max(0, len(remaining_baseline_ids) - len(unmatched_items))

    final_objects: list[dict] = []
    unmatched_cursor = 0
    for obj in baseline["objects"]:
        oid = obj["id"]
        if oid in matched_objs:
            final_objects.append(matched_objs[oid])
        elif unmatched_cursor < len(unmatched_items):
            ordinal, category_id, norm_coords = unmatched_items[unmatched_cursor]
            unmatched_cursor += 1
            px_poly = [val * (width if i % 2 == 0 else height) for i, val in enumerate(norm_coords)]
            bbox, rotation = from_polygon_with_tolerance(px_poly, min_tol=0.05, tol_scale=5e-4)
            final_objects.append({
                "id": oid,
                "category_id": category_id,
                "bbox": list(bbox),
                "polygons": [],
                "rle": None,
                "keypoints": [],
                "rotation": rotation,
            })

    while unmatched_cursor < len(unmatched_items):
        ordinal, category_id, norm_coords = unmatched_items[unmatched_cursor]
        unmatched_cursor += 1
        px_poly = [val * (width if i % 2 == 0 else height) for i, val in enumerate(norm_coords)]
        bbox, rotation = from_polygon_with_tolerance(px_poly, min_tol=0.05, tol_scale=5e-4)
        ext_id = f"external-{digest([handoff_id, entry['id'], ordinal])[:32]}"
        final_objects.append({
            "id": ext_id,
            "category_id": category_id,
            "bbox": list(bbox),
            "polygons": [],
            "rle": None,
            "keypoints": [],
            "rotation": rotation,
        })

    difference = {"added": added_count, "removed": removed_count, "modified": modified_count}
    if not any(difference.values()):
        return Draft.model_validate(baseline), difference
    return Draft.model_validate({"objects": final_objects}), difference
