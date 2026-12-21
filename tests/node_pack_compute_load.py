"""仅在本机短测中生成可计量、限时、与业务隔离的固定计算负载。"""

import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from zlib import crc32


def _load(threads):
    """threads 个计算线程只校验各自的 256 KiB 数据，控制管道关闭或超时即退出。"""
    stop = Event()

    def compute():
        """分批执行固定工作量，保留正常系统调度，不调整优先级或亲和性。"""
        data = bytes(256 * 1024)
        limit = monotonic() + 180
        while not stop.is_set() and monotonic() < limit:
            crc32(data)

    def watch():
        """父进程异常退出时管道自动关闭。"""
        sys.stdin.buffer.read(1)
        stop.set()

    Thread(target=watch, daemon=True).start()
    jobs = [Thread(target=compute) for _ in range(threads)]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join()


@contextmanager
def compute_load(threads):
    """只管理当前测量自己创建的一个子进程，退出时确认它未提前结束。"""
    import psutil

    if not 1 <= threads <= 4:
        raise ValueError("附加负载线程数超限")
    with subprocess.Popen(
        [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), str(threads)],
        stdin=subprocess.PIPE,
    ) as child:
        try:
            yield psutil.Process(child.pid)
            if child.poll() is not None:
                raise RuntimeError("附加计算进程提前退出")
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
        if child.returncode:
            raise RuntimeError("附加计算进程未正常退出")


if __name__ == "__main__":
    n = int(sys.argv[1])
    if not 1 <= n <= 4:
        raise ValueError("附加负载线程数超限")
    _load(n)
