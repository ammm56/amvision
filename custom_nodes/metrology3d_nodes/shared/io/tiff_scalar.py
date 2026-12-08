"""tifffile 结构解析与 imagecodecs 解码的严格适配，不接受缺段填充。"""

from dataclasses import dataclass
from math import ceil, prod

import imagecodecs
import numpy as np
import tifffile

from backend.service.application.errors import InvalidRequestError


@dataclass(frozen=True)
class TiffSegment:
    """解析器给出的原始段地址和二维位置；shape 包含合法 tile 边缘填充。"""

    offset: int
    byte_count: int
    row: int
    column: int
    shape: tuple[int, int]


@dataclass(frozen=True)
class TiffLayout:
    """脱离解析器生命周期的只读标量布局，不携带流或物理标定。"""

    shape: tuple[int, int]
    dtype: np.dtype
    byte_order: str
    compression: int
    predictor: int
    fill_order: int
    tiled: bool
    segments: tuple[TiffSegment, ...]

    @property
    def working_bytes(self):
        """输入段、解压段、字节序及 predictor 副本的保守峰值，不含完整输出。"""
        return max(
            2 * s.byte_count + 4 * prod(s.shape) * self.dtype.itemsize + 1
            for s in self.segments
        )


def inspect_tiff(reader, *, cancel):
    """只经限额 reader 读取元数据，完整矩阵在解码时验证，不猜标定。"""
    try:
        with tifffile.TiffFile(reader) as image:
            if len(image.pages) != 1:
                raise InvalidRequestError("TIFF 必须是单页标量文件")
            # 原解析器可能忽略失效的后页；复用其链尾位置与字段读取确认真正终止。
            end = image.pages.next_page_offset
            if end is None:
                raise InvalidRequestError("TIFF 页链缺少结束标记")
            image.filehandle.seek(end)
            next_page = image.filehandle.read_record(
                [("offset", f"{image.byteorder}u{image.tiff.offsetsize}")]
            )
            if int(next_page["offset"]) != 0:
                raise InvalidRequestError("TIFF 页链损坏或包含未完成的后页")
            page = image.pages[0]
            dtype = page.dtype
            if (
                dtype is None
                or dtype.name not in ("uint8", "uint16", "int16", "int32", "float32")
                or page.bitspersample != dtype.itemsize * 8
                or page.samplesperpixel != 1
                or page.photometric != 1
                or page.tags.valueof(274, 1) != 1
                or 338 in page.tags
                or 330 in page.tags
                or page.imagedepth != 1
                or page.planarconfig != 1
                or page.fillorder not in (1, 2)
                or page.compression not in (1, 5, 8, 32946, 32773)
                or page.predictor not in (1, 2, 3)
                or (page.predictor == 2 and dtype.kind not in "iu")
                or (page.predictor == 3 and dtype.kind != "f")
            ):
                raise InvalidRequestError("TIFF 类型、方向、通道或无损编码不受支持")
            shape = (page.imagelength, page.imagewidth)
            if min(shape) <= 0 or tuple(page.shape) != shape:
                raise InvalidRequestError("TIFF 必须是非空二维标量页")
            if page.is_tiled:
                if page.tiledepth != 1 or min(page.tilelength, page.tilewidth) <= 0:
                    raise InvalidRequestError("TIFF tile 布局无效")
                count = ceil(shape[0] / page.tilelength) * ceil(
                    shape[1] / page.tilewidth
                )
            else:
                if page.rowsperstrip <= 0:
                    raise InvalidRequestError("TIFF strip 布局无效")
                count = ceil(shape[0] / page.rowsperstrip)
            offsets, lengths = page.dataoffsets, page.databytecounts
            if len(offsets) != count or len(lengths) != count:
                raise InvalidRequestError("TIFF 像素块数量与尺寸不一致")
            segments = []
            for i, (offset, length) in enumerate(zip(offsets, lengths, strict=True)):
                cancel()
                if offset < 8 or length <= 0 or offset + length > reader.length:
                    raise InvalidRequestError("TIFF 像素块缺失或截断")
                # 只向原解码器查询段位置；数据解码另做严格长度检查，避开静默裁切。
                _, indices, segment_shape = page.decode(None, i)
                segment = TiffSegment(
                    offset,
                    length,
                    indices[2],
                    indices[3],
                    (segment_shape[1], segment_shape[2]),
                )
                if (
                    page.compression == 1
                    and length != prod(segment.shape) * dtype.itemsize
                ):
                    raise InvalidRequestError("TIFF 未压缩像素块记录长度不完整")
                segments.append(segment)
            ordered = sorted(segments, key=lambda s: s.offset)
            if any(
                a.offset + a.byte_count > b.offset for a, b in zip(ordered, ordered[1:])
            ):
                raise InvalidRequestError("TIFF 像素块地址重叠")
            # 元数据位置全部取自解析器；像素不能借用目录/标签字节冒充实测记录。
            metadata = [
                (0, 16 if image.is_bigtiff else 8),
                (page.offset, end + image.tiff.offsetsize),
            ]
            metadata.extend(
                (tag.valueoffset, tag.valueoffset + tag.valuebytecount)
                for tag in page.tags.values()
            )
            merged = []
            for first, last in sorted(metadata):
                if first < 0 or last > reader.length:
                    raise InvalidRequestError("TIFF 标签数据缺失或截断")
                if merged and first <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(last, merged[-1][1]))
                else:
                    merged.append((first, last))
            index = 0
            for segment in ordered:
                while index < len(merged) and merged[index][1] <= segment.offset:
                    index += 1
                if (
                    index < len(merged)
                    and merged[index][0] < segment.offset + segment.byte_count
                ):
                    raise InvalidRequestError("TIFF 像素块与元数据地址重叠")
            return TiffLayout(
                shape,
                dtype.newbyteorder(image.byteorder),
                image.byteorder,
                int(page.compression),
                int(page.predictor),
                int(page.fillorder),
                page.is_tiled,
                tuple(segments),
            )
    except (InvalidRequestError, InterruptedError):
        raise
    except (
        ValueError,
        OSError,
        EOFError,
        KeyError,
        IndexError,
        OverflowError,
    ) as error:
        raise InvalidRequestError("TIFF 头部或像素块布局损坏") from error


def decode_segment(stream, layout, segment, *, cancel):
    """复用成熟 codec，一次解压后验证精确长度，再执行原 predictor。"""
    cancel()
    expected = prod(segment.shape) * layout.dtype.itemsize
    details = {
        "stage": "tiff_decode",
        "offset": segment.offset,
        "row": segment.row,
        "column": segment.column,
        "encoded_bytes": segment.byte_count,
        "expected_decoded_bytes": expected,
    }
    stream.seek(segment.offset)
    encoded = stream.read(segment.byte_count)
    if len(encoded) != segment.byte_count:
        raise InvalidRequestError("TIFF 正文像素块截断", details=details)
    try:
        if layout.fill_order == 2:
            encoded = imagecodecs.bitorder_decode(encoded)
        if layout.compression == 1:
            decoded = encoded
        else:
            decoder = {
                5: imagecodecs.lzw_decode,
                8: imagecodecs.zlib_decode,
                32946: imagecodecs.zlib_decode,
                32773: imagecodecs.packbits_decode,
            }[layout.compression]
            # 多留一个字节可发现超长记录；更大的膨胀必须由有界输出拒绝。
            decoded = decoder(encoded, out=expected + 1)
        if len(decoded) != expected:
            raise InvalidRequestError(
                "TIFF 正文解码长度与像素块声明不一致",
                details={**details, "actual_decoded_bytes": len(decoded)},
            )
        values = np.frombuffer(decoded, dtype=layout.dtype).reshape(segment.shape)
        if layout.predictor == 2:
            values = imagecodecs.delta_decode(values, axis=1)
        elif layout.predictor == 3:
            values = imagecodecs.floatpred_decode(values, axis=1)
        cancel()
        return values
    except (InvalidRequestError, InterruptedError):
        raise
    except (ValueError, RuntimeError, OSError, OverflowError) as error:
        raise InvalidRequestError("TIFF 正文损坏或解码失败", details=details) from error


def decode_tiff(stream, layout, *, cancel):
    """在调用方已预留容量内组装标量网格；不分配 XYZ 或修改原始精度。"""
    result = np.empty(layout.shape, dtype=layout.dtype.newbyteorder("<"))
    for segment in layout.segments:
        values = decode_segment(stream, layout, segment, cancel=cancel)
        height = min(segment.shape[0], layout.shape[0] - segment.row)
        width = min(segment.shape[1], layout.shape[1] - segment.column)
        result[
            segment.row : segment.row + height, segment.column : segment.column + width
        ] = values[:height, :width]
        values = None
    return result
