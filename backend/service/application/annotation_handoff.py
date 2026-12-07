"""外部 COCO 的受管交接历史、差异预览和草稿 CAS 应用。"""

from collections import defaultdict
import json
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import func, select

from backend.contracts.annotation_handoff import HANDOFF_TYPES, CocoReturn
from backend.contracts.annotations import Draft, Rules
from backend.service.application.annotation_sources import source_draft
from backend.service.application.annotations import AnnotationService, digest
from backend.service.application.errors import InvalidRequestError, ResourceConflictError, ResourceNotFoundError
from backend.service.domain.annotations import validate_draft
from backend.service.infrastructure.persistence.annotation_orm import AnnotationEventRecord
from backend.service.infrastructure.persistence.annotation_repository import annotation_transaction


def handoff_root(job: dict, handoff_id: str, attempt: int) -> str:
    """按服务端项目、作业、交接身份和执行次数定位受管目录。"""
    return f"projects/{job['project_id']}/annotations/{job['id']}/handoffs/{handoff_id}/{attempt}"


def canonical_coco(obj: dict, category_id: int) -> dict:
    """比较图形字段，忽略工具重排的 COCO 身份、面积和展示属性。"""
    return {"category_id": category_id, "bbox": obj.get("bbox"), "segmentation": obj.get("segmentation"), "keypoints": obj.get("keypoints") or []}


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
            raise InvalidRequestError("当前标注类型不支持 COCO 交接")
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
        """校验身份、类别、几何和修订，保存待确认内容，不写草稿。"""
        root = self.resolve(job, handoff_id)
        manifest = self.storage.read_json(f"{root}/manifest.json")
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
                    from backend.service.application.annotation_instance_masks import instance_mask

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
            for identity in body.sample_ids:
                sample = repo.sample(job["id"], identity)
                if sample["revision"] != changes[identity]["revision"] or sample["image_digest"] != changes[identity]["image_digest"]:
                    raise ResourceConflictError("回传样本已变化，请重新预览", details={"sample_id": identity})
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
