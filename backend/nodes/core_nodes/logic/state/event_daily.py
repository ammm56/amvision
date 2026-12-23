"""每日定时入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec(
    "daily",
    "每日定时触发",
    "按指定的固定时区和分钟每天触发一次。启动和校时不补发，忙时跳过。",
)
