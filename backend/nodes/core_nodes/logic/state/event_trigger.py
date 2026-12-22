"""外部触发入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec(
    "trigger",
    "外部触发",
    "绑定本实例同名的集成入口。协议与连接由集成管理，触发后仅执行本流程。",
)
