"""标注作业采用一份从零开始编号的骨架，COCO 数据集边使用一基索引。"""

from backend.service.application.errors import InvalidRequestError


def pose_schemas(rules):
    """为发布版本固定每个类别的点名、顺序和骨架边。"""
    return {
        str(category.id): {
            "keypoints": list(rules.keypoint_names),
            "skeleton": [[a + 1, b + 1] for a, b in rules.skeleton],
        }
        for category in rules.categories
    }


def require_pose_source(metadata, rules, categories):
    """复制已有关键点前校验源骨架，防止数量相同但语义不同的点被重新解释。"""
    expected = pose_schemas(rules)
    schemas = metadata.get("pose_category_schemas") or {}
    for category_id in categories:
        key = str(category_id)
        schema = schemas.get(key)
        if (
            not schema
            or key not in expected
            or schema.get("keypoints") != expected[key]["keypoints"]
        ):
            raise InvalidRequestError("来源关键点顺序与作业规则不一致，请仅复用图片")
        edges = {tuple(sorted(edge)) for edge in schema.get("skeleton", [])}
        if edges != {tuple(sorted(edge)) for edge in expected[key]["skeleton"]}:
            raise InvalidRequestError("来源骨架与作业规则不一致，请仅复用图片")
