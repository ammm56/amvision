"""OpenCV 结构化 payload 转 value 节点。"""

from __future__ import annotations

from amvar_node_sdk.values import build_value_payload
from amvar_node_sdk.values import NodeError
from amvar_node_sdk import Invocation


NODE_TYPE_ID = "custom.opencv.payload-to-value"


def handle_node(request: Invocation) -> dict[str, object]:
    """把 OpenCV 结构化 payload 包装成 value.v1。

    参数：
    - request：当前 workflow 节点执行请求。

    返回：
    - dict[str, object]：包装后的 value payload。
    """

    contract_by_port = {
        "contours": "contours.v1",
        "measurements": "measurements.v1",
        "rotated_rects": "rotated-rects.v1",
        "lines": "lines.v1",
        "circles": "circles.v1",
        "ellipses": "ellipses.v1",
        "regions": "regions.v1",
        "features": "local-features.v1",
        "matches": "feature-matches.v1",
        "planar_transform": "planar-transform.v1",
    }
    candidate_values: list[tuple[str, str, object]] = []
    for port_name, source_contract in contract_by_port.items():
        raw_payload = request.vision.inputs.get(port_name)
        if raw_payload is None:
            continue
        candidate_values.append((port_name, source_contract, raw_payload))

    if not candidate_values:
        raise NodeError(
            "opencv payload-to-value 节点至少需要连接一个 OpenCV 结构化 payload 输入",
            details={"node_id": request.node_id},
        )
    if len(candidate_values) > 1:
        raise NodeError(
            "opencv payload-to-value 节点一次只能连接一个输入端口",
            details={
                "node_id": request.node_id,
                "connected_ports": [name for name, _, _ in candidate_values],
            },
        )
    _port_name, source_contract, payload = candidate_values[0]
    converted = request.vision.to_value(source_contract, payload)
    return {"value": build_value_payload(converted)}
