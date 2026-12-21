"""无置信度的区域仍可参与几何计算和非分数筛选。"""

import pytest

from amvar_node_sdk.values import NodeError
from amvar_node_sdk.vision_geometry import require_regions_payload as sdk_regions
from backend.nodes.core_nodes.support.assembly.selectors import (
    select_single_region_item,
)
from backend.nodes.core_nodes.support.region import (
    build_score_summary,
    compute_region_bbox_metrics,
    filter_region_items,
    require_regions_payload,
    select_best_region_item,
)
from backend.service.application.errors import InvalidRequestError

_BOX = {
    "region_id": "a",
    "score": None,
    "class_id": 0,
    "class_name": "bolt",
    "area": 100,
    "bbox_xyxy": [0, 0, 10, 10],
    "polygon_xy": [[0, 0], [10, 0], [10, 10], [0, 10]],
}


@pytest.mark.parametrize(
    ("reader", "error"),
    [(sdk_regions, NodeError), (require_regions_payload, InvalidRequestError)],
)
def test_region_score_is_required_but_nullable(reader, error):
    """SDK 与核心校验都保留显式 null，拒绝缺字段及非数值。"""
    normalized = reader({"items": [_BOX]}, node_id="regions")["items"][0]
    assert normalized["score"] is None
    assert compute_region_bbox_metrics(normalized)["score"] is None
    missing = dict(_BOX)
    del missing["score"]
    for invalid in (missing, {**_BOX, "score": True}, {**_BOX, "score": "0"}):
        with pytest.raises(error):
            reader({"items": [invalid]}, node_id="regions")


def test_region_filter_and_summary_distinguish_null_from_zero():
    """仅显式分数条件排除无分数的框，摘要只统计实际分数。"""
    zero = {**_BOX, "region_id": "b", "score": 0.0}
    items = [_BOX, zero]
    filters = {
        "min_area": 10,
        "max_area": None,
        "class_ids": None,
        "class_names": None,
        "prompt_ids": None,
        "track_ids": None,
        "states": None,
    }
    assert (
        filter_region_items(items, min_score=None, max_score=None, **filters) == items
    )
    assert filter_region_items(items, min_score=0, max_score=None, **filters) == [zero]
    assert filter_region_items(items, min_score=None, max_score=1, **filters) == [zero]
    assert build_score_summary(items) == {
        "count": 1,
        "min_score": 0,
        "max_score": 0,
        "avg_score": 0,
        "median_score": 0,
    }
    assert build_score_summary([_BOX])["count"] == 0


@pytest.mark.parametrize("select", [select_best_region_item, select_single_region_item])
def test_score_selection_ignores_null(select):
    """分数优先策略不选空分数，面积优先策略可选无分数的大框。"""
    small = {**_BOX, "region_id": "b", "score": 0.0, "area": 60}
    assert select([_BOX, small], strategy="first") == _BOX
    assert select([_BOX, small], strategy="largest-area") == _BOX
    assert select([_BOX, small], strategy="highest-score") == small
    assert select([_BOX], strategy="highest-score") is None


def test_null_score_in_geometry_defects_and_part_counts():
    """同面积候选优先保留可评分项，纯几何、连通域和计数不丢失无分数框。"""
    from backend.nodes.core_nodes.support.region import (
        compute_regions_integrity_metrics,
        compute_regions_span_metrics,
    )
    from backend.nodes.core_nodes.vision.defects.defect_largest_cluster_ratio import (
        CORE_NODE_SPEC as cluster,
    )
    from backend.nodes.core_nodes.vision.pattern.multi_part_presence_check import (
        CORE_NODE_SPEC as presence,
    )
    from backend.service.application.workflows.execution.contracts import (
        WorkflowNodeExecutionRequest,
    )

    payload = {
        "source_image": {"width": 20, "height": 20},
        "items": [_BOX, {**_BOX, "region_id": "b", "score": 0.0}],
    }
    request = WorkflowNodeExecutionRequest(
        node_id="test",
        node_definition=cluster.node_definition,
        parameters={},
        input_values={"regions": payload},
    )
    normalized = require_regions_payload(payload, node_id=request.node_id)
    for metrics in (compute_regions_integrity_metrics, compute_regions_span_metrics):
        result = metrics(request, regions_payload=normalized)
        assert [item["score"] for item in result["items"]] == [None, 0.0]
    assert (
        cluster.handler(request)["value"]["value"]["largest_cluster_region_id"] == "b"
    )
    result = presence.handler(
        WorkflowNodeExecutionRequest(
            node_id="presence",
            node_definition=presence.node_definition,
            parameters={
                "requirements": [
                    {"part_name": "bolts", "class_name": "bolt", "min_count": 2}
                ]
            },
            input_values={"regions": payload},
        )
    )
    assert result["result"]["value"] is True
    assert result["metrics"]["value"]["items"][0]["matched_scores"] == [None, 0.0]
