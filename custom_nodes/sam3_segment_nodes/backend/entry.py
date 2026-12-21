"""SAM3 模型和消费者通过 SDK 注册，登记阶段不加载 PyTorch。"""

from amvar_node_sdk import ModelProvider, Registrar

CONSUMERS = {
    "custom.sam3.interactive-segment": "interactive",
    "custom.sam3.semantic-segment": "semantic",
    "custom.sam3.video-interactive-segment": "video-interactive",
    "custom.sam3.video-semantic-segment": "video-semantic",
}


def _provider():
    """首次装载时引入依赖。"""
    from .runtime.workflow_session import Sam3WorkflowModelSessionProvider

    return Sam3WorkflowModelSessionProvider()


def register(context: Registrar) -> None:
    """每个消费节点仅能使用已登记的模型能力。"""
    context.register_model(
        "custom.sam3.load-checkpoint",
        ModelProvider(
            family="sam3",
            consumers=CONSUMERS,
            load=lambda options: _provider().load(options),
            warmup=lambda session, consumers: _provider().warmup(session, consumers),
            validate=lambda session, warmup, consumers: _provider().validate(
                session, warmup, consumers
            ),
            close=lambda session: session.close(),
        ),
    )

    def interactive_segment(request):
        """运行已登记的分割节点。"""
        from .nodes.interactive_segment import handle_node

        return handle_node(request)

    context.register_python_callable(
        "custom.sam3.interactive-segment", interactive_segment
    )

    def semantic_segment(request):
        """运行已登记的分割节点。"""
        from .nodes.semantic_segment import handle_node

        return handle_node(request)

    context.register_python_callable("custom.sam3.semantic-segment", semantic_segment)

    def video_interactive_segment(request):
        """运行已登记的分割节点。"""
        from .nodes.video_interactive_segment import handle_node

        return handle_node(request)

    context.register_python_callable(
        "custom.sam3.video-interactive-segment", video_interactive_segment
    )

    def video_semantic_segment(request):
        """运行已登记的分割节点。"""
        from .nodes.video_semantic_segment import handle_node

        return handle_node(request)

    context.register_python_callable(
        "custom.sam3.video-semantic-segment", video_semantic_segment
    )
