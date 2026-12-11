"""不可变标注版本的发布范围计算，供 API 和 worker 共用。"""

from collections import Counter

from backend.contracts.annotations import Rules
from backend.service.application.annotation_sources import source_draft
from backend.service.application.annotations import digest
from backend.service.application.errors import InvalidRequestError


def _source_rules(source, raw_rules, task_type):
    """核对来源的类型和类别，以便覆盖已有样本。"""
    rules = Rules.model_validate(raw_rules)
    if source["kind"] != "dataset_version_snapshot" or source["task_type"] != task_type:
        raise InvalidRequestError("完整来源发布要求同类型数据集快照")
    if {c["id"]: c["name"] for c in source["categories"]} != {
        c.id: c.name for c in rules.categories
    }:
        raise InvalidRequestError("完整来源发布需要兼容的类别身份与名称")
    return rules


def publication_rows(snapshot, task_type, mode, storage, *, tick=None):
    """固定已标注样本集合；完整来源中仅覆盖已标注样本。"""
    annotated = {
        s["id"]: s
        for s in snapshot["samples"]
        if s["status"] == "annotated" and s["draft"]["disposition"] != "skipped"
    }
    if not annotated:
        raise InvalidRequestError("当前没有已标注样本，请先完成至少 1 张标注")
    rows = list(annotated.values())
    if mode == "preserve_source":
        source = snapshot["source"]
        rules = _source_rules(source, snapshot["rules"], task_type)
        rows = []
        manifest = storage.read_json(source["manifest_key"])
        annotated = {
            item["id"]: annotated[item["id"]]
            for item in manifest
            if item["id"] in annotated
        }
        for item in manifest:
            if tick:
                tick()
            if item["id"] in annotated:
                rows.append({**annotated[item["id"]], "split": item["split"]})
                continue
            if task_type == "anomaly":
                rows.append({**item, "draft": item["source"]["anomaly_draft"]})
                continue
            annotations = item["source"]["annotations"]
            if task_type == "pose":
                from backend.service.domain.annotation_pose import require_pose_source

                require_pose_source(
                    source, rules, {a["category_id"] for a in annotations}
                )
            rows.append(
                {
                    **item,
                    "draft": source_draft(
                        annotations, item["source"].get("semantic_mask")
                    ),
                }
            )
    elif mode != "annotated":
        raise InvalidRequestError("未知发布范围")
    return rows, annotated


def _annotated_diff_summary(snapshot, annotated, task_type):
    """统计已标注样本相对于作业初始来源标注的对象新增、修改与删除数。"""
    source = snapshot.get("source") or {}
    same_source = (
        source.get("kind") == "dataset_version_snapshot"
        and source.get("task_type") == task_type
    )
    added = modified = deleted = 0
    for sample in annotated.values():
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


def publication_splits(rows, config):
    """预览与写入共享逐样本划分，同时兼容旧客户端的两段顺序划分。"""
    if config["mode"] == "preserve_source":
        return {row["id"]: row["split"] for row in rows}
    if config.get("split_ratios") is not None:
        from backend.service.application.datasets.workspace_analysis import (
            assign_group_splits,
        )

        return assign_group_splits(
            {row["id"]: 1 for row in rows}, config["split_ratios"], 42
        )
    boundary = int(len(rows) * config["train_ratio"])
    return {
        row["id"]: "train" if index < boundary else "val"
        for index, row in enumerate(rows)
    }


def publication_summary(version, task_type, config, storage, *, tick=None):
    """预览与物化共用样本顺序、范围、整数划分和内容摘要。"""
    rows, annotated = publication_rows(
        version["snapshot"], task_type, config["mode"], storage, tick=tick
    )
    assignment = publication_splits(rows, config)
    splits, content = Counter(), []
    resolve_fn = getattr(storage, "resolve", None)
    media_readable = True
    for index, row in enumerate(rows):
        if tick:
            tick(index, len(rows))
        split = assignment[row["id"]]
        splits[split] += 1
        content.append(
            {
                "id": row["id"],
                "image_digest": row["image_digest"],
                "draft": row["draft"],
            }
        )
        if media_readable and callable(resolve_fn) and row.get("image_key"):
            media_readable = resolve_fn(row["image_key"]).is_file()
    return {
        "version_id": version["id"],
        "version_digest": version["digest"],
        "sample_count": len(rows),
        "annotated_count": len(annotated),
        "inherited_count": len(rows) - len(annotated),
        "object_count": sum(len(r["draft"]["objects"]) for r in rows),
        "negative_count": sum(r["draft"]["disposition"] == "negative" for r in rows),
        "splits": dict(splits),
        "diff_summary": _annotated_diff_summary(
            version["snapshot"], annotated, task_type
        ),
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
                    **(
                        {"split_ratios": config["split_ratios"]}
                        if config.get("split_ratios")
                        else {}
                    ),
                },
            }
        ),
    }


def publication_page(repo, job, storage, config, split, query, offset, limit):
    """只读取当前页的草稿；先对全量身份划分，再筛选、搜索和分页。"""
    annotated = repo.publication_sample_index(job["id"])
    inherited = {}
    if config["mode"] == "preserve_source":
        source = job["source"]
        _source_rules(source, job["rules"], job["task_type"])
        inherited = {
            item["id"]: item for item in storage.read_json(source["manifest_key"])
        }
        rows = list(inherited.values())
    else:
        rows = list(annotated.values())
    assignment = publication_splits(rows, config)
    counts = Counter(assignment.values())
    query = query.casefold()
    matching = [
        r
        for r in rows
        if (not split or assignment[r["id"]] == split)
        and query in r["file_name"].casefold()
    ]
    page = matching[offset : offset + limit]
    page_ids = [r["id"] for r in page if r["id"] in annotated]
    saved = repo.publication_sample_records(job["id"], page_ids)
    items = []
    for row in page:
        key = row["id"]
        current = saved.get(key)
        if current is not None:
            draft, width, height = current.draft, current.width, current.height
        else:
            sample = inherited[key]
            source = sample["source"]
            draft = source.get("anomaly_draft") or source_draft(
                source["annotations"], source.get("semantic_mask")
            )
            width, height = sample["width"], sample["height"]
        items.append(
            {
                "id": key,
                "file_name": row["file_name"],
                "width": width,
                "height": height,
                "split": assignment[key],
                "inherited": current is None,
                "draft": draft,
            }
        )
    applied = sum(row["id"] in annotated for row in rows)
    return {
        "items": items,
        "total": len(matching),
        "offset": offset,
        "limit": limit,
        "splits": dict(counts),
        "annotated_count": applied,
        "inherited_count": len(rows) - applied,
        "revision": job["revision"],
    }
