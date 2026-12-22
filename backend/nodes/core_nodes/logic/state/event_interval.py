"""间隔触发入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec(
    "interval",
    "间隔触发",
    "首次等待一个周期。按固定周期跳过错过的时刻，或上次完成后再等待。",
)
