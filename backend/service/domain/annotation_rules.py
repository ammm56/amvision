"""规则变化的语义影响；展示色和类别排列不改变审核依据。"""


def rule_change(before: dict, after: dict) -> dict:
    """区分类别语义、全局说明与骨架变化，返回可审计的影响依据。"""

    def categories(value):
        return {
            c["id"]: {k: v for k, v in c.items() if k not in {"color", "shortcut"}}
            for c in value["categories"]
        }

    old, new = categories(before), categories(after)
    changed = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    change = {
        "category_ids": changed,
        "instructions_changed": before.get("instructions", "")
        != after.get("instructions", ""),
        "skeleton_changed": any(
            before.get(k, []) != after.get(k, [])
            for k in ("keypoint_names", "skeleton")
        ),
        "choice_expanded": any(
            c.get("enabled", True) and not old.get(k, {}).get("enabled", False)
            for k, c in new.items()
        ),
    }
    if before.get("anomaly_region_required", False) != after.get("anomaly_region_required", False):
        change["anomaly_region_changed"] = True
    return change


def semantic_change(change: dict) -> bool:
    """判定是否需要新的规则修订。"""
    return bool(
        change["category_ids"]
        or change["instructions_changed"]
        or change["skeleton_changed"]
        or change.get("anomaly_region_changed")
    )


def sample_affected(draft: dict, task_type: str, change: dict) -> bool:
    """仅失效引用变化类别或全局规则的样本；无目标依赖完整类别范围。"""
    if change["instructions_changed"]:
        return True
    if task_type == "pose" and change["skeleton_changed"]:
        return True
    if task_type == "anomaly" and draft.get("is_anomalous") and change.get("anomaly_region_changed"):
        return True
    if draft.get("disposition") == "negative" and change["category_ids"]:
        return True
    if task_type == "semantic-segmentation" and (mask := draft.get("semantic_mask")):
        return bool(set(mask["category_ids"]).intersection(change["category_ids"])) or (
            mask["valid_pixels"] > 0 and not mask["category_ids"] and bool(change["category_ids"])
        )
    objects = draft.get("objects", [])
    if task_type == "classification" and objects and change["choice_expanded"]:
        return True
    return any(o["category_id"] in change["category_ids"] for o in objects)
