"""通过 SDK 读取当前输入，写入图片由宿主按节点配置完成。"""

from amvar_node_sdk import ImageInput, Invocation
from amvar_node_sdk.values import NodeError

from .imports import require_barcode_runtime_imports


def load_image_matrix(request: Invocation):
    """将只读视图转换成节点自有矩阵，绘制不会修改其他分支的输入。"""
    _, np, _ = require_barcode_runtime_imports()
    source = request.inputs["image"]
    if not isinstance(source, ImageInput):
        raise NodeError("需要当前运行的图像输入")
    view = source.read()
    shape = (
        (view.height, view.width)
        if view.pixel_format == "GRAY8"
        else (view.height, view.width, 3)
    )
    return source, np.frombuffer(view.pixels, dtype=np.uint8).reshape(shape).copy()
