"""工作流执行与实例事件共用的 JSONL 尾部读写。"""

from collections.abc import Iterator
from pathlib import Path


def reverse_event_lines(path: Path) -> Iterator[bytes]:
    """从末尾逐行读取，保留损坏行供停机核对识别证据缺口。"""
    if not path.is_file():
        return
    with path.open("rb") as stream:
        position = stream.seek(0, 2)
        if not position:
            return
        suffix = b""
        first_chunk = True
        while position:
            size = min(8192, position)
            position -= size
            stream.seek(position)
            lines = (stream.read(size) + suffix).split(b"\n")
            suffix = lines[0]
            if first_chunk and len(lines) > 1 and not lines[-1]:
                lines.pop()
            first_chunk = False
            yield from reversed(lines[1:])
        yield suffix


def ensure_jsonl_append_boundary(events_path: Path) -> None:
    """为异常退出留下的 JSONL 半行补换行，确保后续事件保持独立。"""

    if not events_path.is_file() or events_path.stat().st_size == 0:
        return
    with events_path.open("rb+") as event_stream:
        event_stream.seek(-1, 2)
        if event_stream.read(1) != b"\n":
            event_stream.seek(0, 2)
            event_stream.write(b"\n")
