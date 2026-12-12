"""按需点块的独立所有权、预算和借用边界。"""

import numpy as np
import pytest

from backend.contracts.workflows.point_cloud import CloudField
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.point_cloud.budget import CloudArrayBudget
from backend.service.application.workflows.point_cloud.projected_arrays import (
    ProjectedCloudArrays,
)
from tests.point_cloud_support import policy


def make_owner(
    *, read=None, close_input=lambda: None, cancel=lambda: None, limit=16384
):
    """小块访问器不分配整云，测试仅按索引返回独立真值。"""
    p = policy(
        chunk_rows=4, max_decoded_bytes=min(4096, limit), max_live_array_bytes=limit
    )
    budget = CloudArrayBudget(p.max_live_array_bytes)
    field = CloudField(
        name="positions", semantic="position", dtype="float32", components=3, unit=None
    )
    owner = ProjectedCloudArrays(
        point_count=1000000,
        fields=(field,),
        read=read
        or (
            lambda rows, names: {
                "positions": np.repeat(rows[:, None], 3, axis=1).astype("<f4")
            }
        ),
        close_input=close_input,
        policy=p,
        budget=budget,
        working_bytes_per_row=128,
        cancel=cancel,
    )
    return owner, budget


def test_blocks_and_slices_keep_budget_until_released():
    owner, budget = make_owner()
    with owner.borrow() as reader:
        first = reader.read(np.array([5, 2, 5]))
        assert budget.used == 36
        assert not first["positions"].flags.writeable
        held = first["positions"][:, 1]
        del first
        assert budget.used == 36
        second = reader.read(np.array([8]))
        assert budget.used == 48
        del second
        assert budget.used == 36
        with pytest.raises(RuntimeError, match="活跃"):
            owner.close()
    with pytest.raises(RuntimeError, match="借用已结束"):
        reader.read(np.array([0]))
    owner.close()
    # 独立块不再引用输入；关闭输入不能提前归还仍被消费的块计费。
    assert budget.used == 36
    np.testing.assert_array_equal(held, [5, 2, 5])
    del held
    assert budget.used == 0


@pytest.mark.parametrize(
    "rows",
    [
        np.array([-1]),
        np.array([1000000]),
        np.arange(5),
        np.array([1.5]),
        np.zeros((1, 1), dtype=int),
    ],
)
def test_bad_indices_rejected_before_callback(rows):
    def fail(_, names):
        pytest.fail("bad indices reached projection")

    owner, budget = make_owner(read=fail)
    with owner.borrow() as reader, pytest.raises(InvalidRequestError):
        reader.read(rows)
    owner.close()
    assert budget.used == 0


def test_held_blocks_cannot_bypass_budget():
    owner, budget = make_owner(limit=128)
    with owner.borrow() as reader:
        held = reader.read(np.array([0]))
        with pytest.raises(InvalidRequestError, match="活跃数组"):
            reader.read(np.array([1]))
        del held
        fresh = reader.read(np.array([1]))
        del fresh
    owner.close()
    assert budget.used == 0


@pytest.mark.parametrize("failure", ["cancel", "field", "alias", "dtype"])
def test_failed_block_does_not_leak_reservation(failure):
    def read(rows, names):
        if failure == "cancel":
            raise InterruptedError("cancel")
        array = np.zeros((len(rows), 3), dtype="f4")
        return {
            "positions" if failure != "field" else "other": array[:, :]
            if failure == "alias"
            else array.astype("f8")
            if failure == "dtype"
            else array
        }

    owner, budget = make_owner(read=read)
    with (
        owner.borrow() as reader,
        pytest.raises((InvalidRequestError, InterruptedError)),
    ):
        reader.read(np.array([1]))
    owner.close()
    assert budget.used == 0


def test_input_close_failure_is_not_success_or_reusable():
    def close():
        raise RuntimeError("reader guard")

    owner, budget = make_owner(close_input=close)
    with pytest.raises(RuntimeError, match="reader guard"):
        owner.close()
    assert not owner.closed
    with pytest.raises(RuntimeError, match="不可用"), owner.borrow():
        pass
    with pytest.raises(RuntimeError, match="关闭失败"):
        owner.close()
    assert budget.used == 0


def test_projection_splits_existing_consumer_chunk_without_changing_rows():
    calls = []
    p = policy(chunk_rows=128)
    budget = CloudArrayBudget(p.max_live_array_bytes)
    field = CloudField(
        name="positions", semantic="position", dtype="float32", components=3, unit=None
    )

    def read(rows, names):
        calls.append(len(rows))
        return {"positions": np.repeat(rows[:, None], 3, axis=1).astype("<f4")}

    owner = ProjectedCloudArrays(
        point_count=1000,
        fields=(field,),
        read=read,
        close_input=lambda: None,
        policy=p,
        budget=budget,
        working_bytes_per_row=272,
        cancel=lambda: None,
    )
    with owner.borrow() as reader:
        values = reader.read(np.arange(128)[::-1])
        np.testing.assert_array_equal(values["positions"][:, 0], np.arange(128)[::-1])
        assert max(calls) <= (4096 - 128 * 12) // 272
        assert budget.used == 128 * 12
        del values
    owner.close()
    assert budget.used == 0
