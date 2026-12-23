"""amvar v1 节点作者接口。仅依赖标准库，不加载宿主。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .cloud import CloudAccess
    from .devices import DeviceAccess, DeviceProvider, DeviceReading, DeviceWorker, StartupNode
    from .vision import Vision

__version__ = "1.2.0"


@dataclass(frozen=True, slots=True)
class ImageView:
    """仅在调用期间可读的紧密排列图像，宽高以像素计，pixels 为一维字节视图。"""

    width: int
    height: int
    pixel_format: Literal["GRAY8", "BGR24"]
    pixels: memoryview


@dataclass(frozen=True, slots=True)
class ImageOutput:
    """提交紧密排列的原始字节，尺寸单位为像素。宿主接管独立副本。"""

    width: int
    height: int
    pixel_format: Literal["GRAY8", "BGR24"]
    pixels: bytes | bytearray | memoryview


@dataclass(frozen=True, slots=True)
class ImageInput:
    """绑定实际输入的读图和预览操作。元数据仅包括尺寸和裁剪位置等公开信息。"""

    metadata: Mapping[str, object]
    read: Callable[[], ImageView]
    preview: Callable[[str], Mapping[str, object]] | None = None


@dataclass(frozen=True, slots=True)
class ImageSet:
    """带来源的图像集合，按需读取各张图片。"""

    items: tuple[ImageInput, ...]
    source: ImageInput | None


@dataclass(frozen=True, slots=True)
class ImageBatch:
    """有序图像集合，图像视图只在当前调用有效。"""

    items: tuple[ImageView, ...]
    boxes: tuple[tuple[float, ...] | None, ...]
    indices: tuple[int | None, ...]


@dataclass(frozen=True, slots=True)
class ImageBatchOutput:
    """独立图像输出。可选裁剪框和原始索引必须与图像一一对应。"""

    items: tuple[ImageOutput, ...]
    boxes: tuple[tuple[float, ...] | None, ...] = ()
    indices: tuple[int | None, ...] = ()


@dataclass(frozen=True, slots=True)
class Control:
    """当前作用域的检查点、剩余秒数、取消检查、逆序清理登记和进度报告。"""

    checkpoint: Callable[[], None]
    remaining_seconds: Callable[[], float]
    cancelled: Callable[[], bool]
    on_cleanup: Callable[[Callable[[], None]], None]
    progress: Callable[[int, int, str], None]


@dataclass(frozen=True, slots=True)
class Definition:
    """本包提供的节点类型、版本及输入输出端口对应的数据类型。"""

    node_type_id: str
    version: str
    inputs: Mapping[str, str]
    outputs: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Invocation:
    """一次节点调用的归属、节点实例、运行标识和仅本次有效的授权能力。

    参数和普通输入为递归只读 JSON 值。图像端口提供 ImageView。resources 为已占用资源键。
    call 按提供包、算法 ID 和 JSON 入参调用已声明的纯计算接口。
    """

    node_pack_id: str
    node_pack_version: str
    definition: Definition
    node_id: str
    run_id: str
    invocation_id: str
    purpose: str
    parameters: Mapping[str, object]
    inputs: Mapping[str, object]
    control: Control
    call: Callable[[str, str, object], object]
    resources: tuple[str, ...] = ()
    vision: "Vision | None" = None
    cloud: "CloudAccess | None" = None
    devices: "DeviceAccess | None" = None
    # 在当前工作进程中复用本包的有界会话，租约由宿主在节点退出时归还。
    acquire_session: Callable[[tuple, Callable[[], object], Callable[[object], None]], object] | None = None
    # 资源仅在本次工作流内共享，由宿主在结束时集中关闭。
    run_resource: Callable[[str, Callable[[], object], Callable[[object], None]], object] | None = None
    # 仅在绑定的操作节点内有效；目标、通道和授权来自已发布图。
    device_action: Callable[[object], "DeviceReading"] | None = None
    # 临时打开设备前按最终生效的物理键申请，宿主在本次调用结束后释放。
    reserve_device: Callable[[str], None] | None = None


type Outputs = Mapping[str, object]
type Handler = Callable[[Invocation], Outputs]
type Algorithm = Callable[[object, Control], object]


@dataclass(frozen=True, slots=True)
class ModelLoad:
    """模型准备参数，包含本包加载节点参数、消费类型和同时准备的模型数量。"""

    parameters: Mapping[str, object]
    consumers: tuple[str, ...]
    loader_count: int


@dataclass(frozen=True, slots=True)
class LoadedModel:
    """包负责释放的进程内会话和实际加载结果。"""

    session: object
    asset_id: str
    device: str
    precision: str
    capabilities: tuple[str, ...]
    checkpoint_sha256: str | None = None
    metadata: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class ModelProvider:
    """按节点类型声明消费能力。预热、验证均通过才允许使用会话。"""

    family: str
    consumers: Mapping[str, str]
    load: Callable[[ModelLoad], LoadedModel]
    warmup: Callable[[object, tuple[str, ...]], object]
    validate: Callable[[object, object, tuple[str, ...]], Mapping[str, object]]
    close: Callable[[object], None]


@dataclass(frozen=True, slots=True)
class ModelInput:
    """只能在消费节点调用期间，按登记能力串行访问本包的会话。"""

    apply: Callable[[Callable[[object], object]], object]


@dataclass(frozen=True, slots=True)
class CloudInput:
    """当前运行的只读点云。按行区间借用各字段，在回调结束时释放视图。"""

    point_count: int
    chunk_rows: int
    read: Callable[[int, int, Callable[[Mapping[str, memoryview]], object]], object]


@dataclass(frozen=True, slots=True)
class Registrar:
    """仅在入口执行期间提供本包定义查询、节点处理器和纯算法登记。"""

    definitions: Mapping[str, Definition]
    register_python_callable: Callable[[str, Handler], None]
    register_algorithm: Callable[[str, Algorithm], None]
    register_model: Callable[[str, ModelProvider], None] | None = None
    # 仅登记本包声明的设备节点，预览判断不接触工作流上下文。
    register_worker_startup: Callable[[tuple[str, ...], Callable[[tuple["StartupNode", ...], "DeviceWorker"], None]], None] | None = None
    register_interactive_preview: Callable[[str, Callable[[Mapping[str, object]], bool]], None] | None = None
    # 仅供应宿主授权的本机驱动绑定，调用者不能传递模块名或路径。
    load_driver: Callable[[], object] | None = None
    register_input_inspector: Callable[[str, str, Handler], None] | None = None
    register_device_provider: Callable[[str, "DeviceProvider"], None] | None = None
    # 声明式绑定当前节点的受控宿主操作。不能获得宿主对象或选择任意 Python 函数。
    register_operation: Callable[[str, str], None] | None = None
