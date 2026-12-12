"""局部显示的范围准入、工作预算和异常回收，不替换裁剪/显示算法。"""

from types import SimpleNamespace
import numpy as np
import pytest
from pydantic import ValidationError

from backend.contracts.workflows.preview_session import PreviewExecutionScope
from backend.service.application.errors import (
    InvalidRequestError,
    OperationCancelledError,
)
from custom_nodes.metrology3d_nodes.backend import cloud_inspection
from tests.point_cloud_support import policy
from tests.test_metrology3d_plane_support import support
from tests.test_metrology3d_preprocess import make_cloud
from tests.test_metrology3d_preview import preview_policy


def selection():
    """复用测试 ROI，值不进入生产默认。"""
    roi = support()["roi"]
    return dict(region=dict(roi_id=roi["roi_id"], rois=[roi]))


@pytest.mark.parametrize("kind", ["application", "node"])
def test_local_display_cannot_be_used_as_execution_or_saved_parameters(kind):
    """整图和节点测量不接受显示裁剪范围。"""
    with pytest.raises(ValidationError):
        PreviewExecutionScope(
            kind=kind,
            target_node_id="fit" if kind == "node" else None,
            input_display=selection(),
        )


@pytest.mark.parametrize("fault", ["frame", "unit", "budget", "cancel", "malformed"])
def test_local_display_failure_preserves_parent_and_reclaims_arrays(monkeypatch, fault):
    """在真实 Runtime 上注入控制边界；父点云始终可借用，不登记持久资产。"""
    configured = (
        policy().model_copy(update={"max_working_bytes": 1})
        if fault == "budget"
        else policy()
    )
    scope, runtime, cloud = make_cloud(
        unit="mm",
        coordinates=np.array([[0, 0, 3], [1, 0, 3], [0, 1, 3]], dtype="float64"),
        runtime_policy=configured,
    )
    before = runtime.budget.used
    options = selection()
    if fault == "frame":
        options["region"]["rois"][0]["frame_id"] = "other"
    if fault == "unit":
        options["region"]["rois"][0]["length_unit"] = "um"
    if fault == "malformed":
        options["region"]["rois"][0]["geometry"]["size"][0] = 0
    created = []
    original = cloud_inspection.crop_roi

    def cropped(*args, **kwargs):
        """真实生成索引后触发取消，覆盖部分工作已经分配的路径。"""
        result = original(*args, **kwargs)
        created.append(result[0])
        return result

    def cancel():
        """仅取消本次显示，不关闭父运行。"""
        if fault == "cancel" and created:
            raise OperationCancelledError("test cancellation")

    monkeypatch.setattr(cloud_inspection, "crop_roi", cropped)
    monkeypatch.setattr(
        cloud_inspection,
        "require_node_runtime",
        lambda _: SimpleNamespace(
            runtime=runtime,
            policy=SimpleNamespace(preview=preview_policy()),
            cancel=cancel,
        ),
    )
    request = SimpleNamespace(
        input_values={"cloud": cloud.model_dump(mode="json")},
        execution_metadata={
            "_preview_execution": True,
            "_input_display_options": options,
        },
    )
    try:
        expected = (
            ValidationError
            if fault == "malformed"
            else OperationCancelledError
            if fault == "cancel"
            else InvalidRequestError
        )
        with pytest.raises(expected):
            cloud_inspection.inspect_cloud_region(request)
        assert runtime.budget.used == before
        with runtime.borrow(cloud) as view:
            if fault != "budget":
                for row in range(3):
                    np.testing.assert_array_equal(
                        view.source_indices(row, row + 1), [row]
                    )
        for reference in created:
            with pytest.raises(InvalidRequestError):
                with runtime.borrow(reference):
                    pass
    finally:
        assert not scope.close()
        assert runtime.budget.used == 0
