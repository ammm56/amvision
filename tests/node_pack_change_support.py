"""源码与发行物复用的节点包管理操作断言。"""

from contextlib import nullcontext
from uuid import uuid4

from backend.nodes.node_pack_installation import Change


def apply_change(store, key, action, archive=None, *, parts=("backend",), **options):
    """预检、提交并读回回执；每个动作仅提交一次。"""
    change = Change(node_pack_id=key, action=action, parts=list(parts), **options)
    with archive.open("rb") if archive else nullcontext() as stream:
        plan = store.preview(change, "operator", stream)
    assert not plan["blockers"], (key, action, plan["blockers"])
    operation = uuid4()
    with archive.open("rb") if archive else nullcontext() as stream:
        receipt = store.commit(
            change,
            "operator",
            stream,
            operation_id=operation,
            expected_revision=plan["expected_revision"],
        )
    assert receipt["status"] == "succeeded" and receipt == store.operation(
        operation, "operator"
    )
    assert receipt["generation"] == plan["generation"] + 1
    if "backend" in parts and action in {"enable", "upgrade", "rollback"}:
        assert receipt["registration"] == "verified"
    return store.read().packages[key].backend
