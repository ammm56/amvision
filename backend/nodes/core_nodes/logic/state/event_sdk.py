"""SDK 自定义事件入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec(
    "sdk", "SDK 自定义事件", "接收 SDK 发送的 JSON 值，同一实例和入口只接收递增的事件序号。",
)
