"""成熟 NumPy/Pillow/TIFF 解析器的严格标量入口；不解析自定义文件语法。"""

from contextlib import contextmanager
from dataclasses import dataclass
from io import UnsupportedOperation
from math import prod
import warnings

import numpy as np
from PIL import Image

from backend.contracts.workflows.point_cloud import MAX_POINT_CLOUD_INPUT_BYTES
from backend.service.application.errors import InvalidRequestError
from backend.service.application.runtime.exception_cleanup import (
    release_exception_frames,
)
from custom_nodes.metrology3d_nodes.shared.io.tiff_scalar import (
    TiffLayout,
    decode_tiff,
    inspect_tiff,
)


class _HeaderReader:
    """限制成熟解析器的头部读取总量，不替代解析器，原流由快照所有者关闭。"""

    def __init__(self, stream, limit, cancel):
        self.stream, self.limit, self.cancel = stream, limit, cancel
        self.used = 0
        position = stream.tell()
        stream.seek(0, 2)
        self.length = stream.tell()
        stream.seek(position)

    def read(self, size=-1):
        """按实际可读长度计费；原生解码器常按大块读取到文件末尾。"""
        self.cancel()
        remaining = max(0, self.length - self.stream.tell())
        size = remaining if size < 0 else min(size, remaining)
        if size > self.limit - self.used:
            raise InvalidRequestError("标量文件头部超过显式预算")
        data = self.stream.read(size)
        self.used += len(data)
        return data

    def seek(self, offset, whence=0):
        """只读定位复用原快照，不能扩大允许的头部读取量。"""
        return self.stream.seek(offset, whence)

    def tell(self):
        """提供当前偏移给原生格式读取器。"""
        return self.stream.tell()

    def close(self):
        """解析器关闭包装器不关闭调用方的不可变快照。"""

    def fileno(self):
        """禁止 NumPy 从底层 fd 绕过头部读取限额，使用解析器的流读取路径。"""
        raise UnsupportedOperation("bounded stream has no direct file descriptor")

    def readinto(self, buffer):
        """原生记录读取仍经过同一累计限额，不暴露底层流。"""
        target = memoryview(buffer).cast("B")
        data = self.read(len(target))
        target[: len(data)] = data
        return len(data)


@dataclass(frozen=True)
class RasterFileInfo:
    """预检结果，实际解码必须再次核对尺寸和类型。"""

    format: str
    shape: tuple[int, int]
    dtype: np.dtype
    content_length: int
    tiff: TiffLayout | None = None


def inspect_raster(stream, file_format, spec, policy, cancel):
    """分配前验证格式、大小、完整结构与声明，不按扩展名猜标定。"""
    cancel()
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    if not 0 < size <= MAX_POINT_CLOUD_INPUT_BYTES:
        raise InvalidRequestError("标量文件为空或超过 1 GB")
    reader = _HeaderReader(stream, policy.max_header_bytes, cancel)
    try:
        if file_format == "npy":
            version = np.lib.format.read_magic(reader)
            if version not in ((1, 0), (2, 0)):
                raise InvalidRequestError("NPY 标量入口仅支持 1.0/2.0 数值格式")
            header = (
                np.lib.format.read_array_header_1_0
                if version == (1, 0)
                else np.lib.format.read_array_header_2_0
            )
            shape, _, dtype = header(reader, max_header_size=policy.max_header_bytes)
            if (
                dtype.hasobject
                or dtype.fields
                or dtype.subdtype
                or dtype.name
                not in {
                    "uint8",
                    "uint16",
                    "int16",
                    "uint32",
                    "int32",
                    "float32",
                    "float64",
                }
                or (spec is not None and dtype.name != spec.dtype)
            ):
                raise InvalidRequestError("NPY 必须为声明类型的无对象单标量数组")
            if (
                len(shape) != 2
                or any(n <= 0 for n in shape)
                or (spec is not None and tuple(shape) != (spec.height, spec.width))
                or stream.tell() + prod(shape) * dtype.itemsize != size
            ):
                raise InvalidRequestError("NPY 尺寸、记录长度或尾部与声明不一致")
        elif file_format == "tiff":
            layout = inspect_tiff(reader, cancel=cancel)
            if spec is not None and (
                layout.shape != (spec.height, spec.width)
                or layout.dtype.name != spec.dtype
            ):
                raise InvalidRequestError("TIFF 尺寸或类型与声明不一致")
            return RasterFileInfo("tiff", layout.shape, layout.dtype, size, layout)
        elif file_format == "png":
            with warnings.catch_warnings():
                warnings.simplefilter("error", UserWarning)
                im = Image.open(reader, formats=[file_format.upper()])
                try:
                    if (
                        im.format.lower() != file_format
                        or (spec is not None and im.size != (spec.width, spec.height))
                        or getattr(im, "n_frames", 1) != 1
                    ):
                        raise InvalidRequestError("标量图片格式、尺寸或帧数不符合声明")
                    allowed = {"L": "uint8", "I;16": "uint16", "I;16B": "uint16"}
                    dtype = np.dtype(allowed.get(im.mode, "object"))
                    shape = (im.height, im.width)
                finally:
                    im.close()
            if dtype.hasobject or (spec is not None and dtype.name != spec.dtype):
                raise InvalidRequestError(
                    "标量图片类型不受支持或与声明不一致，不自动降精度"
                )
        else:
            raise InvalidRequestError("未知标量文件格式")
        return RasterFileInfo(file_format, tuple(shape), dtype, size)
    except (InvalidRequestError, InterruptedError):
        raise
    except (
        OSError,
        ValueError,
        EOFError,
        SyntaxError,
        Image.DecompressionBombError,
        UserWarning,
    ) as error:
        raise InvalidRequestError(
            "标量文件头部损坏或不是受支持的单通道数值格式"
        ) from error
    finally:
        stream.seek(0)


@contextmanager
def borrow_raster_file(stream, file_format, spec, *, policy, budget, cancel):
    """一次解码、一次借用，结束先解除数组再归还容量；禁止 pickle 和显示转换。"""
    info = inspect_raster(stream, file_format, spec, policy, cancel)
    decoded = prod(info.shape) * info.dtype.itemsize
    if decoded > policy.max_decoded_bytes:
        raise InvalidRequestError("标量数组超过解码预算")
    if info.tiff is not None:
        if info.tiff.working_bytes > policy.max_working_bytes:
            raise InvalidRequestError("TIFF 最大解码段超过工作预算")
        reserve_bytes = decoded + info.tiff.working_bytes
    else:
        reserve_bytes = (
            decoded * 2
            if file_format == "npy"
            else prod(info.shape) * max(4, info.dtype.itemsize) * 4
            + info.content_length
        )
    reservation = budget.reserve(reserve_bytes)
    data = image = None
    try:
        cancel()
        if file_format == "npy":
            data = np.lib.format.read_array(
                stream, allow_pickle=False, max_header_size=policy.max_header_bytes
            )
        elif info.tiff is not None:
            data = decode_tiff(stream, info.tiff, cancel=cancel)
        else:
            if file_format == "png":
                reader = _HeaderReader(
                    stream,
                    max(policy.max_header_bytes, info.content_length * 2),
                    cancel,
                )
                with Image.open(reader, formats=["PNG"]) as image:
                    image.verify()
                stream.seek(0)
            reader = _HeaderReader(
                stream, info.content_length * 4 + policy.max_header_bytes, cancel
            )
            with warnings.catch_warnings():
                warnings.simplefilter("error", UserWarning)
                with Image.open(reader, formats=[file_format.upper()]) as image:
                    image.load()
                    data = np.array(image)
            image = None
        cancel()
        if data is None or data.shape != info.shape:
            raise InvalidRequestError("解码器返回的标量尺寸或精度与预检不一致")
        if data.dtype.name != info.dtype.name:
            raise InvalidRequestError("解码器返回的标量精度与预检不一致")
        data = np.ascontiguousarray(data, dtype=info.dtype.newbyteorder("<"))
        data.setflags(write=False)
        reservation.shrink(decoded)
    except (InvalidRequestError, InterruptedError) as error:
        data = image = None
        release_exception_frames(error)
        reservation.close()
        raise
    except (OSError, ValueError, EOFError, SyntaxError, UserWarning) as error:
        release_exception_frames(error)
        data = image = None
        reservation.close()
        raise InvalidRequestError("标量文件正文损坏或解码失败") from error
    except BaseException as error:
        data = image = None
        release_exception_frames(error)
        reservation.close()
        raise
    try:
        yield data
    except BaseException as error:
        release_exception_frames(error)
        raise
    finally:
        data = image = None
        reservation.close()
