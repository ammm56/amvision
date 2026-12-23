"""受管设备节点的授权接口，不依赖驱动或宿主对象。"""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass

from .values import NodeError


class DeviceError(NodeError):
    """设备异常，details 只用于本包诊断。"""

    def __init__(self, message: str, *, details: dict | None = None):
        """记录包内诊断消息和字段。"""
        super().__init__(message, details=details)
        self.message = message


class DeviceFault(DeviceError):
    """设备、配置或驱动故障。"""


class DeviceOutcomeUnknown(DeviceFault):
    """已发出的外部动作缺少可信回执，恢复连接时不得自动重试该动作。"""


class DeviceInputError(DeviceError):
    """参数、引用或设备身份无效。"""


class DeviceBusy(DeviceError):
    """设备正在被其他调用占用。"""


class DeviceConflict(DeviceError):
    """维护请求已过期或状态冲突。"""


class DeviceCancelled(DeviceError):
    """触发取消后仅允许清理。"""


class DeviceTimeout(DeviceError):
    """设备操作超过时限。"""


@dataclass(frozen=True, slots=True)
class DeviceReading:
    """一次采样或动作回执。图像矩阵仅由宿主发布为只读缓冲引用。"""

    value: object
    image: object | None = None


@dataclass(frozen=True, slots=True)
class DeviceProvider:
    """受信任驱动。构建目录时只登记函数，不建立连接。

    identity 归一整机独占键。channel 按配置返回物理通道、起始位置和长度。
    open 和 close 仅在持有进程调用。execute 接收固定动作、参数、值和剩余秒数。
    """

    identity: Callable[[dict], str]
    channel: Callable[[dict, str], tuple[str, int, int]]
    open: Callable[[dict, "DeviceWatch"], object]
    execute: Callable[[object, str, dict, object, float], DeviceReading]
    close: Callable[[object], None]
    check: Callable[[object], None] | None = None


@dataclass(frozen=True, slots=True)
class StartupNode:
    """本包已启用的节点实例标识、类型和静态配置。"""

    node_id: str
    node_type_id: str
    parameters: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class DeviceOwner:
    """经宿主验证的运行实例、版本、代次、快照指纹和 Worker 标识。"""

    workflow_runtime_id: str
    workflow_runtime_revision_id: str
    runtime_generation: int
    snapshot_fingerprint: str
    worker_instance_id: str


@dataclass(frozen=True, slots=True)
class DeviceWatch:
    """仅能管理本包提供方的设备状态与维护入口，超时由宿主监督。"""

    check_available: Callable[[], None]
    operation: Callable[[str, float], AbstractContextManager]
    fail: Callable[[str], None]
    publish: Callable[[str, dict], bool]
    remove: Callable[[str], None]
    register_device_handler: Callable[[Callable[[dict], dict]], None]
    unregister_device_handler: Callable[[], None]


@dataclass(frozen=True, slots=True)
class DeviceWorker:
    """常驻 Worker 的可信身份和资源工厂。工厂接收监督接口，关闭时由宿主回收。"""

    owner: DeviceOwner
    acquire: Callable[
        [Callable[[DeviceWatch], object], Callable[[object], None]], object
    ]


@dataclass(frozen=True, slots=True)
class DevicePreview:
    """仅在工作台预览中轮询本次调用的参数版本、推送 JPEG 和帧信息。"""

    poll: Callable[[int], dict]
    publish: Callable[[bytes, str, dict, dict], None]


@dataclass(frozen=True, slots=True)
class DeviceAccess:
    """本次设备调用的授权能力。运行期资源可按键提前归还，失败返回清理错误数量。"""

    worker: DeviceWorker | None
    preview: DevicePreview | None
    checkpoint: Callable[[], None]
    register: Callable[[str, object, Callable[[object], None]], None]
    close_resource: Callable[[str], int]
