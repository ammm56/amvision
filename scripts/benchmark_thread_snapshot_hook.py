"""仅由诊断夹具导入的线程名称与栈位置探针，不复制到生产源码。"""

import json
import os
from pathlib import Path
import sys
import threading
import time


def _sample_threads() -> None:
    """每五秒记录 Python 线程位置；不读取局部变量、参数或业务数据。"""
    root = Path(__file__).resolve().parents[2]
    if "performance" not in root.parts or ".tmp" not in root.parts:
        return
    destination = root / "thread-diagnostics"
    destination.mkdir(exist_ok=True)
    while True:
        time.sleep(5)
        frames = sys._current_frames()
        rows = []
        for thread in threading.enumerate():
            frame = frames.get(thread.ident)
            stack = []
            while frame is not None and len(stack) < 8:
                stack.append({"file": frame.f_code.co_filename, "line": frame.f_lineno, "function": frame.f_code.co_name})
                frame = frame.f_back
            rows.append({"native_id": thread.native_id, "name": thread.name, "stack": stack})
        del frames
        path = destination / f"{os.getpid()}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        temporary.replace(path)


threading.Thread(target=_sample_threads, name="benchmark-thread-snapshot", daemon=True).start()
