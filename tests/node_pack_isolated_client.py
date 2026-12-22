"""四路 mmap 压测的独立 Python 调用端，管道只在窗口边界传递计划和结果。"""

import multiprocessing
from contextlib import ExitStack, contextmanager
from traceback import format_exc

import psutil

from tests.node_pack_camera_mmap import TIMEOUT_SECONDS, _open_driver, _phase, camera


def _serve(pipe, buffers, settings, routes, size, checksum, prefer_client=False,
           field_cadence=False):
    """在本进程打开各路映射，按指定尺寸和校验函数执行整窗调用，父端断开即关闭。"""
    with pipe:
        try:
            with ExitStack() as stack:
                drivers = {
                    serial: _open_driver(stack, buffers, settings, source, generation)
                    for serial, (source, generation) in routes.items()
                }
                pipe.send(("ready", None))
                while True:
                    try:
                        count = pipe.recv()
                    except EOFError:
                        return
                    samples = {}
                    phase = _phase(
                        drivers, size, count, samples, checksum, prefer_client=prefer_client,
                        field_cadence=field_cadence,
                    )
                    pipe.send(("result", (phase, samples)))
        except Exception:  # noqa: BLE001 - 进程边界上报启动或整窗失败，单拍错误仍由 _drive 统计。
            pipe.send(("error", format_exc()))


def _receive(pipe, expected, timeout):
    """在 timeout 秒内接收指定阶段的应答，异常退出不补发。"""
    if not pipe.poll(timeout):
        raise TimeoutError(f"独立调用端等待 {expected} 超时")
    try:
        kind, value = pipe.recv()
    except EOFError as exc:
        raise RuntimeError("独立调用端提前退出") from exc
    if kind != expected:
        raise RuntimeError(f"独立调用端异常 {kind} {value}")
    return value


@contextmanager
def start_client(buffers, settings, routes, size, checksum, prefer_client=False, *,
                 field_cadence=False):
    """按映射、Broker 配置、路由、尺寸、CRC、优先级和固定相位启动独立调用端。"""
    ctx = multiprocessing.get_context("spawn")
    parent, remote = ctx.Pipe()
    with parent, remote:
        child = ctx.Process(
            target=_serve, args=(remote, buffers, settings, routes, size, checksum, prefer_client),
            kwargs={"field_cadence": field_cadence},
            name="camera-mmap-client",
        )
        child.start()
        try:
            remote.close()
            _receive(parent, "ready", TIMEOUT_SECONDS)

            def run_phase(count, records):
                """一次下发 count 拍，等待最后一拍的完整调用期限，再合并 records。"""
                parent.send(count)
                timeout = count * camera.PERIOD / 1e9 + TIMEOUT_SECONDS + 10
                phase, samples = _receive(parent, "result", timeout)
                records.update(samples)
                return phase

            yield psutil.Process(child.pid), run_phase
        finally:
            parent.close()
            child.join(timeout=5)
            if child.is_alive():
                child.kill()
                child.join()
            exitcode = child.exitcode
            child.close()
        if exitcode:
            raise RuntimeError(f"独立调用端退出码 {exitcode}")
