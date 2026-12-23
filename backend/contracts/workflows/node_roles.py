"""只读解析旧快照和新版目录。类型名仅用于无目录的历史图及入口拓扑。"""

SYSTEM = "custom.amvar.system."
DISPLAY = "custom.amvar.ui."


def operation(type_id: str) -> str:
    """将稳定的官方发布标识解析为 SDK 操作名。"""
    for prefix in (SYSTEM, "core.service."):
        if type_id.startswith(prefix):
            return "system." + type_id.removeprefix(prefix)
    for prefix in (DISPLAY, "core.io."):
        if type_id.startswith(prefix):
            name = type_id.removeprefix(prefix)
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
