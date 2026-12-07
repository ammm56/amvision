"""图片类型解析避免冷请求系统扫描，同时保留未知类型兼容路径。"""

import json
import subprocess
import sys

import pytest

from backend.service.application.runtime.image_media_type import guess_image_media_type


def test_known_image_types_do_not_initialize_system_mime_database() -> None:
    """新进程中常见图片查询不初始化系统数据库，大小写与多重文件名正常。"""

    script = """
import json
import mimetypes
from backend.service.application.runtime.image_media_type import guess_image_media_type
assert not mimetypes.inited
names = ['input.PNG', 'input.jpg', 'input.JPEG', 'a.b.bmp', 'image.gif',
         'image.tif', 'image.TIFF', 'folder/image.webp']
print(json.dumps([guess_image_media_type(name) for name in names]))
assert not mimetypes.inited
"""
    result = subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    )
    assert json.loads(result.stdout) == [
        "image/png", "image/jpeg", "image/jpeg", "image/bmp",
        "image/gif", "image/tiff", "image/tiff", "image/webp",
    ]


@pytest.mark.parametrize("name", ["custom.asset", "image.png.gz", "no-extension", ""])
def test_other_names_preserve_system_lookup(monkeypatch, name: str) -> None:
    """未知与压缩文件仍使用原查询，未猜出类型时保持二进制类型。"""

    calls = []

    def lookup(value: str):
        """记录查询参数并模拟现场注册类型。"""
        calls.append(value)
        return "image/vendor", None

    monkeypatch.setattr("mimetypes.guess_type", lookup)
    assert guess_image_media_type(name) == "image/vendor"
    assert calls == [name]
    monkeypatch.setattr("mimetypes.guess_type", lambda _: (None, None))
    assert guess_image_media_type(name) == "application/octet-stream"
