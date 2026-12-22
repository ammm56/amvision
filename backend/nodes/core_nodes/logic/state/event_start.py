"""实例启动入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec("start", "实例启动", "设备准备后、实例就绪前执行一次。")
