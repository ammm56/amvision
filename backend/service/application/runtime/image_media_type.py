"""推理图片的轻量 MIME 类型解析。"""

from __future__ import annotations

import mimetypes
from pathlib import PurePath


_IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
}


def guess_image_media_type(source_name: str) -> str:
    """按文件名返回图片类型；未知扩展名保留系统查询及二进制回退。

    参数：
    - source_name：已解析的输入文件路径或对象存储名称，不用于校验图片内容。
    """

    # 常见图片使用固定标准类型，避免首请求扫描系统 MIME 文件或 Windows 注册表。
    known = _IMAGE_MEDIA_TYPES.get(PurePath(source_name).suffix.lower())
    if known is not None:
        return known
    return mimetypes.guess_type(source_name)[0] or "application/octet-stream"
