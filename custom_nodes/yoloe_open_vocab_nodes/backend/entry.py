"""按用户选择的检测模式加载处理器。"""

from amvar_node_sdk import Registrar


def register(context: Registrar) -> None:
    """加载包时不创建模型。"""

    def prompt_free(request):
        """通过 SDK 运行检测。"""
        from .nodes.prompt_free_detect import handle_node

        return handle_node(request)

    context.register_python_callable("custom.yoloe.prompt-free-detect", prompt_free)

    def text_prompt(request):
        """通过 SDK 运行检测。"""
        from .nodes.text_prompt_detect import handle_node

        return handle_node(request)

    context.register_python_callable("custom.yoloe.text-prompt-detect", text_prompt)

    def visual_prompt(request):
        """通过 SDK 运行检测。"""
        from .nodes.visual_prompt_detect import handle_node

        return handle_node(request)

    context.register_python_callable("custom.yoloe.visual-prompt-detect", visual_prompt)
