"""Barcode 结果摘要节点实现。"""

from __future__ import annotations

from amvar_node_sdk import Invocation

from .....shared.backend.runtime.results import build_barcode_results_summary

NODE_TYPE_ID = "custom.barcode.results-summary"


def handle_node(request: Invocation) -> dict[str, object]:
    """输出条码结果的精简摘要对象。

    参数：
    - request：当前 workflow 节点执行请求。

    返回：
    - dict[str, object]：包含 response-body.v1 摘要的节点输出。
    """

    return {"body": build_barcode_results_summary(request.inputs.get("results"))}
