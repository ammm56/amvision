"""基于公开 Node SDK 声明参数、端口和受控操作。"""

from amvar_node_sdk.operations import bind_operations


OPERATIONS = {
    "custom.amvar.ui.image-preview": "display.image-preview",
    "custom.amvar.ui.table-preview": "display.table-preview",
    "custom.amvar.ui.value-display": "display.value-display",
    "custom.amvar.ui.value-preview": "display.value-preview",
    "custom.amvar.ui.frame-window-preview": "display.frame-window-preview"
}


def register(context):
    """登记本包的操作，权限和资源由宿主管理。"""
    bind_operations(context, OPERATIONS)
