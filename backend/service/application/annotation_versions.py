"""不可变标注版本的对比与发布范围，供 API 和 worker 共用。"""

from collections import Counter
from backend.contracts.annotations import Rules
from backend.service.application.annotation_sources import source_draft
from backend.service.application.annotations import digest
from backend.service.application.errors import InvalidRequestError


def publication_rows(snapshot, task_type, mode, storage, *, tick=None):
    """固定审核子集；完整来源中只替换已通过的样本。"""
    approved = {
        s["id"]: s
        for s in snapshot["samples"]
        if s["status"] == "approved" and s["draft"]["disposition"] != "skipped"
    }
    if not approved:
        raise InvalidRequestError("该标注版本没有已复核样本")
    rows = list(approved.values())
    if mode == "preserve_source":
        source = snapshot["source"]
        rules = Rules.model_validate(snapshot["rules"])
        if (
            source["kind"] != "dataset_version_snapshot"
            or source["task_type"] != task_type
        ):
            raise InvalidRequestError("完整来源发布要求同类型数据集快照")
        if {c["id"]: c["name"] for c in source["categories"]} != {
            c.id: c.name for c in rules.categories
        }:
            raise InvalidRequestError("完整来源发布需要兼容的类别身份与名称")
        rows = []
        for item in storage.read_json(source["manifest_key"]):
            if tick:
                tick()
            if item["id"] in approved:
                rows.append(approved[item["id"]])
                continue
            if task_type == "anomaly":
                rows.append({**item, "draft": item["source"]["anomaly_draft"]})
                continue
            annotations = item["source"]["annotations"]
            if task_type == "pose":
                from backend.service.domain.annotation_pose import require_pose_source

                require_pose_source(source, rules, {a["category_id"] for a in annotations})
            rows.append({**item, "draft": source_draft(annotations, item["source"].get("semantic_mask"))})
    elif mode != "approved":
        raise InvalidRequestError("未知发布范围")
    return rows, approved


def _approved_diff_summary(snapshot, approved, task_type):
    """统计已通过样本相对于作业初始来源标注的对象新增、修改与删除数。"""
    source = snapshot.get("source") or {}
    same_source = (
        source.get("kind") == "dataset_version_snapshot"
        and source.get("task_type") == task_type
    )
    added = modified = deleted = 0
    for sample in approved.values():
        current_objs = {
            obj["id"]: obj for obj in (sample.get("draft") or {}).get("objects", [])
        }
        if not same_source:
            added += len(current_objs)
            continue
        raw_source = sample.get("source") or {}
        if task_type == "anomaly":
            base_draft = raw_source.get("anomaly_draft") or {"objects": []}
        else:
            base_draft = source_draft(
                raw_source.get("annotations") or [], raw_source.get("semantic_mask")
            )
        base_objs = {obj["id"]: obj for obj in base_draft.get("objects", [])}
        added += sum(1 for key in current_objs if key not in base_objs)
        deleted += sum(1 for key in base_objs if key not in current_objs)
        modified += sum(
            1
            for key, obj in current_objs.items()
            if key in base_objs and base_objs[key] != obj
        )
    return {"added": added, "modified": modified, "deleted": deleted}


def publication_summary(version, task_type, config, storage, *, tick=None):
    """预览与物化共用样本顺序、范围、整数划分和内容摘要。"""
    rows, approved = publication_rows(
        version["snapshot"], task_type, config["mode"], storage, tick=tick
    )
    boundary = int(len(rows) * config["train_ratio"])
    splits, content = Counter(), []
    resolve_fn = getattr(storage, "resolve", None)
    media_readable = True
    for index, row in enumerate(rows):
        if tick:
            tick(index, len(rows))
        split = row["split"] if config["mode"] == "preserve_source" else ("train" if index < boundary else "val")
        splits[split] += 1
        content.append({"id": row["id"], "image_digest": row["image_digest"], "draft": row["draft"]})
        if media_readable and callable(resolve_fn) and row.get("image_key"):
            media_readable = resolve_fn(row["image_key"]).is_file()
    return {
        "version_id": version["id"],
        "version_digest": version["digest"],
        "sample_count": len(rows),
        "approved_count": len(approved),
        "inherited_count": len(rows) - len(approved),
        "object_count": sum(len(r["draft"]["objects"]) for r in rows),
        "negative_count": sum(r["draft"]["disposition"] == "negative" for r in rows),
        "splits": dict(splits),
        "diff_summary": _approved_diff_summary(version["snapshot"], approved, task_type),
        "checks": {
            "categories_valid": True,
            "geometry_valid": True,
            "media_readable": media_readable,
        },
        "content_digest": digest(
            {
                "samples": content,
                "splits": dict(splits),
                "config": {
                    "dataset_id": config["dataset_id"],
                    "mode": config["mode"],
                    "train_ratio": config["train_ratio"],
                },
            }
        ),
    }


def compare_versions(before, after, *, q="", changed_only=True, offset=0, limit=40):
    """按稳定对象身份比较，不把审核变化误报为对象几何变化。"""
    old = {s["id"]: s for s in before["snapshot"]["samples"]}
    new = {s["id"]: s for s in after["snapshot"]["samples"]}
    rows, totals = [], Counter()
    for sample_id in dict.fromkeys([*old, *new]):
        left, right = old.get(sample_id), new.get(sample_id)
        source = right or left
        previous = {o["id"]: o for o in left["draft"]["objects"]} if left else {}
        current = {o["id"]: o for o in right["draft"]["objects"]} if right else {}
        added = [value for key, value in current.items() if key not in previous]
        deleted = [value for key, value in previous.items() if key not in current]
        modified = [
            {"before": previous[key], "after": value}
            for key, value in current.items()
            if key in previous and previous[key] != value
        ]
        disposition_changed = (left or {}).get("draft", {}).get("disposition") != (
            right or {}
        ).get("draft", {}).get("disposition")
        review_changed = (left or {}).get("status") != (right or {}).get("status") or (
            left or {}
        ).get("review") != (right or {}).get("review")
        mask_changed = (left or {}).get("draft", {}).get("semantic_mask") != (
            right or {}
        ).get("draft", {}).get("semantic_mask")
        image_label_changed = (left or {}).get("draft", {}).get("is_anomalous") != (
            right or {}
        ).get("draft", {}).get("is_anomalous")
        changed = bool(
            added or deleted or modified or disposition_changed or review_changed or mask_changed or image_label_changed
        )
        totals.update(
            {
                "added": len(added),
                "deleted": len(deleted),
                "modified": len(modified),
                "changed_samples": int(changed),
            }
        )
        if (changed_only and not changed) or (
            q and q.casefold() not in source["file_name"].casefold()
        ):
            continue
        rows.append(
            {
                "id": sample_id,
                "file_name": source["file_name"],
                "width": source["width"],
                "height": source["height"],
                "added": added,
                "deleted": deleted,
                "modified": modified,
                "disposition_changed": disposition_changed,
                "review_changed": review_changed,
                "mask_changed": mask_changed,
                "image_label_changed": image_label_changed,
                "before": left,
                "after": right,
            }
        )
    return {
        "before_id": before["id"],
        "after_id": after["id"],
        "summary": dict(totals),
        "rules_changed": before["snapshot"]["rules"] != after["snapshot"]["rules"],
        "rules": {
            "before": before["snapshot"]["rules"],
            "after": after["snapshot"]["rules"],
        },
        "items": rows[offset : offset + limit],
        "total": len(rows),
        "offset": offset,
        "limit": limit,
    }
