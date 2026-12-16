"""设备诊断并发合并与刷新边界测试。"""

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Semaphore

import pytest

from backend.service.api.rest.v1.routes.system import diagnostics


def test_nvidia_release_without_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """NVIDIA 发行版在没有驱动和设备时仍应返回主机信息。"""
    monkeypatch.setattr(diagnostics, "_read_release_accelerator", lambda: "nvidia")
    monkeypatch.setattr(diagnostics, "_probe_nvidia_smi_devices", lambda: ([], "not_probed"))
    monkeypatch.setattr(diagnostics, "_probe_torch_cuda_devices", lambda: ([], "not_detected"))
    result = diagnostics.build_device_diagnostics()
    assert result["cpu"]
    assert result["gpu"]["available"] is False
    assert result["cuda"]["required"] is True
    assert result["cuda"]["available"] is False
    assert result["cuda"]["device_count"] == 0


@pytest.mark.parametrize("failure", [None, RuntimeError, SystemExit])
def test_overlapping_probes_share_work_and_release_after_failure(
    monkeypatch: pytest.MonkeyPatch,
    failure: type[BaseException] | None,
) -> None:
    """四个并发调用只执行一次探测，成功隔离返回值，异常唤醒全部等待者。"""

    release_probe = Event()
    joined = Semaphore(0)
    calls: list[int] = []

    class ObservedFuture(Future):
        """使用等待信号确认并发重叠，避免依赖 sleep 或执行速度。"""

        def result(self, timeout=None):
            """记录已经开始等待共享探测的调用。"""

            joined.release()
            return super().result(timeout)

    def collect() -> dict[str, object]:
        """暂停实际探测直到三个跟随请求全部等待。"""

        calls.append(1)
        assert release_probe.wait(30)
        if failure is not None:
            raise failure("probe failed")
        return {"gpu": {"devices": [{"name": "test-device"}]}}

    monkeypatch.setattr(diagnostics, "Future", ObservedFuture)
    monkeypatch.setattr(diagnostics, "_collect_device_diagnostics", collect)
    with ThreadPoolExecutor(max_workers=4) as executor:
        requests = [executor.submit(diagnostics.build_device_diagnostics) for _ in range(4)]
        try:
            for _ in range(3):
                assert joined.acquire(timeout=30), "并发调用未进入共享等待"
            assert len(calls) == 1
        finally:
            release_probe.set()
        if failure is not None:
            for request in requests:
                with pytest.raises(failure, match="probe failed"):
                    request.result(timeout=30)
        else:
            results = [request.result(timeout=30) for request in requests]
            assert all(result == results[0] for result in results)
            results[0]["gpu"]["devices"][0]["name"] = "changed"
            assert all(result["gpu"]["devices"][0]["name"] == "test-device" for result in results[1:])

    assert diagnostics._DEVICE_DIAGNOSTICS_PENDING is None
    monkeypatch.setattr(diagnostics, "_collect_device_diagnostics", lambda: {"fresh": True})
    assert diagnostics.build_device_diagnostics() == {"fresh": True}


def test_sequential_probes_are_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """连续刷新必须重新探测，避免把硬件变动隐藏在持久缓存里。"""

    calls: list[int] = []

    def collect() -> dict[str, object]:
        """返回当次探测序号。"""

        calls.append(1)
        return {"sequence": len(calls)}

    monkeypatch.setattr(diagnostics, "_collect_device_diagnostics", collect)
    assert diagnostics.build_device_diagnostics() == {"sequence": 1}
    assert diagnostics.build_device_diagnostics() == {"sequence": 2}
    assert len(calls) == 2
