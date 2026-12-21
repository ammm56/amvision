"""节点运行时的图片与文件 helper。"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from math import gcd
from pathlib import Path, PurePosixPath
from threading import Event, Lock, RLock, Thread
from time import perf_counter
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from amvar_node_sdk.frames import _GrayFrameOwner

from backend.contracts.buffers import BufferRef, FrameRef
from backend.nodes.save_locations import (
    SAVE_LOCATION_OBJECT_STORE,
    resolve_optional_save_location,
    save_bytes,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
from backend.service.application.images.image_matrix import (
    IMAGE_LAYOUT_HW,
    IMAGE_LAYOUT_HWC,
    IMAGE_MEDIA_TYPE_RAW,
    IMAGE_PIXEL_FORMAT_BGR24,
    IMAGE_PIXEL_FORMAT_GRAY8,
    apply_raw_decode_flags,
    apply_raw_ref_metadata,
    build_raw_bgr24_payload_fields,
    build_raw_gray8_payload_fields,
    decode_image_bytes_to_matrix,
    encode_matrix_to_image_buffer,
    encode_matrix_to_image_bytes,
    is_raw_bgr24_payload,
    is_raw_gray8_payload,
    normalize_image_payload_metadata,
    prepare_matrix_for_raw_bgr24,
    prepare_matrix_for_raw_gray8,
)
from backend.service.application.workflows.execution_cleanup import (
    register_dataset_storage_object_cleanup,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    LocalDatasetStorage,
)

if TYPE_CHECKING:
    import numpy as np

    from backend.service.application.workflows.graph_executor import (
        WorkflowNodeExecutionRequest,
    )


IMAGE_TRANSPORT_MEMORY = "memory"
IMAGE_TRANSPORT_STORAGE = "storage"
IMAGE_TRANSPORT_LOCAL_PATH = "local-path"
IMAGE_TRANSPORT_BUFFER = "buffer"
IMAGE_TRANSPORT_FRAME = "frame"
RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64 = "inline-base64"
RESPONSE_IMAGE_TRANSPORT_STORAGE_REF = "storage-ref"
PREVIEW_DISPLAY_HIGH_RESOLUTION_PIXELS = 1920 * 1080
PREVIEW_DISPLAY_HIGH_RESOLUTION_LONG_EDGE = 1920
PREVIEW_DISPLAY_MAX_LONG_EDGE = 1920
PREVIEW_DISPLAY_MEDIA_TYPE = "image/jpeg"
PREVIEW_DISPLAY_EXTENSION = ".jpg"
PreviewLoadedImage = tuple[dict[str, object], Any, int, int]
_WORKFLOW_IMAGE_ACCESS_TIMINGS_KEY = "_workflow_image_access_timings"


class _WorkflowImageAccessTimings:
    """线程安全累计一次 Workflow Run 的图片解码和 raw view 耗时。"""

    def __init__(self) -> None:
        self._lock = RLock()
        self._decode_ms = 0.0
        self._raw_view_ms = 0.0

    def add(self, *, field_name: str, elapsed_ms: float) -> None:
        """累计一个受支持的图片访问阶段。"""

        with self._lock:
            if field_name == "workflow_image_decode_ms":
                self._decode_ms += elapsed_ms
            elif field_name == "workflow_raw_view_ms":
                self._raw_view_ms += elapsed_ms

    def snapshot(self) -> dict[str, float]:
        """返回不含图片数据的数值快照。"""

        with self._lock:
            return {
                "workflow_image_decode_ms": round(self._decode_ms, 3),
                "workflow_raw_view_ms": round(self._raw_view_ms, 3),
            }


def prepare_workflow_image_access_timings(
    execution_metadata: dict[str, object],
) -> None:
    """诊断开启时预建共享计时器，确保并行分支复用同一个实例。"""

    if execution_metadata.get("return_timing_metadata_enabled") is not True:
        return
    execution_metadata.setdefault(
        _WORKFLOW_IMAGE_ACCESS_TIMINGS_KEY,
        _WorkflowImageAccessTimings(),
    )


def read_workflow_image_access_timings(
    execution_metadata: dict[str, object],
) -> dict[str, float]:
    """读取当前 Workflow Run 的图片访问耗时。"""

    timings = execution_metadata.get(_WORKFLOW_IMAGE_ACCESS_TIMINGS_KEY)
    if not isinstance(timings, _WorkflowImageAccessTimings):
        return {
            "workflow_image_decode_ms": 0.0,
            "workflow_raw_view_ms": 0.0,
        }
    return timings.snapshot()


@dataclass(frozen=True)
class ExecutionImageEntry:
    """描述 execution image registry 中的一张图片。

    字段：
    - image_handle：当前执行范围内的图片句柄。
    - content：图片 bytes；编码图片保存编码后 bytes，raw 图片可为空并直接保存 matrix。
    - matrix：OpenCV / NumPy 图片矩阵；raw BGR24 内部流转优先使用该字段。
    - media_type：图片媒体类型。
    - width：图片宽度。
    - height：图片高度。
    - byte_length：图片字节长度。
    - shape：raw 图片 shape。
    - dtype：raw 数据类型。
    - layout：raw 数据布局。
    - pixel_format：raw 像素格式。
    - content_sha256：图片内容 SHA-256；跨 Workflow Run 判断同一源图时使用。
    - created_by_node_id：创建该图片的节点 id。
    """

    image_handle: str
    content: bytes | None
    media_type: str
    matrix: Any | None = None
    width: int | None = None
    height: int | None = None
    byte_length: int = 0
    shape: tuple[int, ...] = ()
    dtype: str | None = None
    layout: str | None = None
    pixel_format: str | None = None
    content_sha256: str | None = None
    created_by_node_id: str | None = None


@dataclass(frozen=True)
class ResolvedImageInput:
    """描述一次图片输入解析后的统一视图。

    字段：
    - payload：规范化后的 image-ref payload。
    - transport_kind：图片传输方式，支持 memory、storage、local-path、buffer 或 frame。
    - media_type：图片媒体类型。
    - width：图片宽度。
    - height：图片高度。
    - object_key：storage 模式下的本地 object key。
    - local_path：local-path 模式下当前主机可读的绝对路径。
    - image_handle：memory 模式下的执行期图片句柄。
    - buffer_ref：buffer 模式下的 LocalBufferBroker 引用。
    - frame_ref：frame 模式下的 LocalBufferBroker 帧引用。
    - shape：raw 图片 shape。
    - dtype：raw 数据类型。
    - layout：raw 数据布局。
    - pixel_format：raw 像素格式。
    """

    payload: dict[str, object]
    transport_kind: str
    media_type: str
    width: int | None = None
    height: int | None = None
    object_key: str | None = None
    local_path: str | None = None
    image_handle: str | None = None
    buffer_ref: BufferRef | None = None
    frame_ref: FrameRef | None = None
    shape: tuple[int, ...] = ()
    dtype: str | None = None
    layout: str | None = None
    pixel_format: str | None = None


@dataclass(frozen=True)
class _DecodedMatrixResult:
    """携带解码矩阵及其私有内存计费值。"""

    matrix: Any
    cache_size_bytes: int


class ExecutionImageRegistry:
    """在单次 workflow 执行范围内管理内存图片引用。"""

    def __init__(
        self,
        *,
        decoded_cache_max_entries: int = 8,
        decoded_cache_max_bytes: int = 256 * 1024 * 1024,
        shared_decoded_cache: ExecutionImageRegistry | None = None,
        shared_cache_scope_id: str | None = None,
        transient_output_nodes: frozenset[str] = frozenset(),
    ) -> None:
        """初始化空的 execution image registry。

        参数：
        - decoded_cache_max_entries：单次 Workflow Run 最多保留的解码矩阵数量。
        - decoded_cache_max_bytes：解码矩阵私有内存缓存硬上限；超过上限的单张图
          只在当前调用和同一 single-flight 的并发等待方之间共享，不进入长期缓存。
        - shared_decoded_cache：可选的 runtime 级磁盘图片只读缓存。
        - shared_cache_scope_id：跨 Run 缓存所属的应用或 runtime scope。
        - transient_output_nodes：本次共享内存直返、至多附带独立末端显示的节点。
        """

        self._transient_output_nodes = transient_output_nodes
        if int(decoded_cache_max_entries) <= 0:
            raise InvalidRequestError(
                "execution image registry 解码缓存条目上限必须为正整数"
            )
        if int(decoded_cache_max_bytes) <= 0:
            raise InvalidRequestError(
                "execution image registry 解码缓存字节上限必须为正整数"
            )

        self._entries: dict[str, ExecutionImageEntry] = {}
        self._decoded_matrices: OrderedDict[str, Any] = OrderedDict()
        self._decoded_matrix_sizes: dict[str, int] = {}
        self._decoded_matrix_flights: dict[str, Future[Any]] = {}
        self._decoded_cache_max_entries = int(decoded_cache_max_entries)
        self._decoded_cache_max_bytes = int(decoded_cache_max_bytes)
        self._decoded_cache_total_bytes = 0
        self._decoded_cache_generation = 0
        self._decoded_cache_hits = 0
        self._decoded_cache_misses = 0
        self._decoded_cache_evictions = 0
        self._shared_decoded_cache = shared_decoded_cache
        self._shared_cache_scope_id = _normalize_optional_text(shared_cache_scope_id)
        self._lock = RLock()

    def is_transient_output(self, node_id: str | None) -> bool:
        """查询执行图是否已确认节点原图只供本次直返及可选独立末端显示。"""
        return node_id in self._transient_output_nodes

    def register_image_bytes(
        self,
        *,
        content: bytes,
        media_type: str,
        width: int | None = None,
        height: int | None = None,
        shape: tuple[int, ...] = (),
        dtype: str | None = None,
        layout: str | None = None,
        pixel_format: str | None = None,
        created_by_node_id: str | None = None,
    ) -> ExecutionImageEntry:
        """注册一张内存图片并返回稳定条目。

        参数：
        - content：图片编码后字节。
        - media_type：图片媒体类型。
        - width：图片宽度。
        - height：图片高度。
        - shape：raw 图片 shape。
        - dtype：raw 数据类型。
        - layout：raw 数据布局。
        - pixel_format：raw 像素格式。
        - created_by_node_id：创建节点 id。

        返回：
        - ExecutionImageEntry：注册后的图片条目。
        """

        normalized_media_type = (
            media_type.strip() if isinstance(media_type, str) else ""
        )
        if not normalized_media_type:
            raise InvalidRequestError(
                "execution image registry 要求 media_type 不能为空"
            )
        if not isinstance(content, bytes) or not content:
            raise InvalidRequestError(
                "execution image registry 要求 content 必须是非空 bytes"
            )
        image_handle = f"img-{uuid4().hex}"
        entry = ExecutionImageEntry(
            image_handle=image_handle,
            content=content,
            media_type=normalized_media_type,
            width=_normalize_optional_dimension(width),
            height=_normalize_optional_dimension(height),
            byte_length=len(content),
            shape=tuple(int(item) for item in shape),
            dtype=_normalize_optional_text(dtype),
            layout=_normalize_optional_text(layout),
            pixel_format=_normalize_optional_text(pixel_format),
            content_sha256=hashlib.sha256(content).hexdigest(),
            created_by_node_id=_normalize_optional_text(created_by_node_id),
        )
        with self._lock:
            self._entries[image_handle] = entry
        return entry

    def register_image_matrix(
        self,
        *,
        matrix: Any,
        width: int,
        height: int,
        created_by_node_id: str | None = None,
        final_output: bool = False,
    ) -> ExecutionImageEntry:
        """注册 raw 矩阵。final_output 表示生产者不读取该引用的跨 Run 内容身份。"""

        matrix_shape = tuple(int(item) for item in getattr(matrix, "shape", ()))
        if matrix_shape == (int(height), int(width)):
            shape = matrix_shape
            layout = IMAGE_LAYOUT_HW
            pixel_format = IMAGE_PIXEL_FORMAT_GRAY8
            byte_length = int(width) * int(height)
        elif matrix_shape == (int(height), int(width), 3):
            shape = matrix_shape
            layout = IMAGE_LAYOUT_HWC
            pixel_format = IMAGE_PIXEL_FORMAT_BGR24
            byte_length = int(width) * int(height) * 3
        else:
            raise InvalidRequestError(
                "execution image registry 只接受规范 BGR24/GRAY8 matrix",
                details={"shape": list(matrix_shape)},
            )

        image_handle = f"img-{uuid4().hex}"
        # 仅由生产者显式声明且执行图证实无需跨 Run 身份时省去摘要。
        # 引用仍绑定本次注册表的唯一 handle，交付前要独立校验源和目标 CRC。
        raw = memoryview(matrix).cast("B")
        digest = None
        if not final_output or not self.is_transient_output(created_by_node_id):
            content_hasher = hashlib.sha256()
            content_hasher.update(
                f"{pixel_format}:{int(width)}x{int(height)}:uint8:{layout}\0".encode("ascii")
            )
            content_hasher.update(raw)
            digest = content_hasher.hexdigest()
        entry = ExecutionImageEntry(
            image_handle=image_handle,
            content=None,
            matrix=matrix,
            media_type=IMAGE_MEDIA_TYPE_RAW,
            width=_normalize_optional_dimension(width),
            height=_normalize_optional_dimension(height),
            byte_length=byte_length,
            shape=shape,
            dtype="uint8",
            layout=layout,
            pixel_format=pixel_format,
            content_sha256=digest,
            created_by_node_id=_normalize_optional_text(created_by_node_id),
        )
        with self._lock:
            self._entries[image_handle] = entry
        return entry

    def register_typed_image_matrix(
        self,
        *,
        matrix: Any,
        width: int,
        height: int,
        created_by_node_id: str | None = None,
    ) -> ExecutionImageEntry:
        """注册保留 dtype 的执行期 OpenCV matrix。

        该入口只服务于同一次 Workflow 执行中的数值图片流转。对外 LocalBuffer
        仍保持 BGR24/GRAY8 契约，避免把任意 NumPy layout 扩散到跨进程协议。
        """

        import numpy as np

        normalized_matrix = np.ascontiguousarray(matrix)
        matrix_shape = tuple(int(item) for item in normalized_matrix.shape)
        if not matrix_shape or matrix_shape[:2] != (int(height), int(width)):
            raise InvalidRequestError(
                "typed image matrix 的尺寸与 width/height 不一致",
                details={
                    "shape": list(matrix_shape),
                    "width": int(width),
                    "height": int(height),
                },
            )
        channel_count = 1 if len(matrix_shape) == 2 else (
            int(matrix_shape[2]) if len(matrix_shape) == 3 else 0
        )
        if channel_count not in {1, 3, 4}:
            raise InvalidRequestError(
                "typed image matrix 只支持 1、3 或 4 个通道",
                details={"shape": list(matrix_shape)},
            )
        dtype = str(normalized_matrix.dtype)
        if dtype not in {"uint8", "uint16", "float32"}:
            raise InvalidRequestError(
                "typed image matrix 只支持 uint8、uint16 或 float32",
                details={"dtype": dtype},
            )
        layout = IMAGE_LAYOUT_HW if channel_count == 1 else IMAGE_LAYOUT_HWC
        pixel_format = _typed_matrix_pixel_format(
            dtype=dtype,
            channel_count=channel_count,
        )
        image_handle = f"img-{uuid4().hex}"
        content_hasher = hashlib.sha256()
        content_hasher.update(
            (
                f"{pixel_format}:{int(width)}x{int(height)}:{dtype}:{layout}\0"
            ).encode("ascii")
        )
        content_hasher.update(memoryview(normalized_matrix).cast("B"))
        entry = ExecutionImageEntry(
            image_handle=image_handle,
            content=None,
            matrix=normalized_matrix,
            media_type=IMAGE_MEDIA_TYPE_RAW,
            width=_normalize_optional_dimension(width),
            height=_normalize_optional_dimension(height),
            byte_length=int(normalized_matrix.nbytes),
            shape=matrix_shape,
            dtype=dtype,
            layout=layout,
            pixel_format=pixel_format,
            content_sha256=content_hasher.hexdigest(),
            created_by_node_id=_normalize_optional_text(created_by_node_id),
        )
        with self._lock:
            self._entries[image_handle] = entry
        return entry

    def get_entry(self, image_handle: str) -> ExecutionImageEntry:
        """按句柄读取一张已注册的内存图片。

        参数：
        - image_handle：图片句柄。

        返回：
        - ExecutionImageEntry：对应的图片条目。
        """

        normalized_image_handle = (
            image_handle.strip() if isinstance(image_handle, str) else ""
        )
        if not normalized_image_handle:
            raise InvalidRequestError(
                "execution image registry 要求 image_handle 不能为空"
            )
        with self._lock:
            entry = self._entries.get(normalized_image_handle)
        if entry is None:
            raise InvalidRequestError(
                "execution image registry 中不存在指定图片句柄",
                details={"image_handle": normalized_image_handle},
            )
        return entry

    def read_bytes(self, image_handle: str) -> bytes:
        """按句柄读取已注册图片的编码后字节。

        参数：
        - image_handle：图片句柄。

        返回：
        - bytes：图片编码后字节。
        """

        content = self.read_content(image_handle)
        return content if isinstance(content, bytes) else content.tobytes()

    def read_content(self, image_handle: str) -> bytes | memoryview:
        """读取图片内容；raw matrix 返回只读 buffer view，避免整帧复制。"""

        entry = self.get_entry(image_handle)
        if entry.content is not None:
            return entry.content
        matrix = entry.matrix
        if matrix is None:
            raise InvalidRequestError(
                "execution image registry 中的图片没有可读取内容",
                details={"image_handle": entry.image_handle},
            )
        try:
            return memoryview(matrix).cast("B").toreadonly()
        except TypeError as error:
            raise InvalidRequestError(
                "execution image registry 中的 raw 图片不是连续 buffer",
                details={"image_handle": entry.image_handle},
            ) from error

    def read_matrix(self, image_handle: str) -> Any | None:
        """按句柄读取已注册图片矩阵；非 raw 图片返回 None。"""

        return self.get_entry(image_handle).matrix

    def get_or_decode_matrix(
        self,
        *,
        cache_key: str,
        decoder: Any,
        share_across_runs: bool = False,
    ) -> Any:
        """按输入引用和解码模式复用解码矩阵。

        同一张 storage/buffer/frame 图片可能同时供多个定位节点使用。这里按 key
        做 single-flight，避免大图被重复读取和解码。只有显式标记的 storage 图片
        可以委托给有容量上限的 runtime 级只读缓存；实时帧和内存图片不跨 Run。
        """

        normalized_cache_key = cache_key.strip() if isinstance(cache_key, str) else ""
        if not normalized_cache_key:
            raise InvalidRequestError("execution image registry 解码缓存 key 不能为空")
        if not callable(decoder):
            raise InvalidRequestError("execution image registry decoder 必须可调用")
        if (
            share_across_runs
            and self._shared_decoded_cache is not None
            and self._shared_cache_scope_id is not None
        ):
            return self._shared_decoded_cache.get_or_decode_matrix(
                cache_key=_build_shared_decoded_cache_key(
                    scope_id=self._shared_cache_scope_id,
                    cache_key=normalized_cache_key,
                ),
                decoder=decoder,
            )
        owns_flight = False
        with self._lock:
            cached_matrix = self._decoded_matrices.get(normalized_cache_key)
            if cached_matrix is not None:
                self._decoded_cache_hits += 1
                self._decoded_matrices.move_to_end(normalized_cache_key)
                return cached_matrix
            flight = self._decoded_matrix_flights.get(normalized_cache_key)
            if flight is None:
                self._decoded_cache_misses += 1
                flight = Future()
                self._decoded_matrix_flights[normalized_cache_key] = flight
                decode_generation = self._decoded_cache_generation
                owns_flight = True
            else:
                decode_generation = self._decoded_cache_generation
        if not owns_flight:
            return flight.result()

        try:
            decoded_result = decoder()
            if isinstance(decoded_result, _DecodedMatrixResult):
                decoded_matrix = decoded_result.matrix
                matrix_size = max(0, int(decoded_result.cache_size_bytes))
            else:
                decoded_matrix = decoded_result
                matrix_size = _estimate_matrix_nbytes(decoded_matrix)
            _make_cached_matrix_read_only(decoded_matrix)
            with self._lock:
                if decode_generation == self._decoded_cache_generation:
                    self._store_decoded_matrix(
                        cache_key=normalized_cache_key,
                        matrix=decoded_matrix,
                        matrix_size=matrix_size,
                    )
                self._decoded_matrix_flights.pop(normalized_cache_key, None)
            flight.set_result(decoded_matrix)
            return decoded_matrix
        except BaseException as exc:
            with self._lock:
                self._decoded_matrix_flights.pop(normalized_cache_key, None)
            flight.set_exception(exc)
            # owner 直接抛出同一异常；并发等待方由 Future 收到一致失败结果。
            flight.exception()
            raise

    @property
    def decoded_cache_entry_count(self) -> int:
        """返回当前 Run 已缓存的解码矩阵数量。"""

        with self._lock:
            return len(self._decoded_matrices)

    @property
    def decoded_cache_total_bytes(self) -> int:
        """返回当前 Run 解码矩阵缓存的估算字节数。"""

        with self._lock:
            return self._decoded_cache_total_bytes

    def build_decoded_cache_summary(self) -> dict[str, int]:
        """返回不包含图片内容、object key 或磁盘路径的缓存健康摘要。"""

        with self._lock:
            return {
                "entry_count": len(self._decoded_matrices),
                "total_bytes": self._decoded_cache_total_bytes,
                "max_entries": self._decoded_cache_max_entries,
                "max_bytes": self._decoded_cache_max_bytes,
                "hits": self._decoded_cache_hits,
                "misses": self._decoded_cache_misses,
                "evictions": self._decoded_cache_evictions,
                "in_flight_count": len(self._decoded_matrix_flights),
            }

    def clear_decoded_matrices(self) -> None:
        """确定性释放当前 Run 的解码缓存，不删除 memory image handles。"""

        with self._lock:
            self._clear_decoded_matrices_locked()

    def clear_shared_scope(self, scope_id: str) -> None:
        """清理一个 runtime scope 的跨 Run 磁盘图片缓存。"""

        normalized_scope_id = _normalize_optional_text(scope_id)
        if normalized_scope_id is None:
            return
        prefix = _build_shared_decoded_cache_prefix(normalized_scope_id)
        with self._lock:
            keys = tuple(
                key for key in self._decoded_matrices if key.startswith(prefix)
            )
            for key in keys:
                self._decoded_matrices.pop(key, None)
                self._decoded_cache_total_bytes -= self._decoded_matrix_sizes.pop(
                    key, 0
                )
            self._decoded_cache_total_bytes = max(0, self._decoded_cache_total_bytes)

    def _clear_decoded_matrices_locked(self) -> None:
        """在持有 registry lock 时清空解码缓存和在途索引。"""

        self._decoded_cache_generation += 1
        self._decoded_matrices.clear()
        self._decoded_matrix_sizes.clear()
        self._decoded_matrix_flights.clear()
        self._decoded_cache_total_bytes = 0

    def _store_decoded_matrix(
        self,
        *,
        cache_key: str,
        matrix: Any,
        matrix_size: int,
    ) -> None:
        """在持有 registry lock 时写入矩阵并执行 LRU 容量回收。"""

        # 字节上限是长期驻留私有内存的硬边界。单张超大图仍会返回给当前节点，
        # 并通过 single-flight 共享给已经在等待的并发分支，但不允许突破配置后
        # 一直存活到 Run 结束。broker mmap 零复制 view 的计费值为 0。
        if matrix_size > self._decoded_cache_max_bytes:
            return

        previous_size = self._decoded_matrix_sizes.pop(cache_key, 0)
        self._decoded_matrices.pop(cache_key, None)
        self._decoded_cache_total_bytes -= previous_size
        self._decoded_matrices[cache_key] = matrix
        self._decoded_matrix_sizes[cache_key] = matrix_size
        self._decoded_cache_total_bytes += matrix_size
        while self._decoded_matrices and (
            len(self._decoded_matrices) > self._decoded_cache_max_entries
            or self._decoded_cache_total_bytes > self._decoded_cache_max_bytes
        ):
            evicted_key, _ = self._decoded_matrices.popitem(last=False)
            self._decoded_cache_total_bytes -= self._decoded_matrix_sizes.pop(
                evicted_key, 0
            )
            self._decoded_cache_evictions += 1

    def release_decoded_matrices(self, cache_keys) -> None:
        """归还明确不再使用的解码缓存；cache_keys 来自调用方的执行期消费计划。"""
        with self._lock:
            for key in cache_keys:
                self._decoded_matrices.pop(key, None)
                self._decoded_cache_total_bytes -= self._decoded_matrix_sizes.pop(key, 0)

    def release(self, image_handle: str) -> None:
        """释放一张已注册的内存图片。

        参数：
        - image_handle：图片句柄。
        """

        normalized_image_handle = (
            image_handle.strip() if isinstance(image_handle, str) else ""
        )
        if normalized_image_handle:
            with self._lock:
                self._entries.pop(normalized_image_handle, None)

    def clear(self) -> None:
        """清空当前执行范围内的全部图片。"""

        with self._lock:
            self._entries.clear()
            self._clear_decoded_matrices_locked()


def require_dataset_storage(
    request: WorkflowNodeExecutionRequest,
) -> LocalDatasetStorage:
    """从执行元数据中读取 LocalDatasetStorage。

    参数：
    - request：当前节点执行请求。

    返回：
    - LocalDatasetStorage：当前执行上下文绑定的文件存储服务。
    """

    dataset_storage = request.execution_metadata.get("dataset_storage")
    if not isinstance(dataset_storage, LocalDatasetStorage):
        raise ServiceConfigurationError(
            "当前节点执行缺少 LocalDatasetStorage 上下文",
            details={
                "node_id": request.node_id,
                "required_metadata": "dataset_storage",
            },
        )
    return dataset_storage


def require_execution_image_registry(
    request: WorkflowNodeExecutionRequest,
) -> ExecutionImageRegistry:
    """从执行元数据中读取 execution image registry。

    参数：
    - request：当前节点执行请求。

    返回：
    - ExecutionImageRegistry：当前执行上下文绑定的图片 registry。
    """

    image_registry = request.execution_metadata.get("execution_image_registry")
    if image_registry is None:
        image_registry = ExecutionImageRegistry()
        request.execution_metadata["execution_image_registry"] = image_registry
    if not isinstance(image_registry, ExecutionImageRegistry):
        raise ServiceConfigurationError(
            "当前节点执行缺少 ExecutionImageRegistry 上下文",
            details={
                "node_id": request.node_id,
                "required_metadata": "execution_image_registry",
            },
        )
    return image_registry


def require_image_payload(payload: object) -> dict[str, object]:
    """校验并规范化 image-ref payload。

    参数：
    - payload：待校验的输入 payload。

    返回：
    - dict[str, object]：标准化后的图片引用 payload。
    """

    if not isinstance(payload, dict):
        raise InvalidRequestError("图片节点要求 image-ref payload 必须是对象")
    normalized_payload = dict(payload)
    transport_kind = normalized_payload.get("transport_kind")
    normalized_transport_kind = (
        transport_kind.strip() if isinstance(transport_kind, str) else ""
    )
    object_key = normalized_payload.get("object_key")
    local_path = normalized_payload.get("local_path")
    image_handle = normalized_payload.get("image_handle")
    buffer_ref_value = normalized_payload.get("buffer_ref")
    frame_ref_value = normalized_payload.get("frame_ref")

    if not normalized_transport_kind:
        if isinstance(local_path, str) and local_path.strip():
            normalized_transport_kind = IMAGE_TRANSPORT_LOCAL_PATH
        elif isinstance(object_key, str) and object_key.strip():
            normalized_transport_kind = IMAGE_TRANSPORT_STORAGE
        elif isinstance(image_handle, str) and image_handle.strip():
            normalized_transport_kind = IMAGE_TRANSPORT_MEMORY
        elif buffer_ref_value is not None:
            normalized_transport_kind = IMAGE_TRANSPORT_BUFFER
        elif frame_ref_value is not None:
            normalized_transport_kind = IMAGE_TRANSPORT_FRAME

    if normalized_transport_kind not in {
        IMAGE_TRANSPORT_MEMORY,
        IMAGE_TRANSPORT_STORAGE,
        IMAGE_TRANSPORT_LOCAL_PATH,
        IMAGE_TRANSPORT_BUFFER,
        IMAGE_TRANSPORT_FRAME,
    }:
        raise InvalidRequestError("image-ref payload 缺少有效 transport_kind")

    normalized_payload["transport_kind"] = normalized_transport_kind
    if normalized_transport_kind == IMAGE_TRANSPORT_STORAGE:
        if not isinstance(object_key, str) or not object_key.strip():
            raise InvalidRequestError("storage image-ref payload 缺少有效 object_key")
        normalized_payload["object_key"] = object_key.strip()
        normalized_payload.pop("local_path", None)
        normalized_payload.pop("image_handle", None)
        normalized_payload.pop("buffer_ref", None)
        normalized_payload.pop("frame_ref", None)
        media_type = normalized_payload.get("media_type")
        if not isinstance(media_type, str) or not media_type.strip():
            normalized_payload["media_type"] = infer_media_type(
                normalized_payload["object_key"]
            )
    elif normalized_transport_kind == IMAGE_TRANSPORT_LOCAL_PATH:
        normalized_local_path = _normalize_local_image_path(local_path)
        normalized_payload["local_path"] = normalized_local_path
        normalized_payload.pop("object_key", None)
        normalized_payload.pop("image_handle", None)
        normalized_payload.pop("buffer_ref", None)
        normalized_payload.pop("frame_ref", None)
        media_type = normalized_payload.get("media_type")
        if not isinstance(media_type, str) or not media_type.strip():
            normalized_payload["media_type"] = infer_media_type(normalized_local_path)
        else:
            normalized_payload["media_type"] = media_type.strip()
    elif normalized_transport_kind == IMAGE_TRANSPORT_MEMORY:
        if not isinstance(image_handle, str) or not image_handle.strip():
            raise InvalidRequestError("memory image-ref payload 缺少有效 image_handle")
        normalized_payload["image_handle"] = image_handle.strip()
        normalized_payload.pop("object_key", None)
        normalized_payload.pop("local_path", None)
        normalized_payload.pop("buffer_ref", None)
        normalized_payload.pop("frame_ref", None)
        media_type = normalized_payload.get("media_type")
        if not isinstance(media_type, str) or not media_type.strip():
            raise InvalidRequestError("memory image-ref payload 缺少有效 media_type")
        normalized_payload["media_type"] = media_type.strip()
    elif normalized_transport_kind == IMAGE_TRANSPORT_BUFFER:
        buffer_ref = _require_buffer_ref_payload(buffer_ref_value)
        _apply_media_type_from_ref(
            normalized_payload,
            ref_media_type=buffer_ref.media_type,
            transport_kind=IMAGE_TRANSPORT_BUFFER,
        )
        apply_raw_ref_metadata(
            normalized_payload,
            shape=buffer_ref.shape,
            dtype=buffer_ref.dtype,
            layout=buffer_ref.layout,
            pixel_format=buffer_ref.pixel_format,
        )
        _apply_dimensions_from_ref_shape(
            normalized_payload,
            shape=buffer_ref.shape,
            layout=buffer_ref.layout,
        )
        normalized_payload["buffer_ref"] = buffer_ref.model_dump(mode="json")
        normalized_payload.pop("object_key", None)
        normalized_payload.pop("local_path", None)
        normalized_payload.pop("image_handle", None)
        normalized_payload.pop("frame_ref", None)
    else:
        frame_ref = _require_frame_ref_payload(frame_ref_value)
        _apply_media_type_from_ref(
            normalized_payload,
            ref_media_type=frame_ref.media_type,
            transport_kind=IMAGE_TRANSPORT_FRAME,
        )
        apply_raw_ref_metadata(
            normalized_payload,
            shape=frame_ref.shape,
            dtype=frame_ref.dtype,
            layout=frame_ref.layout,
            pixel_format=frame_ref.pixel_format,
        )
        _apply_dimensions_from_ref_shape(
            normalized_payload,
            shape=frame_ref.shape,
            layout=frame_ref.layout,
        )
        normalized_payload["frame_ref"] = frame_ref.model_dump(mode="json")
        normalized_payload.pop("object_key", None)
        normalized_payload.pop("local_path", None)
        normalized_payload.pop("image_handle", None)
        normalized_payload.pop("buffer_ref", None)

    normalized_width = _normalize_optional_dimension(normalized_payload.get("width"))
    normalized_height = _normalize_optional_dimension(normalized_payload.get("height"))
    if normalized_width is None:
        normalized_payload.pop("width", None)
    else:
        normalized_payload["width"] = normalized_width
    if normalized_height is None:
        normalized_payload.pop("height", None)
    else:
        normalized_payload["height"] = normalized_height
    metadata = normalize_image_payload_metadata(normalized_payload)
    if metadata.shape:
        normalized_payload["shape"] = [int(item) for item in metadata.shape]
    else:
        normalized_payload.pop("shape", None)
    if metadata.dtype is None:
        normalized_payload.pop("dtype", None)
    else:
        normalized_payload["dtype"] = metadata.dtype
    if metadata.layout is None:
        normalized_payload.pop("layout", None)
    else:
        normalized_payload["layout"] = metadata.layout
    if metadata.pixel_format is None:
        normalized_payload.pop("pixel_format", None)
    else:
        normalized_payload["pixel_format"] = metadata.pixel_format
    return normalized_payload


def _require_buffer_ref_payload(payload: object) -> BufferRef:
    """校验并返回 BufferRef。"""

    if isinstance(payload, BufferRef):
        return payload
    if not isinstance(payload, dict):
        raise InvalidRequestError("buffer image-ref payload 缺少有效 buffer_ref")
    try:
        return BufferRef.model_validate(payload)
    except ValueError as exc:
        raise InvalidRequestError(
            "buffer image-ref payload 缺少有效 buffer_ref",
            details={"error": str(exc)},
        ) from exc


def _require_frame_ref_payload(payload: object) -> FrameRef:
    """校验并返回 FrameRef。"""

    if isinstance(payload, FrameRef):
        return payload
    if not isinstance(payload, dict):
        raise InvalidRequestError("frame image-ref payload 缺少有效 frame_ref")
    try:
        return FrameRef.model_validate(payload)
    except ValueError as exc:
        raise InvalidRequestError(
            "frame image-ref payload 缺少有效 frame_ref",
            details={"error": str(exc)},
        ) from exc


def _apply_media_type_from_ref(
    payload: dict[str, object],
    *,
    ref_media_type: str,
    transport_kind: str,
) -> None:
    """按 BufferRef 或 FrameRef 统一 media_type。"""

    normalized_media_type = _normalize_optional_text(payload.get("media_type"))
    if normalized_media_type is not None and normalized_media_type != ref_media_type:
        raise InvalidRequestError(
            "image-ref payload media_type 与底层引用不一致",
            details={
                "transport_kind": transport_kind,
                "media_type": normalized_media_type,
            },
        )
    payload["media_type"] = ref_media_type


def _apply_dimensions_from_ref_shape(
    payload: dict[str, object],
    *,
    shape: tuple[int, ...],
    layout: str | None,
) -> None:
    """在未显式提供宽高时尝试从 raw 图像 shape 推断。"""

    if payload.get("width") is not None or payload.get("height") is not None:
        return
    normalized_layout = layout.strip().upper() if isinstance(layout, str) else ""
    if normalized_layout == "HWC" and len(shape) >= 2:
        payload["height"] = shape[0]
        payload["width"] = shape[1]
    elif normalized_layout == "CHW" and len(shape) >= 3:
        payload["height"] = shape[1]
        payload["width"] = shape[2]


def resolve_image_reference(
    request: WorkflowNodeExecutionRequest,
    *,
    input_name: str = "image",
) -> ResolvedImageInput:
    """解析图片输入并返回统一轻量视图。

    参数：
    - request：当前节点执行请求。
    - input_name：要读取的输入端口名称。

    返回：
    - ResolvedImageInput：统一解析后的图片输入视图。
    """

    payload = require_image_payload(request.input_values.get(input_name))
    metadata = normalize_image_payload_metadata(payload)
    return ResolvedImageInput(
        payload=payload,
        transport_kind=str(payload["transport_kind"]),
        media_type=str(payload["media_type"]),
        width=_normalize_optional_dimension(payload.get("width")),
        height=_normalize_optional_dimension(payload.get("height")),
        object_key=_normalize_optional_text(payload.get("object_key")),
        local_path=_normalize_optional_text(payload.get("local_path")),
        image_handle=_normalize_optional_text(payload.get("image_handle")),
        buffer_ref=BufferRef.model_validate(payload["buffer_ref"])
        if payload.get("buffer_ref") is not None
        else None,
        frame_ref=FrameRef.model_validate(payload["frame_ref"])
        if payload.get("frame_ref") is not None
        else None,
        shape=metadata.shape,
        dtype=metadata.dtype,
        layout=metadata.layout,
        pixel_format=metadata.pixel_format,
    )


def resolve_image_input(
    request: WorkflowNodeExecutionRequest,
    *,
    input_name: str = "image",
) -> tuple[LocalDatasetStorage, dict[str, object], str]:
    """解析输入图片 payload，并返回对应 object key。

    参数：
    - request：当前节点执行请求。
    - input_name：要读取的输入端口名称。

    返回：
    - tuple[LocalDatasetStorage, dict[str, object], str]：文件存储、规范化 payload 和 object key。
    """

    dataset_storage = require_dataset_storage(request)
    resolved_image = resolve_image_reference(request, input_name=input_name)
    if (
        resolved_image.transport_kind != IMAGE_TRANSPORT_STORAGE
        or resolved_image.object_key is None
    ):
        raise InvalidRequestError(
            "当前节点只支持 storage image-ref payload，请改用通用图片读取 helper",
            details={"node_id": request.node_id, "input_name": input_name},
        )
    object_key = resolved_image.object_key
    source_path = dataset_storage.resolve(object_key)
    if not source_path.is_file():
        raise InvalidRequestError(
            "图片节点引用的 object_key 不存在",
            details={"node_id": request.node_id, "object_key": object_key},
        )
    return dataset_storage, dict(resolved_image.payload), object_key


def load_image_bytes(
    request: WorkflowNodeExecutionRequest,
    *,
    input_name: str = "image",
) -> tuple[dict[str, object], bytes]:
    """按统一 image-ref 规则读取图片编码后字节。

    参数：
    - request：当前节点执行请求。
    - input_name：要读取的输入端口名称。

    返回：
    - tuple[dict[str, object], bytes]：规范化 payload 与图片字节。
    """

    return load_image_bytes_from_payload(
        request,
        image_payload=request.input_values.get(input_name),
    )


def load_image_bytes_from_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: object,
) -> tuple[dict[str, object], bytes]:
    """按统一 image-ref 规则读取任意 payload 对应的图片字节。

    参数：
    - request：当前节点执行请求。
    - image_payload：待读取的图片 payload。

    返回：
    - tuple[dict[str, object], bytes]：规范化 payload 与图片字节。
    """

    normalized_payload = require_image_payload(image_payload)
    metadata = normalize_image_payload_metadata(normalized_payload)
    resolved_image = ResolvedImageInput(
        payload=normalized_payload,
        transport_kind=str(normalized_payload["transport_kind"]),
        media_type=str(normalized_payload["media_type"]),
        width=_normalize_optional_dimension(normalized_payload.get("width")),
        height=_normalize_optional_dimension(normalized_payload.get("height")),
        object_key=_normalize_optional_text(normalized_payload.get("object_key")),
        local_path=_normalize_optional_text(normalized_payload.get("local_path")),
        image_handle=_normalize_optional_text(normalized_payload.get("image_handle")),
        buffer_ref=BufferRef.model_validate(normalized_payload["buffer_ref"])
        if normalized_payload.get("buffer_ref") is not None
        else None,
        frame_ref=FrameRef.model_validate(normalized_payload["frame_ref"])
        if normalized_payload.get("frame_ref") is not None
        else None,
        shape=metadata.shape,
        dtype=metadata.dtype,
        layout=metadata.layout,
        pixel_format=metadata.pixel_format,
    )
    if resolved_image.transport_kind == IMAGE_TRANSPORT_STORAGE:
        dataset_storage = require_dataset_storage(request)
        assert resolved_image.object_key is not None
        source_path = dataset_storage.resolve(resolved_image.object_key)
        if not source_path.is_file():
            raise InvalidRequestError(
                "图片节点引用的 object_key 不存在",
                details={
                    "node_id": request.node_id,
                    "object_key": resolved_image.object_key,
                },
            )
        return dict(resolved_image.payload), source_path.read_bytes()

    if resolved_image.transport_kind == IMAGE_TRANSPORT_LOCAL_PATH:
        assert resolved_image.local_path is not None
        source_path = _require_local_image_file(
            resolved_image.local_path,
            node_id=request.node_id,
        )
        try:
            return dict(resolved_image.payload), source_path.read_bytes()
        except OSError as error:
            raise InvalidRequestError(
                "本地图片文件无法读取",
                details={
                    "node_id": request.node_id,
                    "local_path": str(source_path),
                },
            ) from error

    if resolved_image.transport_kind == IMAGE_TRANSPORT_MEMORY:
        image_registry = require_execution_image_registry(request)
        assert resolved_image.image_handle is not None
        return dict(resolved_image.payload), image_registry.read_bytes(
            resolved_image.image_handle
        )

    local_buffer_reader = require_local_buffer_reader(request)
    if resolved_image.transport_kind == IMAGE_TRANSPORT_BUFFER:
        assert resolved_image.buffer_ref is not None
        content = local_buffer_reader.read_buffer_ref(resolved_image.buffer_ref)
        return (
            dict(resolved_image.payload),
            content if isinstance(content, bytes) else content.tobytes(),
        )
    if resolved_image.transport_kind == IMAGE_TRANSPORT_FRAME:
        assert resolved_image.frame_ref is not None
        content = local_buffer_reader.read_frame_ref(resolved_image.frame_ref)
        return (
            dict(resolved_image.payload),
            content if isinstance(content, bytes) else content.tobytes(),
        )
    raise InvalidRequestError(
        "image-ref payload 使用了不支持的 transport_kind",
        details={"transport_kind": resolved_image.transport_kind},
    )


def load_image_content(
    request: WorkflowNodeExecutionRequest,
    *,
    input_name: str = "image",
) -> tuple[dict[str, object], bytes | memoryview]:
    """读取图片内容；raw LocalBufferRef 优先返回只读 mmap view。"""

    return load_image_content_from_payload(
        request,
        image_payload=request.input_values.get(input_name),
    )


def load_image_content_from_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: object,
) -> tuple[dict[str, object], bytes | memoryview]:
    """读取任意图片 payload，并对 raw buffer/frame 避免整帧复制。"""

    normalized_payload = require_image_payload(image_payload)
    if normalized_payload.get("transport_kind") == IMAGE_TRANSPORT_MEMORY:
        image_registry = require_execution_image_registry(request)
        image_handle = str(normalized_payload.get("image_handle") or "")
        return normalized_payload, image_registry.read_content(image_handle)
    borrowed_view = _try_load_borrowed_image_view(
        request,
        image_payload=normalized_payload,
    )
    if borrowed_view is not None:
        return normalized_payload, borrowed_view
    return load_image_bytes_from_payload(
        request,
        image_payload=normalized_payload,
    )


def require_local_buffer_reader(request: WorkflowNodeExecutionRequest) -> object:
    """从执行元数据中读取 LocalBufferBroker reader。

    参数：
    - request：当前节点执行请求。

    返回：
    - object：实现 read_buffer_ref 与 read_frame_ref 的 reader。
    """

    local_buffer_reader = request.execution_metadata.get("local_buffer_reader")
    if local_buffer_reader is None:
        raise ServiceConfigurationError(
            "当前节点执行缺少 LocalBufferBroker reader 上下文",
            details={
                "node_id": request.node_id,
                "required_metadata": "local_buffer_reader",
            },
        )
    if not callable(getattr(local_buffer_reader, "read_buffer_ref", None)):
        raise ServiceConfigurationError(
            "LocalBufferBroker reader 缺少 read_buffer_ref 方法",
            details={"node_id": request.node_id},
        )
    if not callable(getattr(local_buffer_reader, "read_frame_ref", None)):
        raise ServiceConfigurationError(
            "LocalBufferBroker reader 缺少 read_frame_ref 方法",
            details={"node_id": request.node_id},
        )
    return local_buffer_reader


def build_runtime_image_object_key(
    request: WorkflowNodeExecutionRequest,
    *,
    source_object_key: str,
    variant_name: str,
    output_extension: str | None = None,
) -> str:
    """基于当前执行上下文生成新的图片 object key。

    参数：
    - request：当前节点执行请求。
    - source_object_key：源图片 object key。
    - variant_name：当前输出变体名称。
    - output_extension：目标文件扩展名；未提供时沿用源扩展名。

    返回：
    - str：生成后的目标 object key。
    """

    workflow_run_id = str(
        request.execution_metadata.get("workflow_run_id") or "default-run"
    )
    source_path = PurePosixPath(source_object_key)
    source_stem = source_path.stem or "image"
    source_suffix = output_extension or source_path.suffix or ".png"
    normalized_variant_name = variant_name.strip().replace(" ", "-") or "output"
    return (
        f"workflows/runtime/{workflow_run_id}/{request.node_id}/"
        f"{source_stem}-{normalized_variant_name}{source_suffix}"
    )


def build_memory_image_payload(
    *,
    image_handle: str,
    media_type: str,
    width: int | None = None,
    height: int | None = None,
    shape: tuple[int, ...] = (),
    dtype: str | None = None,
    layout: str | None = None,
    pixel_format: str | None = None,
    content_sha256: str | None = None,
) -> dict[str, object]:
    """构建 memory 模式 image-ref payload。

    参数：
    - image_handle：执行期图片句柄。
    - media_type：图片媒体类型。
    - width：图片宽度。
    - height：图片高度。
    - shape：raw 图片 shape。
    - dtype：raw 数据类型。
    - layout：raw 数据布局。
    - pixel_format：raw 像素格式。
    - content_sha256：图片内容 SHA-256，用于跨执行稳定识别同一图片。

    返回：
    - dict[str, object]：memory 模式图片引用。
    """

    normalized_image_handle = (
        image_handle.strip() if isinstance(image_handle, str) else ""
    )
    normalized_media_type = media_type.strip() if isinstance(media_type, str) else ""
    if not normalized_image_handle:
        raise InvalidRequestError("memory image-ref payload 要求 image_handle 不能为空")
    if not normalized_media_type:
        raise InvalidRequestError("memory image-ref payload 要求 media_type 不能为空")
    payload: dict[str, object] = {
        "transport_kind": IMAGE_TRANSPORT_MEMORY,
        "image_handle": normalized_image_handle,
        "media_type": normalized_media_type,
    }
    normalized_content_sha256 = _normalize_optional_text(content_sha256)
    if normalized_content_sha256 is not None:
        payload["content_sha256"] = normalized_content_sha256.lower()
    normalized_width = _normalize_optional_dimension(width)
    normalized_height = _normalize_optional_dimension(height)
    if normalized_width is not None:
        payload["width"] = normalized_width
    if normalized_height is not None:
        payload["height"] = normalized_height
    apply_raw_ref_metadata(
        payload,
        shape=tuple(int(item) for item in shape),
        dtype=dtype,
        layout=layout,
        pixel_format=pixel_format,
    )
    return payload


def build_storage_image_payload(
    *,
    object_key: str,
    source_payload: dict[str, object] | None = None,
    width: int | None = None,
    height: int | None = None,
    media_type: str | None = None,
) -> dict[str, object]:
    """构建 storage 模式 image-ref payload。

    参数：
    - object_key：目标图片 object key。
    - source_payload：可选源图片 payload。
    - width：图片宽度。
    - height：图片高度。
    - media_type：图片媒体类型。

    返回：
    - dict[str, object]：storage 模式图片引用。
    """

    normalized_object_key = object_key.strip() if isinstance(object_key, str) else ""
    if not normalized_object_key:
        raise InvalidRequestError("storage image-ref payload 要求 object_key 不能为空")

    base_payload = (
        require_image_payload(source_payload) if source_payload is not None else {}
    )
    resolved_width = width if width is not None else base_payload.get("width")
    resolved_height = height if height is not None else base_payload.get("height")
    resolved_media_type = media_type or _normalize_optional_text(
        base_payload.get("media_type")
    )

    image_payload: dict[str, object] = {
        "transport_kind": IMAGE_TRANSPORT_STORAGE,
        "object_key": normalized_object_key,
        "media_type": resolved_media_type or infer_media_type(normalized_object_key),
    }
    normalized_width = _normalize_optional_dimension(resolved_width)
    normalized_height = _normalize_optional_dimension(resolved_height)
    if normalized_width is not None:
        image_payload["width"] = normalized_width
    if normalized_height is not None:
        image_payload["height"] = normalized_height
    return image_payload


def build_local_image_payload(
    *,
    local_path: str,
    source_payload: dict[str, object] | None = None,
    width: int | None = None,
    height: int | None = None,
    media_type: str | None = None,
) -> dict[str, object]:
    """构建 local-path 模式 image-ref payload。

    参数：
    - local_path：当前主机可读的图片绝对路径。
    - source_payload：可选源图片 payload。
    - width：图片宽度。
    - height：图片高度。
    - media_type：图片媒体类型。

    返回：
    - dict[str, object]：local-path 模式图片引用。
    """

    normalized_local_path = _normalize_local_image_path(local_path)
    base_payload = (
        require_image_payload(source_payload) if source_payload is not None else {}
    )
    resolved_width = width if width is not None else base_payload.get("width")
    resolved_height = height if height is not None else base_payload.get("height")
    resolved_media_type = media_type or _normalize_optional_text(
        base_payload.get("media_type")
    )
    image_payload: dict[str, object] = {
        "transport_kind": IMAGE_TRANSPORT_LOCAL_PATH,
        "local_path": normalized_local_path,
        "media_type": resolved_media_type or infer_media_type(normalized_local_path),
    }
    normalized_width = _normalize_optional_dimension(resolved_width)
    normalized_height = _normalize_optional_dimension(resolved_height)
    if normalized_width is not None:
        image_payload["width"] = normalized_width
    if normalized_height is not None:
        image_payload["height"] = normalized_height
    return image_payload


def build_image_payload(
    *,
    object_key: str,
    source_payload: dict[str, object],
    width: int | None = None,
    height: int | None = None,
    media_type: str | None = None,
) -> dict[str, object]:
    """基于源图片 payload 生成新的 image-ref payload。

    参数：
    - object_key：目标图片 object key。
    - source_payload：源图片 payload。
    - width：可选宽度覆盖值。
    - height：可选高度覆盖值。
    - media_type：可选媒体类型覆盖值。

    返回：
    - dict[str, object]：新的 image-ref payload。
    """

    return build_storage_image_payload(
        object_key=object_key,
        source_payload=source_payload,
        width=width,
        height=height,
        media_type=media_type,
    )


def register_image_bytes(
    request: WorkflowNodeExecutionRequest,
    *,
    content: bytes,
    media_type: str,
    width: int | None = None,
    height: int | None = None,
    shape: tuple[int, ...] = (),
    dtype: str | None = None,
    layout: str | None = None,
    pixel_format: str | None = None,
    created_by_node_id: str | None = None,
) -> dict[str, object]:
    """把图片字节注册到 execution image registry，并返回 memory payload。

    参数：
    - request：当前节点执行请求。
    - content：图片编码后字节。
    - media_type：图片媒体类型。
    - width：图片宽度。
    - height：图片高度。
    - shape：raw 图片 shape。
    - dtype：raw 数据类型。
    - layout：raw 数据布局。
    - pixel_format：raw 像素格式。
    - created_by_node_id：创建节点 id。

    返回：
    - dict[str, object]：memory 模式图片引用。
    """

    image_registry = require_execution_image_registry(request)
    image_entry = image_registry.register_image_bytes(
        content=content,
        media_type=media_type,
        width=width,
        height=height,
        shape=shape,
        dtype=dtype,
        layout=layout,
        pixel_format=pixel_format,
        created_by_node_id=created_by_node_id or request.node_id,
    )
    return build_memory_image_payload(
        image_handle=image_entry.image_handle,
        media_type=image_entry.media_type,
        width=image_entry.width,
        height=image_entry.height,
        shape=image_entry.shape,
        dtype=image_entry.dtype,
        layout=image_entry.layout,
        pixel_format=image_entry.pixel_format,
        content_sha256=image_entry.content_sha256,
    )


def register_image_matrix(
    request: WorkflowNodeExecutionRequest,
    *,
    image_matrix: Any,
    created_by_node_id: str | None = None,
    final_output: bool = False,
) -> dict[str, object]:
    """把 OpenCV matrix 以规范 raw BGR24/GRAY8 注册到 execution image registry。

    参数：
    - request：当前节点执行请求。
    - image_matrix：OpenCV 图片矩阵。
    - created_by_node_id：创建节点 id。
    - final_output：节点直接交付此引用，内部不依赖跨 Run 的内容摘要。

    返回：
    - dict[str, object]：memory 模式 raw 图片引用。
    """

    import cv2
    import numpy as np

    matrix_shape = tuple(int(item) for item in getattr(image_matrix, "shape", ()))
    is_grayscale = len(matrix_shape) == 2 or (
        len(matrix_shape) == 3 and matrix_shape[2] == 1
    )
    if is_grayscale:
        normalized_matrix = prepare_matrix_for_raw_gray8(
            cv2_module=cv2,
            np_module=np,
            image_matrix=image_matrix,
        )
    else:
        normalized_matrix = prepare_matrix_for_raw_bgr24(
            cv2_module=cv2,
            np_module=np,
            image_matrix=image_matrix,
        )
    image_registry = require_execution_image_registry(request)
    height, width = normalized_matrix.shape[:2]
    image_entry = image_registry.register_image_matrix(
        matrix=normalized_matrix,
        width=int(width),
        height=int(height),
        created_by_node_id=created_by_node_id or request.node_id,
        final_output=final_output and created_by_node_id is None,
    )
    raw_fields = (
        build_raw_gray8_payload_fields(width=int(width), height=int(height))
        if is_grayscale
        else build_raw_bgr24_payload_fields(width=int(width), height=int(height))
    )
    return build_memory_image_payload(
        image_handle=image_entry.image_handle,
        media_type=str(raw_fields["media_type"]),
        width=int(raw_fields["width"]),
        height=int(raw_fields["height"]),
        shape=tuple(int(item) for item in raw_fields["shape"]),
        dtype=str(raw_fields["dtype"]),
        layout=str(raw_fields["layout"]),
        pixel_format=str(raw_fields["pixel_format"]),
        content_sha256=image_entry.content_sha256,
    )


def register_typed_image_matrix(
    request: WorkflowNodeExecutionRequest,
    *,
    image_matrix: Any,
    created_by_node_id: str | None = None,
) -> dict[str, object]:
    """保留 uint8/uint16/float32 dtype 注册执行期图片。"""

    matrix_shape = tuple(int(item) for item in getattr(image_matrix, "shape", ()))
    if len(matrix_shape) not in {2, 3}:
        raise InvalidRequestError(
            "typed image matrix 必须是二维或 HWC 三维数组",
            details={"shape": list(matrix_shape)},
        )
    height, width = matrix_shape[:2]
    image_entry = require_execution_image_registry(
        request
    ).register_typed_image_matrix(
        matrix=image_matrix,
        width=int(width),
        height=int(height),
        created_by_node_id=created_by_node_id or request.node_id,
    )
    return build_memory_image_payload(
        image_handle=image_entry.image_handle,
        media_type=image_entry.media_type,
        width=image_entry.width,
        height=image_entry.height,
        shape=image_entry.shape,
        dtype=image_entry.dtype,
        layout=image_entry.layout,
        pixel_format=image_entry.pixel_format,
        content_sha256=image_entry.content_sha256,
    )


def load_image_matrix(
    request: WorkflowNodeExecutionRequest,
    *,
    input_name: str = "image",
    cv2_module: Any,
    np_module: Any,
    imdecode_flags: int | None = None,
    copy_raw: bool = False,
    error_message: str = "图片节点无法读取输入图片",
) -> tuple[dict[str, object], Any]:
    """读取 image-ref 并返回 OpenCV matrix。"""

    return load_image_matrix_from_payload(
        request,
        image_payload=request.input_values.get(input_name),
        cv2_module=cv2_module,
        np_module=np_module,
        imdecode_flags=imdecode_flags,
        copy_raw=copy_raw,
        error_message=error_message,
    )


def load_image_matrix_from_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: object,
    cv2_module: Any,
    np_module: Any,
    imdecode_flags: int | None = None,
    copy_raw: bool = False,
    error_message: str = "图片节点无法读取输入图片",
) -> tuple[dict[str, object], Any]:
    """读取任意 image-ref payload 并转换为 OpenCV matrix。"""

    normalized_payload = require_image_payload(image_payload)
    image_access_started_at = _start_workflow_image_access_timing(request)
    if normalized_payload.get("transport_kind") == IMAGE_TRANSPORT_MEMORY:
        image_handle = _normalize_optional_text(normalized_payload.get("image_handle"))
        if image_handle is not None and _is_raw_image_payload(normalized_payload):
            image_registry = require_execution_image_registry(request)
            matrix = image_registry.read_matrix(image_handle)
            if matrix is not None:
                entry = image_registry.get_entry(image_handle)
                _validate_registry_matrix_payload(entry, normalized_payload)
                if is_raw_gray8_payload(normalized_payload):
                    matrix = prepare_matrix_for_raw_gray8(
                        cv2_module=cv2_module,
                        np_module=np_module,
                        image_matrix=matrix,
                        copy_matrix=copy_raw,
                    )
                else:
                    if is_raw_bgr24_payload(normalized_payload):
                        matrix = prepare_matrix_for_raw_bgr24(
                            cv2_module=cv2_module,
                            np_module=np_module,
                            image_matrix=matrix,
                            copy_matrix=copy_raw,
                        )
                    elif copy_raw:
                        matrix = matrix.copy()
                matrix = _apply_registry_matrix_decode_flags(
                    cv2_module=cv2_module,
                    matrix=matrix,
                    imdecode_flags=imdecode_flags,
                )
                _record_workflow_image_access_timing(
                    request,
                    field_name="workflow_raw_view_ms",
                    started_at=image_access_started_at,
                )
                return normalized_payload, matrix
    image_registry = require_execution_image_registry(request)
    decode_cache_key = _build_decoded_matrix_cache_key(
        request,
        normalized_payload,
        imdecode_flags=imdecode_flags,
    )
    preview_lifetime = request.execution_metadata.get("_preview_lifetime")
    if preview_lifetime is not None:
        preview_lifetime.track_decode(normalized_payload.get("image_handle"), decode_cache_key)

    decoded_on_this_call = False

    def decode_matrix() -> Any:
        """只在当前输入首次使用时读取并解码图片。"""

        nonlocal decoded_on_this_call
        decoded_on_this_call = True
        borrowed_image_view = _try_load_borrowed_image_view(
            request,
            image_payload=normalized_payload,
        )
        if borrowed_image_view is not None:
            matrix = decode_image_bytes_to_matrix(
                cv2_module=cv2_module,
                np_module=np_module,
                image_bytes=borrowed_image_view,
                image_payload=normalized_payload,
                imdecode_flags=imdecode_flags,
                error_message="图片节点无法读取输入图片",
                copy_raw=False,
            )
            return _DecodedMatrixResult(
                matrix=matrix,
                cache_size_bytes=_estimate_borrowed_matrix_private_nbytes(
                    matrix=matrix,
                    borrowed_view=borrowed_image_view,
                    np_module=np_module,
                ),
            )
        _, image_bytes = load_image_bytes_from_payload(
            request,
            image_payload=normalized_payload,
        )
        return decode_image_bytes_to_matrix(
            cv2_module=cv2_module,
            np_module=np_module,
            image_bytes=image_bytes,
            image_payload=normalized_payload,
            imdecode_flags=imdecode_flags,
            error_message=error_message,
            copy_raw=False,
        )

    try:
        matrix = image_registry.get_or_decode_matrix(
            cache_key=decode_cache_key,
            decoder=decode_matrix,
            share_across_runs=(
                normalized_payload.get("transport_kind")
                in {IMAGE_TRANSPORT_STORAGE, IMAGE_TRANSPORT_LOCAL_PATH}
            ),
        )
    finally:
        if decoded_on_this_call:
            _record_workflow_image_access_timing(
                request,
                field_name=(
                    "workflow_raw_view_ms"
                    if _is_raw_image_payload(normalized_payload)
                    else "workflow_image_decode_ms"
                ),
                started_at=image_access_started_at,
            )
    return normalized_payload, matrix.copy() if copy_raw else matrix


def _start_workflow_image_access_timing(
    request: WorkflowNodeExecutionRequest,
) -> float | None:
    """仅在诊断模式下读取高分辨率单调时钟，避免亚毫秒阶段被量化。"""

    timings = request.execution_metadata.get(_WORKFLOW_IMAGE_ACCESS_TIMINGS_KEY)
    return perf_counter() if isinstance(timings, _WorkflowImageAccessTimings) else None


def _record_workflow_image_access_timing(
    request: WorkflowNodeExecutionRequest,
    *,
    field_name: str,
    started_at: float | None,
) -> None:
    """把一次 cache miss 图片访问耗时写入 Run 级共享计时器。"""

    if started_at is None:
        return
    timings = request.execution_metadata.get(_WORKFLOW_IMAGE_ACCESS_TIMINGS_KEY)
    if not isinstance(timings, _WorkflowImageAccessTimings):
        return
    timings.add(
        field_name=field_name,
        elapsed_ms=max(0.0, perf_counter() - started_at) * 1_000,
    )


def _try_load_borrowed_image_view(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: dict[str, object],
) -> memoryview | None:
    """借用 buffer/frame 对应的只读 mmap 区域，编码图片也不复制。"""

    transport_kind = str(image_payload.get("transport_kind") or "")
    if transport_kind not in {IMAGE_TRANSPORT_BUFFER, IMAGE_TRANSPORT_FRAME}:
        return None
    local_buffer_reader = require_local_buffer_reader(request)
    if transport_kind == IMAGE_TRANSPORT_BUFFER:
        read_view = getattr(local_buffer_reader, "read_buffer_ref_view", None)
        raw_ref = image_payload.get("buffer_ref")
        if not callable(read_view) or raw_ref is None:
            return None
        borrowed_view = read_view(BufferRef.model_validate(raw_ref))
    else:
        read_view = getattr(local_buffer_reader, "read_frame_ref_view", None)
        raw_ref = image_payload.get("frame_ref")
        if not callable(read_view) or raw_ref is None:
            return None
        borrowed_view = read_view(FrameRef.model_validate(raw_ref))
    if not isinstance(borrowed_view, memoryview):
        raise ServiceConfigurationError(
            "LocalBufferBroker borrowed view 必须返回 memoryview",
            details={"transport_kind": transport_kind},
        )
    return borrowed_view.toreadonly()


def _estimate_borrowed_matrix_private_nbytes(
    *,
    matrix: Any,
    borrowed_view: memoryview,
    np_module: Any,
) -> int:
    """只计入 raw 格式转换后新分配的矩阵，不重复计入 mmap 像素区。"""

    shares_memory = getattr(np_module, "shares_memory", None)
    if callable(shares_memory):
        borrowed_array = np_module.frombuffer(borrowed_view, dtype=np_module.uint8)
        if bool(shares_memory(matrix, borrowed_array)):
            return 0
    return _estimate_matrix_nbytes(matrix)


def _build_decoded_matrix_cache_key(
    request: WorkflowNodeExecutionRequest,
    image_payload: dict[str, object],
    *,
    imdecode_flags: int | None,
) -> str:
    """为单次执行中的图片版本构造紧凑的解码缓存 key。

    storage/local-path 输入包含文件版本指纹，避免文件覆盖后仍读取旧矩阵；
    其他传输模式只使用稳定引用和解码相关元数据，不把任意扩展字段或大文本复制到 key。
    """

    transport_kind = str(image_payload.get("transport_kind") or "")
    reference: object
    if transport_kind == IMAGE_TRANSPORT_STORAGE:
        object_key = str(image_payload.get("object_key") or "")
        storage_version: tuple[int, int, int] | None = None
        try:
            source_path = require_dataset_storage(request).resolve(object_key)
            file_stat = source_path.stat()
            storage_version = (
                int(file_stat.st_size),
                int(file_stat.st_mtime_ns),
                int(file_stat.st_ctime_ns),
            )
        except OSError:
            # 实际读取路径继续负责返回统一的“文件不存在/无法读取”业务错误。
            storage_version = None
        reference = (object_key, storage_version)
    elif transport_kind == IMAGE_TRANSPORT_LOCAL_PATH:
        local_path = str(image_payload.get("local_path") or "")
        local_path_version: tuple[int, int, int] | None = None
        try:
            file_stat = Path(local_path).stat()
            local_path_version = (
                int(file_stat.st_size),
                int(file_stat.st_mtime_ns),
                int(file_stat.st_ctime_ns),
            )
        except OSError:
            # 实际读取路径继续负责返回统一的文件业务错误。
            local_path_version = None
        reference = (local_path, local_path_version)
    elif transport_kind == IMAGE_TRANSPORT_MEMORY:
        reference = str(image_payload.get("image_handle") or "")
    elif transport_kind == IMAGE_TRANSPORT_BUFFER:
        reference = image_payload.get("buffer_ref")
    elif transport_kind == IMAGE_TRANSPORT_FRAME:
        reference = image_payload.get("frame_ref")
    else:  # require_image_payload 已校验；这里保留防御性分支。
        reference = None
    canonical_payload = json.dumps(
        {
            "transport_kind": transport_kind,
            "reference": reference,
            "media_type": image_payload.get("media_type"),
            "shape": image_payload.get("shape"),
            "dtype": image_payload.get("dtype"),
            "layout": image_payload.get("layout"),
            "pixel_format": image_payload.get("pixel_format"),
            "imdecode_flags": imdecode_flags,
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()


def _build_shared_decoded_cache_prefix(scope_id: str) -> str:
    """构造不会与普通 SHA key 冲突的 scope 前缀。"""

    scope_digest = hashlib.sha256(scope_id.encode("utf-8")).hexdigest()
    return f"scope:{scope_digest}:"


def _build_shared_decoded_cache_key(*, scope_id: str, cache_key: str) -> str:
    """构造 runtime scope 隔离的跨 Run 解码缓存 key。"""

    return f"{_build_shared_decoded_cache_prefix(scope_id)}{cache_key}"


def _estimate_matrix_nbytes(matrix: Any) -> int:
    """估算矩阵持有的数据字节数，未知对象按 0 处理。"""

    raw_nbytes = getattr(matrix, "nbytes", 0)
    try:
        return max(0, int(raw_nbytes))
    except (TypeError, ValueError, OverflowError):
        return 0


def _make_cached_matrix_read_only(matrix: Any) -> None:
    """把共享解码矩阵标记为只读，防止并行节点污染其他分支输入。"""

    set_flags = getattr(matrix, "setflags", None)
    if callable(set_flags):
        set_flags(write=False)


def build_response_image_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: object,
    response_transport_mode: str = RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64,
    object_key: str | None = None,
    save_location: str | None = None,
    variant_name: str = "response-image",
    overwrite: bool = True,
) -> dict[str, object]:
    """把内部 image-ref payload 转换为对外 JSON 安全的响应图片结构。

    参数：
    - request：当前节点执行请求。
    - image_payload：内部 image-ref payload。
    - response_transport_mode：响应传输方式，支持 inline-base64 或 storage-ref。
    - object_key：可选目标 object key，仅在 storage-ref 模式下使用。
    - variant_name：自动生成目标 object key 时使用的变体名称。
    - overwrite：storage-ref 模式下是否允许覆盖目标文件。

    返回：
    - dict[str, object]：对外响应使用的稳定图片结构。
    """

    mode = _normalize_response_transport_mode(response_transport_mode)
    original = require_image_payload(image_payload)
    location = resolve_optional_save_location(save_location, scope="file")
    saved_image: tuple[dict[str, object], bytes] | None = None
    saved_file = None
    if location is not None:
        # raw 副本使用保存目标的格式，原本就已编码的输入始终保留原字节。
        saved_image = load_encoded_image_bytes_from_payload(
            request,
            image_payload=original,
            target_location=location.object_key or str(location.filesystem_path),
        )
        saved_file = save_bytes(
            request, save_location=location, content=saved_image[1], overwrite=overwrite
        )

    if mode == RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64:
        if saved_image is not None and _can_reuse_saved_image(
            original, saved_image, target=None
        ):
            payload, content = saved_image
        else:
            payload, content = load_encoded_image_bytes_from_payload(
                request, image_payload=original
            )
        response_image: dict[str, object] = {
            "transport_kind": mode,
            "image_base64": base64.b64encode(content).decode("ascii"),
        }
    else:
        if (
            saved_image is not None
            and saved_file is not None
            and saved_file.kind == SAVE_LOCATION_OBJECT_STORE
        ):
            # 已经写入的副本就是响应目标，不再覆盖写或重新编码。
            payload = saved_image[0]
            object_key = saved_file.object_key
        elif (
            original["transport_kind"] == IMAGE_TRANSPORT_STORAGE
            and object_key is None
            and not _is_raw_image_payload(original)
        ):
            payload = original
            object_key = str(original["object_key"])
        else:
            payload = _store_image_payload(
                request,
                normalized_source_payload=original,
                object_key=object_key,
                overwrite=overwrite,
                variant_name=variant_name,
                saved_image=saved_image,
            )
            object_key = str(payload["object_key"])
        response_image = {"transport_kind": mode, "object_key": object_key}

    response_image["media_type"] = str(payload["media_type"])
    for dimension in ("width", "height"):
        size = _normalize_optional_dimension(payload.get(dimension))
        if size is not None:
            response_image[dimension] = size
    if saved_file is not None:
        response_image["saved_output"] = saved_file.to_payload()
    return response_image


def _can_reuse_saved_image(
    original: dict[str, object],
    saved_image: tuple[dict[str, object], bytes],
    target: str | None,
) -> bool:
    """原始矩阵只在输出格式一致时复用保存副本，内联目标默认使用 JPEG。"""
    if not _is_raw_image_payload(original):
        return True
    extension = _resolve_encoded_output_extension(target)
    return saved_image[0]["media_type"] == infer_media_type(f"image{extension}")


class _PreviewResizeBands:
    """一帧的面积缩放。两个调用方各自领取连续行，直接写入唯一的缩略图。"""

    def __init__(self, size: tuple[int, int], count: int) -> None:
        """size 是整幅显示尺寸，count 是源图和显示图共有的等高分段数。"""
        import numpy as np

        self.output = np.empty((size[1], size[0]), dtype=np.uint8)
        self._count = count
        self._next = 0
        self._lock = Lock()

    @classmethod
    def for_matrix(
        cls, matrix: np.ndarray, size: tuple[int, int]
    ) -> _PreviewResizeBands | None:
        """仅拆分大幅 Mono8 和单线程算子，其余矩阵继续由 OpenCV 整幅处理。"""
        import cv2
        import numpy as np

        if (
            matrix.ndim != 2
            or matrix.dtype != np.uint8
            or matrix.size < 4 * 1024 * 1024
            or cv2.getNumThreads() != 1
        ):
            return None
        height = matrix.shape[0]
        common = gcd(height, size[1])
        # 每段的首尾必须同时落在源图和目标图的整行边界。归一化后的
        # 源行数是 2 的幂时，纵向覆盖权重才可由二进制浮点精确表示。
        period = height // common
        if period & (period - 1):
            return None
        for count in (8, 4, 2):
            if common % count == 0:
                return cls(size, count)
        return None

    def fill(self, matrix: np.ndarray) -> bool:
        """缩放未领取的行段。返回 True 表示本线程独立写完了整幅图。"""
        import cv2

        src_rows = matrix.shape[0] // self._count
        dst_rows = self.output.shape[0] // self._count
        completed = 0
        while True:
            with self._lock:
                index = self._next
                if index == self._count:
                    return completed == self._count
                self._next += 1
            cv2.resize(
                matrix[index * src_rows : (index + 1) * src_rows],
                (self.output.shape[1], dst_rows),
                dst=self.output[index * dst_rows : (index + 1) * dst_rows],
                interpolation=cv2.INTER_AREA,
            )
            completed += 1


class _WorkerPreviewEncoder:
    """正式 Worker 独占的单个原图编码线程，任一时刻只接收一张图。"""

    def __init__(self) -> None:
        """用非阻塞锁限制提交，线程由进程资源作用域统一回收。"""
        self._slot = Lock()
        self._ready = Event()
        self._closed = False
        self._pending: tuple[
            np.ndarray, Future[dict[str, object]], _PreviewResizeBands | None
        ] | None = None
        self._thread = Thread(
            target=self._run, name="workflow-preview-source", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        """每次只取当前调用交接的矩阵，通知调用方之前释放线程内的借用。"""
        while True:
            self._ready.wait()
            self._ready.clear()
            if self._pending is None:
                return
            matrix, source, bands = self._pending
            self._pending = None
            try:
                result = _inline_jpeg(matrix, "raw 图片无法编码为对外响应图片")
                if bands is not None:
                    bands.fill(matrix)
            except BaseException as error:  # noqa: BLE001 任何线程错误都必须交还调用方
                del matrix, bands
                # 原异常栈包含编码器的矩阵参数，不能由常驻线程跨帧持有。
                source.set_exception(error.with_traceback(None))
            else:
                del matrix, bands
                source.set_result(result)
            finally:
                result = None
                del source

    def close(self) -> None:
        """在 Worker 确认停止前等待编码线程退出。"""
        with self._slot:
            if not self._closed:
                self._closed = True
                self._ready.set()
                self._thread.join()

    def try_encode(
        self, matrix: np.ndarray
    ) -> tuple[dict[str, object], dict[str, object], float] | None:
        """同帧原图与缩略图并行只读，忙时让其他图在自己的节点中串行处理。"""
        if not self._slot.acquire(blocking=False):
            return None
        try:
            if self._closed:
                raise RuntimeError("原图编码线程已关闭")
            size, scale = _preview_resize_size(matrix)
            bands = _PreviewResizeBands.for_matrix(matrix, size)
            source: Future[dict[str, object]] = Future()
            self._pending = (matrix, source, bands)
            self._ready.set()
            try:
                if bands is None:
                    display_matrix, scale = _resize_preview_matrix(matrix)
                else:
                    # 原图先编码完时才参与缩放。独立写完时不必等原图，可立即编码缩略图。
                    if not bands.fill(matrix) and source.exception() is not None:
                        # 其他分段未写完时不能读取输出，由 finally 统一抛出原图错误。
                        return None
                    display_matrix = bands.output
                display = _inline_jpeg(display_matrix, "Preview display 图片无法编码")
            finally:
                # 缩放或编码失败也必须先结束矩阵借用，原图错误与串行路径一样优先。
                try:
                    original = source.result()
                finally:
                    # 失败时切断 Future → 异常 → 调用栈 → Future 的引用环。
                    del source
            return original, display, scale
        finally:
            self._slot.release()


def validate_raw_preview_matrix(request: WorkflowNodeExecutionRequest) -> np.ndarray | None:
    """校验本次 Run 的原图引用，返回仅在节点调用内有效的只读视图。"""
    value = request.input_values.get("image")
    if not isinstance(value, dict) or not _is_raw_image_payload(value):
        return None
    payload = require_image_payload(value)
    if payload["transport_kind"] != IMAGE_TRANSPORT_MEMORY:
        return None
    entry = require_execution_image_registry(request).get_entry(str(payload["image_handle"]))
    matrix = entry.matrix
    if matrix is None or entry.media_type != IMAGE_MEDIA_TYPE_RAW:
        return None
    _validate_registry_matrix_payload(entry, payload)
    if (
        matrix.shape != entry.shape
        or str(matrix.dtype) != entry.dtype
        or matrix.nbytes != entry.byte_length
        or payload.get("width", entry.width) != entry.width
        or payload.get("height", entry.height) != entry.height
        or payload.get("content_sha256", entry.content_sha256) != entry.content_sha256
    ):
        raise InvalidRequestError("预览图像元数据与当前执行登记不一致")
    view = matrix.view()
    view.setflags(write=False)
    return view


def copy_raw_preview_matrix(
    request: WorkflowNodeExecutionRequest, *, max_bytes: int
) -> np.ndarray | None:
    """校验引用和预算，仅对具有完整不可变底层缓冲区的图像共享快照。"""
    import numpy as np

    matrix = validate_raw_preview_matrix(request)
    if matrix is None:
        return None
    if matrix.nbytes > max_bytes:
        raise OverflowError("原图超过预览快照容量")
    # 只读标记不能阻止其他视图写入。只共享精确 bytes 或有完整借用期的独立灰度帧，
    # 排除 SDK 指针、可写数组及小视图长期持有超出预算的大缓冲区。
    owner = matrix
    while type(owner) is np.ndarray:
        owner = owner.base
    if type(owner) is bytes and len(owner) == matrix.nbytes and matrix.flags.c_contiguous:
        return matrix
    if type(owner) is _GrayFrameOwner and owner.matches(matrix):
        return matrix
    snapshot = matrix.copy()
    snapshot.setflags(write=False)
    return snapshot


def build_inline_preview_from_matrix(matrix: np.ndarray) -> dict[str, object]:
    """同步编码独立矩阵快照，返回与节点相同的原图、缩略图和坐标信息。"""
    height, width = matrix.shape[:2]
    source = _inline_jpeg(matrix, "raw 图片无法编码为对外响应图片")
    display, scale = source, 1.0
    if max(width, height) > PREVIEW_DISPLAY_MAX_LONG_EDGE:
        resized, scale = _resize_preview_matrix(matrix)
        display = _inline_jpeg(resized, "Preview display 图片无法编码")
    return _preview_image_response(source, display, width, height, scale)


def _inline_jpeg(matrix: np.ndarray, error_message: str) -> dict[str, object]:
    """直接读取编码缓冲区，用原有质量和通道生成内联 JPEG。"""
    import cv2

    encoded = encode_matrix_to_image_buffer(
        cv2_module=cv2,
        image_matrix=matrix,
        extension=PREVIEW_DISPLAY_EXTENSION,
        error_message=error_message,
    )
    return {
        "transport_kind": RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64,
        "media_type": PREVIEW_DISPLAY_MEDIA_TYPE,
        "width": int(matrix.shape[1]),
        "height": int(matrix.shape[0]),
        "image_base64": base64.b64encode(encoded).decode("ascii"),
    }


def _preview_resize_size(matrix: np.ndarray) -> tuple[tuple[int, int], float]:
    """由原图统一计算显示尺寸和比例，分段时也只对整幅图取整。"""
    height, width = matrix.shape[:2]
    scale = PREVIEW_DISPLAY_MAX_LONG_EDGE / float(max(width, height))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return size, scale


def _resize_preview_matrix(matrix: np.ndarray) -> tuple[np.ndarray, float]:
    """对超过显示长边的原图按相同的比例和面积插值生成缩略矩阵。"""
    import cv2

    size, scale = _preview_resize_size(matrix)
    return cv2.resize(matrix, size, interpolation=cv2.INTER_AREA), scale


def build_preview_response_image_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: object,
    response_transport_mode: str = RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64,
    object_key: str | None = None,
    save_location: str | None = None,
    display_object_key: str | None = None,
    variant_name: str = "preview-image",
    overwrite: bool = True,
) -> dict[str, object]:
    """构建前端 Preview 使用的 source/display 双层图片结构。

    source_image 始终表示原图坐标空间，交互式取参面板必须使用它；
    display_image 只服务节点卡片和 gallery 缩略预览，高分辨率图片才会降采样。
    """

    preview_sink = request.execution_metadata.get("_editor_preview_image_sink")
    if callable(preview_sink):
        return preview_sink(request, image_payload=image_payload, save_location=save_location,
                            variant_name=variant_name, overwrite=overwrite)
    normalized_mode = _normalize_response_transport_mode(response_transport_mode)
    original_image_payload = require_image_payload(image_payload)
    source_width, source_height = _read_payload_dimensions(original_image_payload)
    loaded_image: PreviewLoadedImage | None = None
    if source_width is None or source_height is None:
        loaded_image = _load_preview_image_matrix(
            request,
            image_payload=original_image_payload,
        )
        _, _, loaded_width, loaded_height = loaded_image
        source_width = loaded_width if loaded_width > 0 else None
        source_height = loaded_height if loaded_height > 0 else None
    high_resolution = _is_high_resolution_preview_image(source_width, source_height)
    source_mode = normalized_mode
    if (
        high_resolution
        and normalized_mode == RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64
        and object_key is not None
    ):
        source_mode = RESPONSE_IMAGE_TRANSPORT_STORAGE_REF

    context = getattr(request, "runtime_context", None)
    scope = getattr(context, "process_resource_scope", None)
    if (
        source_mode == RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64
        and not _normalize_optional_text(save_location)
        and original_image_payload["transport_kind"] == IMAGE_TRANSPORT_MEMORY
        and _is_raw_image_payload(original_image_payload)
    ):
        loaded_image = loaded_image or _load_preview_image_matrix(
            request, image_payload=original_image_payload
        )
        _, matrix, width, height = loaded_image
        if (
            max(width, height) > PREVIEW_DISPLAY_MAX_LONG_EDGE
            and getattr(context, "worker_identity", None) is not None
            and scope is not None
        ):
            encoder = scope.get_or_create(
                _WorkerPreviewEncoder, _WorkerPreviewEncoder, _WorkerPreviewEncoder.close
            )
            images = encoder.try_encode(matrix)
            if images is not None:
                source, display, scale = images
                return _preview_image_response(source, display, width, height, scale)
        return build_inline_preview_from_matrix(matrix)

    source_image = build_response_image_payload(
        request,
        image_payload=original_image_payload,
        response_transport_mode=source_mode,
        object_key=object_key,
        save_location=save_location,
        variant_name=variant_name,
        overwrite=overwrite,
    )
    source_width, source_height = _read_payload_dimensions(
        source_image, fallback=(source_width, source_height)
    )
    display_image = source_image
    display_scale = 1.0
    if _is_high_resolution_preview_image(source_width, source_height):
        display_image, detected_source_width, detected_source_height, display_scale = (
            _build_resized_preview_display_image(
                request,
                image_payload=original_image_payload,
                source_image=source_image,
                response_transport_mode=normalized_mode,
                object_key=display_object_key,
                variant_name=f"{variant_name}-display",
                loaded_image=loaded_image,
            )
        )
        source_width = detected_source_width
        source_height = detected_source_height

    return _preview_image_response(
        source_image, display_image, source_width, source_height, display_scale
    )


def _preview_image_response(
    source_image: dict[str, object],
    display_image: dict[str, object],
    source_width: int | None,
    source_height: int | None,
    display_scale: float,
) -> dict[str, object]:
    """按同一契约保留原图、显示图和坐标比例。"""
    display_width, display_height = _read_payload_dimensions(display_image)
    response_image = dict(display_image)
    response_image["source_image"] = dict(source_image)
    response_image["display_image"] = dict(display_image)
    if source_width is not None:
        response_image["source_width"] = int(source_width)
    if source_height is not None:
        response_image["source_height"] = int(source_height)
    if display_width is not None:
        response_image["display_width"] = int(display_width)
    if display_height is not None:
        response_image["display_height"] = int(display_height)
    response_image["display_scale"] = round(float(display_scale), 8)
    response_image["preview_image_kind"] = (
        "display" if display_image != source_image else "source"
    )
    return response_image


def _build_resized_preview_display_image(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: dict[str, object],
    source_image: dict[str, object],
    response_transport_mode: str,
    object_key: str | None,
    variant_name: str,
    loaded_image: PreviewLoadedImage | None = None,
) -> tuple[dict[str, object], int | None, int | None, float]:
    """为节点卡片构建高分辨率图片的 display 版本。"""

    import cv2

    if loaded_image is None:
        normalized_payload, image_matrix, source_width, source_height = (
            _load_preview_image_matrix(
                request,
                image_payload=image_payload,
            )
        )
    else:
        normalized_payload, image_matrix, source_width, source_height = loaded_image
    if source_width <= 0 or source_height <= 0:
        return dict(source_image), None, None, 1.0
    if max(source_width, source_height) <= PREVIEW_DISPLAY_MAX_LONG_EDGE:
        return dict(source_image), source_width, source_height, 1.0

    display_matrix, scale = _resize_preview_matrix(image_matrix)
    display_height, display_width = display_matrix.shape[:2]
    if (
        response_transport_mode == RESPONSE_IMAGE_TRANSPORT_STORAGE_REF
        and object_key is not None
    ):
        display_bytes = encode_matrix_to_image_bytes(
            cv2_module=cv2,
            image_matrix=display_matrix,
            extension=PREVIEW_DISPLAY_EXTENSION,
            error_message="Preview display 图片无法编码",
        )
        stored_payload = write_image_bytes(
            request,
            source_payload=normalized_payload,
            content=display_bytes,
            object_key=object_key,
            variant_name=variant_name,
            output_extension=PREVIEW_DISPLAY_EXTENSION,
            width=display_width,
            height=display_height,
            media_type=PREVIEW_DISPLAY_MEDIA_TYPE,
        )
        display_image: dict[str, object] = {
            "transport_kind": RESPONSE_IMAGE_TRANSPORT_STORAGE_REF,
            "media_type": PREVIEW_DISPLAY_MEDIA_TYPE,
            "object_key": str(stored_payload["object_key"]),
            "width": display_width,
            "height": display_height,
        }
        return display_image, source_width, source_height, scale

    display_image = _inline_jpeg(display_matrix, "Preview display 图片无法编码")
    return display_image, source_width, source_height, scale


def _load_preview_image_matrix(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: dict[str, object],
) -> PreviewLoadedImage:
    """读取 Preview helper 专用图片矩阵，避免高分辨率预览重复解码。"""

    import cv2
    import numpy as np

    normalized_payload, image_matrix = load_image_matrix_from_payload(
        request,
        image_payload=image_payload,
        cv2_module=cv2,
        np_module=np,
    )
    if image_matrix.ndim < 2:
        return normalized_payload, image_matrix, 0, 0
    return (
        normalized_payload,
        image_matrix,
        int(image_matrix.shape[1]),
        int(image_matrix.shape[0]),
    )


def copy_image_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    source_payload: dict[str, object],
    object_key: str | None,
    overwrite: bool,
    variant_name: str,
) -> dict[str, object]:
    """复制图片到目标 object key，并返回新的 image-ref payload。

    参数：
    - request：当前节点执行请求。
    - source_payload：源图片 payload。
    - object_key：目标 object key；为空时自动生成。
    - overwrite：目标已存在时是否允许覆盖。
    - variant_name：自动生成 object key 时使用的变体名称。

    返回：
    - dict[str, object]：复制后的 image-ref payload。
    """

    return _store_image_payload(
        request,
        normalized_source_payload=require_image_payload(source_payload),
        object_key=object_key,
        overwrite=overwrite,
        variant_name=variant_name,
        saved_image=None,
    )


def _store_image_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    normalized_source_payload: dict[str, object],
    object_key: str | None,
    overwrite: bool,
    variant_name: str,
    saved_image: tuple[dict[str, object], bytes] | None,
) -> dict[str, object]:
    """写入指定或临时目标，优先复用同一调用内已保存的同格式字节。"""
    dataset_storage = require_dataset_storage(request)
    source_object_key = _normalize_optional_text(
        normalized_source_payload.get("object_key")
    )
    target_object_key = object_key or _build_default_target_object_key(
        request,
        normalized_source_payload=normalized_source_payload,
        variant_name=variant_name,
    )
    target_path = dataset_storage.resolve(target_object_key)
    if (
        target_path.exists()
        and not overwrite
        and target_object_key != source_object_key
    ):
        raise InvalidRequestError(
            "图片保存目标已存在，且当前节点未允许覆盖",
            details={"node_id": request.node_id, "object_key": target_object_key},
        )
    if saved_image is not None and _can_reuse_saved_image(
        normalized_source_payload, saved_image, target_object_key
    ):
        normalized_source_payload, image_bytes = saved_image
        dataset_storage.write_bytes(target_object_key, image_bytes)
    elif _is_raw_image_payload(normalized_source_payload):
        json_safe_payload, image_bytes = load_encoded_image_bytes_from_payload(
            request,
            image_payload=normalized_source_payload,
            target_location=target_object_key,
        )
        dataset_storage.write_bytes(target_object_key, image_bytes)
        normalized_source_payload = json_safe_payload
    elif (
        normalized_source_payload["transport_kind"] == IMAGE_TRANSPORT_STORAGE
        and source_object_key is not None
    ):
        if target_object_key != source_object_key:
            dataset_storage.copy_relative_file(source_object_key, target_object_key)
    else:
        _, image_bytes = load_image_bytes_from_payload(
            request, image_payload=normalized_source_payload
        )
        dataset_storage.write_bytes(target_object_key, image_bytes)
    _register_temporary_runtime_object_cleanup(
        request,
        object_key=target_object_key,
        was_generated=object_key is None,
    )
    return build_storage_image_payload(
        object_key=target_object_key,
        source_payload=normalized_source_payload,
    )


def write_image_bytes(
    request: WorkflowNodeExecutionRequest,
    *,
    source_payload: dict[str, object],
    content: bytes,
    object_key: str | None,
    variant_name: str,
    output_extension: str,
    width: int | None,
    height: int | None,
    media_type: str | None = None,
) -> dict[str, object]:
    """把图片字节写入文件存储，并返回新的 image-ref payload。

    参数：
    - request：当前节点执行请求。
    - source_payload：源图片 payload。
    - content：要写入的图片字节。
    - object_key：目标 object key；为空时自动生成。
    - variant_name：自动生成 object key 时使用的变体名称。
    - output_extension：目标图片扩展名。
    - width：输出宽度。
    - height：输出高度。
    - media_type：可选媒体类型。

    返回：
    - dict[str, object]：写入后的 image-ref payload。
    """

    dataset_storage = require_dataset_storage(request)
    normalized_source_payload = require_image_payload(source_payload)
    target_object_key = object_key or _build_default_target_object_key(
        request,
        normalized_source_payload=normalized_source_payload,
        variant_name=variant_name,
        output_extension=output_extension,
    )
    dataset_storage.write_bytes(target_object_key, content)
    _register_temporary_runtime_object_cleanup(
        request,
        object_key=target_object_key,
        was_generated=object_key is None,
    )
    return build_storage_image_payload(
        object_key=target_object_key,
        source_payload=normalized_source_payload,
        width=width,
        height=height,
        media_type=media_type,
    )


def infer_media_type(object_key: str) -> str:
    """根据 object key 推断媒体类型。

    参数：
    - object_key：图片 object key。

    返回：
    - str：推断后的媒体类型；未知时返回 image/png。
    """

    guessed_media_type, _ = mimetypes.guess_type(object_key)
    if isinstance(guessed_media_type, str) and guessed_media_type:
        return guessed_media_type
    return "image/png"


def infer_media_type_from_image_bytes(content: bytes) -> str:
    """根据图片字节头推断媒体类型。

    参数：
    - content：图片编码后字节。

    返回：
    - str：推断后的媒体类型；未知时返回 image/png。
    """

    if not isinstance(content, bytes) or not content:
        return "image/png"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content.startswith(b"BM"):
        return "image/bmp"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    if content.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    return "image/png"


def load_encoded_image_bytes_from_payload(
    request: WorkflowNodeExecutionRequest,
    *,
    image_payload: object,
    target_location: str | None = None,
) -> tuple[dict[str, object], bytes]:
    """读取图片并保证返回 bytes 是可保存、可传输的编码图片。

    raw BGR24 只在这里按需编码，内部节点流转不做 PNG/JPEG 编码。
    """

    normalized_image_payload = require_image_payload(image_payload)
    if not _is_raw_image_payload(normalized_image_payload):
        _, image_bytes = load_image_bytes_from_payload(
            request,
            image_payload=normalized_image_payload,
        )
        return normalized_image_payload, image_bytes

    import cv2
    import numpy as np

    _, image_matrix = load_image_matrix_from_payload(
        request,
        image_payload=normalized_image_payload,
        cv2_module=cv2,
        np_module=np,
    )
    output_extension = _resolve_encoded_output_extension(target_location)
    encoded_bytes = encode_matrix_to_image_bytes(
        cv2_module=cv2,
        image_matrix=image_matrix,
        extension=output_extension,
        error_message="raw 图片无法编码为对外响应图片",
    )
    safe_payload = dict(normalized_image_payload)
    safe_payload["media_type"] = infer_media_type(f"image{output_extension}")
    safe_payload["width"] = int(image_matrix.shape[1])
    safe_payload["height"] = int(image_matrix.shape[0])
    safe_payload.pop("shape", None)
    safe_payload.pop("dtype", None)
    safe_payload.pop("layout", None)
    safe_payload.pop("pixel_format", None)
    return safe_payload, encoded_bytes


def _resolve_encoded_output_extension(target_object_key: str | None) -> str:
    """为 raw 图片对外输出选择编码扩展名。"""

    if isinstance(target_object_key, str) and target_object_key.strip():
        suffix = PurePosixPath(target_object_key.strip()).suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}:
            return suffix
    return ".jpg"


def _is_raw_image_payload(payload: dict[str, object]) -> bool:
    """判断 image-ref payload 是否为 raw 图片。"""

    media_type = payload.get("media_type")
    return (
        isinstance(media_type, str)
        and media_type.strip().lower() == IMAGE_MEDIA_TYPE_RAW
    )


def _typed_matrix_pixel_format(*, dtype: str, channel_count: int) -> str:
    """返回执行期 typed matrix 的稳定像素格式名称。"""

    depth = {"uint8": "8", "uint16": "16", "float32": "32f"}[dtype]
    prefix = {1: "gray", 3: "bgr", 4: "bgra"}[channel_count]
    if channel_count == 3 and dtype == "uint8":
        return IMAGE_PIXEL_FORMAT_BGR24
    if channel_count == 1 and dtype == "uint8":
        return IMAGE_PIXEL_FORMAT_GRAY8
    return f"{prefix}{depth}"


def _validate_registry_matrix_payload(
    entry: ExecutionImageEntry,
    payload: dict[str, object],
) -> None:
    """防止 image_handle 与可见 dtype/shape 元数据被不一致地组合。"""

    metadata = normalize_image_payload_metadata(payload)
    expected = {
        "shape": list(entry.shape),
        "dtype": entry.dtype,
        "layout": entry.layout,
        "pixel_format": entry.pixel_format,
    }
    actual = {
        "shape": list(metadata.shape),
        "dtype": metadata.dtype,
        "layout": metadata.layout,
        "pixel_format": metadata.pixel_format,
    }
    if expected != actual:
        raise InvalidRequestError(
            "memory image-ref 元数据与 execution image registry 不一致",
            details={"expected": expected, "actual": actual},
        )


def _apply_registry_matrix_decode_flags(
    *,
    cv2_module: Any,
    matrix: Any,
    imdecode_flags: int | None,
) -> Any:
    """对 registry matrix 应用与 OpenCV decode 一致的通道选择。"""

    if imdecode_flags is None or imdecode_flags == getattr(
        cv2_module,
        "IMREAD_UNCHANGED",
        -1,
    ):
        return matrix
    channel_count = 1 if len(matrix.shape) == 2 else int(matrix.shape[2])
    if imdecode_flags == getattr(cv2_module, "IMREAD_GRAYSCALE", 0):
        if channel_count == 1:
            return matrix
        conversion = (
            cv2_module.COLOR_BGRA2GRAY
            if channel_count == 4
            else cv2_module.COLOR_BGR2GRAY
        )
        return cv2_module.cvtColor(matrix, conversion)
    if imdecode_flags == getattr(cv2_module, "IMREAD_COLOR", 1):
        if channel_count == 1:
            return cv2_module.cvtColor(matrix, cv2_module.COLOR_GRAY2BGR)
        if channel_count == 4:
            return cv2_module.cvtColor(matrix, cv2_module.COLOR_BGRA2BGR)
        return matrix
    return apply_raw_decode_flags(
        cv2_module=cv2_module,
        matrix=matrix,
        imdecode_flags=imdecode_flags,
    )


def _read_payload_dimensions(
    payload: dict[str, object],
    *,
    fallback: tuple[int | None, int | None] = (None, None),
) -> tuple[int | None, int | None]:
    """读取图片 payload 尺寸，缺失时使用 fallback。"""

    fallback_width, fallback_height = fallback
    width = _normalize_optional_dimension(payload.get("width"))
    height = _normalize_optional_dimension(payload.get("height"))
    return (
        width if width is not None else fallback_width,
        height if height is not None else fallback_height,
    )


def _is_high_resolution_preview_image(width: int | None, height: int | None) -> bool:
    """判断 Preview 缩略展示是否需要单独 display 图。"""

    if width is None or height is None:
        return False
    pixel_count = int(width) * int(height)
    long_edge = max(int(width), int(height))
    return (
        pixel_count > PREVIEW_DISPLAY_HIGH_RESOLUTION_PIXELS
        or long_edge > PREVIEW_DISPLAY_HIGH_RESOLUTION_LONG_EDGE
    )


def infer_file_extension_from_media_type(media_type: str) -> str:
    """根据媒体类型推断文件扩展名。

    参数：
    - media_type：图片媒体类型。

    返回：
    - str：推断后的扩展名；未知时返回 .png。
    """

    guessed_extension = (
        mimetypes.guess_extension(media_type.strip())
        if isinstance(media_type, str)
        else None
    )
    if isinstance(guessed_extension, str) and guessed_extension:
        return guessed_extension
    return ".png"


def _normalize_response_transport_mode(value: object) -> str:
    """规范化图片响应传输方式。"""

    normalized_value = (
        value.strip()
        if isinstance(value, str)
        else RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64
    )
    if normalized_value not in {
        RESPONSE_IMAGE_TRANSPORT_INLINE_BASE64,
        RESPONSE_IMAGE_TRANSPORT_STORAGE_REF,
    }:
        raise InvalidRequestError(
            "response_transport_mode 仅支持 inline-base64 或 storage-ref",
            details={"response_transport_mode": value},
        )
    return normalized_value


def _build_default_target_object_key(
    request: WorkflowNodeExecutionRequest,
    *,
    normalized_source_payload: dict[str, object],
    variant_name: str,
    output_extension: str | None = None,
) -> str:
    """按来源模式生成默认目标 object key。"""

    source_object_key = _normalize_optional_text(
        normalized_source_payload.get("object_key")
    )
    if source_object_key is not None:
        return build_runtime_image_object_key(
            request,
            source_object_key=source_object_key,
            variant_name=variant_name,
            output_extension=output_extension,
        )

    workflow_run_id = str(
        request.execution_metadata.get("workflow_run_id") or "default-run"
    )
    normalized_variant_name = variant_name.strip().replace(" ", "-") or "output"
    if output_extension is not None:
        target_extension = output_extension
    elif _is_raw_image_payload(normalized_source_payload):
        target_extension = ".jpg"
    else:
        target_extension = infer_file_extension_from_media_type(
            str(normalized_source_payload.get("media_type") or "image/png")
        )
    return f"workflows/runtime/{workflow_run_id}/{request.node_id}/{normalized_variant_name}{target_extension}"


def _register_temporary_runtime_object_cleanup(
    request: WorkflowNodeExecutionRequest,
    *,
    object_key: str,
    was_generated: bool,
) -> None:
    """为自动生成的 runtime object key 登记执行结束后的临时清理。"""

    if not was_generated:
        return
    normalized_object_key = _normalize_optional_text(object_key)
    if normalized_object_key is None:
        return
    if not _is_temporary_runtime_object_key(request, object_key=normalized_object_key):
        return
    register_dataset_storage_object_cleanup(
        request.execution_metadata,
        object_key=normalized_object_key,
    )


def _is_temporary_runtime_object_key(
    request: WorkflowNodeExecutionRequest,
    *,
    object_key: str,
) -> bool:
    """判断 object key 是否位于当前 workflow run 的临时 runtime 目录下。"""

    workflow_run_id = str(
        request.execution_metadata.get("workflow_run_id") or "default-run"
    )
    return object_key.startswith(f"workflows/runtime/{workflow_run_id}/")


def _normalize_optional_dimension(value: object) -> int | None:
    """规范化可选图片尺寸字段。"""

    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        normalized_value = int(value)
        return normalized_value if normalized_value >= 0 else None
    return None


def _normalize_optional_text(value: object) -> str | None:
    """规范化可选文本字段。"""

    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _normalize_local_image_path(value: object) -> str:
    """规范化当前主机的图片绝对路径。"""

    if not isinstance(value, str) or not value.strip():
        raise InvalidRequestError("local-path image-ref payload 缺少有效 local_path")
    local_path = Path(value.strip())
    if not local_path.is_absolute():
        raise InvalidRequestError(
            "local-path image-ref payload 要求 local_path 是当前系统绝对路径",
            details={"local_path": value},
        )
    try:
        return str(local_path.resolve(strict=False))
    except OSError as error:
        raise InvalidRequestError(
            "local-path image-ref payload 的 local_path 无法解析",
            details={"local_path": value},
        ) from error


def _require_local_image_file(local_path: str, *, node_id: str) -> Path:
    """解析并校验 local-path 图片文件。"""

    source_path = Path(_normalize_local_image_path(local_path))
    if not source_path.is_file():
        raise InvalidRequestError(
            "本地图片文件不存在",
            details={"node_id": node_id, "local_path": str(source_path)},
        )
    return source_path
