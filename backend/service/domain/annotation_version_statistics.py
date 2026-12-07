"""从版本中已保存的样本计算列表统计。"""

from collections import Counter


def version_statistics(samples: list[dict]) -> dict:
    """统计冻结样本的对象与审核状态，兼容无对象的旧草稿。"""
    counts = Counter(sample["status"] for sample in samples)
    return {
        "sample_count": len(samples),
        "object_count": sum(
            len(sample["draft"].get("objects", [])) for sample in samples
        ),
        "counts": dict(counts),
    }
