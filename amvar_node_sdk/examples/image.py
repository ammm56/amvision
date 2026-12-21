"""只依赖作者 SDK 的图像原样输出节点，声明单图 image-ref.v1 输入及输出。"""

from amvar_node_sdk import ImageOutput, Invocation, Registrar


def execute(request: Invocation):
    """借用 image 输入，交付独立的 result 输出。"""
    image = request.inputs["image"]
    request.control.checkpoint()
    return {
        "result": ImageOutput(
            image.width, image.height, image.pixel_format, image.pixels
        )
    }


def register(context: Registrar):
    """在只含一个图像节点的包中登记处理器。"""
    context.register_python_callable(next(iter(context.definitions)), execute)
