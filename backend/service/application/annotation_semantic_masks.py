"""验证、读取和归档语义分割样本的单通道索引掩膜。"""

from gzip import compress
from hashlib import sha256
from io import BytesIO
from zlib import decompressobj, error as ZlibError

import numpy as np
from PIL import Image

from backend.contracts.annotations import (
    Draft,
    SEMANTIC_BACKGROUND,
    SEMANTIC_IGNORE,
    SEMANTIC_MAX_EDGE,
    SEMANTIC_MAX_PIXELS,
    SemanticMask,
)
from backend.service.application.errors import InvalidRequestError, ResourceNotFoundError


MASK_MAX_BYTES = SEMANTIC_MAX_PIXELS * 2 + 65536


def require_mask_size(width: int, height: int) -> None:
    """验证浏览器编辑和解包可支持的原图上限。"""
    if (
        not 1 <= width <= SEMANTIC_MAX_EDGE
        or not 1 <= height <= SEMANTIC_MAX_EDGE
        or width * height > SEMANTIC_MAX_PIXELS
    ):
        raise InvalidRequestError("语义掩膜要求原图最多 16,777,216 像素，单边最多 16,384 像素")


def inspect_mask(content: bytes, width: int, height: int) -> tuple[SemanticMask, bytes]:
    """有界解压 GZIP，读取行优先的小端 uint16 索引和实际类别。"""
    require_mask_size(width, height)
    size = width * height * 2
    if len(content) > min(MASK_MAX_BYTES, size + 65536):
        raise InvalidRequestError("压缩掩膜大小超出限制")
    decoder = decompressobj(wbits=31)
    try:
        raw = decoder.decompress(content, size + 1)
    except ZlibError as exc:
        raise InvalidRequestError("语义掩膜不是有效的 GZIP 文件") from exc
    if len(raw) != size or not decoder.eof or decoder.unused_data:
        raise InvalidRequestError("语义掩膜数据与原图尺寸不符或有多余数据")
    pixels = np.frombuffer(raw, dtype="<u2")
    counts = np.zeros(65536, dtype=np.int64)
    chunk_size = 1024 * 1024
    for offset in range(0, len(pixels), chunk_size):
        counts += np.bincount(pixels[offset:offset + chunk_size], minlength=65536)
    category_ids = [int(index) - 1 for index in np.flatnonzero(counts[1:SEMANTIC_IGNORE]) + 1]
    if len(category_ids) > 1000:
        raise InvalidRequestError("语义掩膜包含过多类别索引")
    return SemanticMask(
        sha256=sha256(raw).hexdigest(), width=width, height=height,
        category_ids=category_ids, valid_pixels=width * height - int(counts[SEMANTIC_IGNORE]),
    ), raw


def mask_key(sample: dict, mask_digest: str) -> str:
    """将摘要限定在当前样本的受管图片快照空间。"""
    return f"{sample['image_key']}.semantic-masks/{mask_digest}.gz"


def read_mask(storage, sample: dict, mask_digest: str) -> bytes:
    """读取已保存或被版本引用的同样本资产。"""
    path = storage.resolve(mask_key(sample, mask_digest))
    try:
        with path.open("rb") as stream:
            return stream.read(MASK_MAX_BYTES + 1)
    except FileNotFoundError as exc:
        raise ResourceNotFoundError("语义掩膜不可用") from exc


def checked_mask(storage, sample: dict, mask: SemanticMask) -> bytes:
    """重新验证待物化的掩膜与持久化摘要和索引统计一致。"""
    content = read_mask(storage, sample, mask.sha256)
    actual, raw = inspect_mask(content, sample["width"], sample["height"])
    if actual != mask:
        raise InvalidRequestError("语义掩膜与记录的内容不一致")
    return raw


def copy_source_mask(storage, sample: dict, image_path, metadata: dict) -> None:
    """从数据集的受管索引 PNG 独立复制原始像素到来源快照。"""
    from backend.service.application.datasets.imports.formats.sample_media import asset_path

    media = metadata.get("sample_media", {})
    if "mask" not in media.get("assets", ()):
        return
    mask_meta = media.get("semantic_mask", {})
    width, height = sample["width"], sample["height"]
    if mask_meta.get("encoding") != "uint16-png-v1":
        raise InvalidRequestError("来源语义掩膜索引格式不受支持")
    try:
        with Image.open(asset_path(image_path, "mask")) as image:
            if image.format != "PNG" or image.mode != "I;16" or image.size != (width, height):
                raise InvalidRequestError("来源语义掩膜须为与原图同尺寸的 16 位索引 PNG")
            raw = np.asarray(image, dtype="<u2").tobytes()
    except OSError as exc:
        raise InvalidRequestError("来源语义掩膜不可用") from exc
    content = compress(raw, compresslevel=1, mtime=0)
    mask, _ = inspect_mask(content, width, height)
    if mask_meta.get("sha256") != mask.sha256:
        raise InvalidRequestError("来源语义掩膜与记录的摘要不一致")
    if mask_meta.get("background") != SEMANTIC_BACKGROUND or mask_meta.get("ignore") != SEMANTIC_IGNORE:
        raise InvalidRequestError("来源语义掩膜背景或 ignore 索引无效")
    if mask_meta.get("categories") != index_mapping(mask):
        raise InvalidRequestError("来源语义掩膜类别索引与实际像素不一致")
    storage.write_bytes_if_absent(mask_key(sample, mask.sha256), content)
    sample["source"]["semantic_mask"] = mask.model_dump(mode="json")


def index_mapping(mask: SemanticMask) -> list[dict[str, int]]:
    """由稳定类别编号生成该掩膜使用的像素索引。"""
    return [{"index": cid + 1, "category_id": cid} for cid in mask.category_ids]


def dataset_mask_metadata(draft: Draft) -> dict:
    """登记原图附属索引 PNG 及其像素语义。"""
    mask = draft.semantic_mask
    if mask is None:
        return {}
    return {"sample_media": {
        "kind": "semantic-segmentation", "assets": ["mask"],
        "semantic_mask": {
            "encoding": "uint16-png-v1", "sha256": mask.sha256,
            "background": SEMANTIC_BACKGROUND, "ignore": SEMANTIC_IGNORE,
            "categories": index_mapping(mask),
        },
    }}


def write_dataset_mask(storage, sample: dict, mask: SemanticMask, target_key: str) -> None:
    """将已冻结掩膜写成数据集独立持有的 16 位 PNG。"""
    raw = checked_mask(storage, sample, mask)
    buffer = BytesIO()
    Image.frombytes("I;16", (mask.width, mask.height), raw).save(buffer, format="PNG")
    storage.write_bytes(target_key + ".asset-mask", buffer.getvalue())
