"""验证异步推理测量不会把客户端轮询等待解释成模型执行耗时。"""

import httpx
import pytest

from scripts import benchmark_model_recovery as probe


def test_async_probe_separates_http_sleep_and_server_time(monkeypatch):
    """客户端三段可加总；服务端时钟独立，真实结果仍经过完整性校验。"""
    clock = [0.0]
    polls = [0]
    monkeypatch.setattr(probe.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(probe.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def respond(request):
        """用固定耗时响应提交、两次状态读取和结果读取。"""
        if request.method == "POST":
            clock[0] += .02
            return httpx.Response(200, json={"task_id": "test-task"})
        if request.url.path.endswith("/result"):
            clock[0] += .03
            return httpx.Response(200, json={"file_status": "ready", "payload": {
                "deployment_instance_id": "test-deployment", "image_width": 64,
                "image_height": 64, "detection_count": 0, "detections": [],
                "model_build_id": "test-build", "latency_ms": 3.5,
            }})
        clock[0] += .01
        polls[0] += 1
        return httpx.Response(200, json={
            "state": "queued" if polls[0] == 1 else "succeeded",
            "created_at": "2026-12-03T00:00:00.000000+00:00",
            "started_at": "2026-12-03T00:00:00.025000+00:00",
            "finished_at": "2026-12-03T00:00:00.060000+00:00",
        })

    with httpx.Client(base_url="http://probe", transport=httpx.MockTransport(respond)) as client:
        result = probe.probe_async_task(client, deployment_id="test-deployment", form={}, image=b"test")
    assert result["total_ms"] == 170
    assert result["submit_http_ms"] == 20
    assert result["observe_after_submit_ms"] == 120
    assert result["result_http_ms"] == 30
    assert result["poll_sleep_ms"] == 100
    assert result["server_created_to_started_ms"] == 25
    assert result["server_started_to_finished_ms"] == 35
    assert result["runtime_ms"] == 3.5
    assert [item["http_ms"] for item in result["polls"]] == [10, 10]


@pytest.mark.parametrize("state", ["failed", "cancelled", "timeout"])
def test_async_probe_rejects_failed_task(state):
    """失败任务不能计入成功性能样本，也不得继续读取结果。"""
    def respond(request):
        """只允许提交与状态读取。"""
        assert not request.url.path.endswith("/result")
        return httpx.Response(200, json={"task_id": "test-task"} if request.method == "POST" else {"state": state})

    with httpx.Client(base_url="http://probe", transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(RuntimeError, match=state):
            probe.probe_async_task(client, deployment_id="test", form={}, image=b"test")
