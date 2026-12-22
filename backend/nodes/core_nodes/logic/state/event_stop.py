"""实例停止入口。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec(
    "stop", "实例停止", "正常停止时、释放设备前执行一次。异常退出时由资源管理器清理。"
)
