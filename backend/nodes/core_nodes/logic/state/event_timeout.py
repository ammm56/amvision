"""变量更新超时入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec("timeout", "变量更新超时", "开始监听后未按时更新则触发一次，再次写入后重新计时。")
