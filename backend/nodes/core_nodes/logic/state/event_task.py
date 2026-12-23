"""任务完成事件。"""

from backend.nodes.core_nodes.support.entries import event_spec

CORE_NODE_SPEC = event_spec(
    "task", "任务完成", "原任务成功后执行后续流程。主动停机后需要确认，失败或取消时不执行。",
)
