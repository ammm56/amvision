"""应用调用入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec("invoke", "应用调用", "响应工作台、HTTP 或 SDK 调用。")
