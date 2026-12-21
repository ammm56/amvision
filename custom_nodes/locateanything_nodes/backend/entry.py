"""LocateAnything SDK 登记入口。加载权重前不导入 PyTorch。"""

from amvar_node_sdk import ModelProvider, Registrar

from .nodes import handle_regions_to_prompts, handle_text_locate, handle_text_to_prompts
from .runtime import workflow_session


def register(context: Registrar) -> None:
    """由 SDK 管理 model 输出，只有 text-locate 可访问会话。"""
    context.register_model(
        "custom.locateanything.load-checkpoint",
        ModelProvider(
            family="locateanything",
            consumers={"custom.locateanything.text-locate": "text-locate"},
            load=workflow_session.load,
            warmup=workflow_session.warmup,
            validate=workflow_session.validate,
            close=workflow_session.LocateAnythingSession.close,
        ),
    )
    context.register_python_callable(
        "custom.locateanything.text-locate", handle_text_locate
    )
    context.register_python_callable(
        "custom.locateanything.text-to-prompts", handle_text_to_prompts
    )
    context.register_python_callable(
        "custom.locateanything.regions-to-prompts", handle_regions_to_prompts
    )
