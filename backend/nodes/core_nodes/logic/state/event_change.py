"""变量变化入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec("change", "变量变化", "首次赋值或值变化后触发。执行组忙时只保留最新变化。")
