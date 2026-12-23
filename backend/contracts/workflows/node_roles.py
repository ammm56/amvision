"""官方节点包的操作角色，执行权限仍由加载器和宿主核对。"""

SYSTEM = "custom.amvar.system."
DISPLAY = "custom.amvar.ui."


def operation(type_id: str) -> str:
    """将稳定的官方发布标识解析为 SDK 操作名。"""
    if type_id.startswith(SYSTEM):
        return "system." + type_id.removeprefix(SYSTEM)
    if type_id.startswith(DISPLAY):
        name = type_id.removeprefix(DISPLAY)
        if name in ("image-preview", "value-display", "value-preview", "table-preview", "frame-window-preview"):
            return "display." + name
    return ""


def system_action(type_id: str) -> str:
    """返回系统操作，未知节点不授予系统能力。"""
    action = operation(type_id)
    return action.removeprefix("system.") if action.startswith("system.") else ""


def is_image_display(type_id: str) -> bool:
    """图像旁路传输只适用于具有相同受控操作的节点。"""
    return operation(type_id) == "display.image-preview"
