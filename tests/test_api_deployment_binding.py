"""API 测试替身与真实协调、启停链路的一致性回归。"""

from pathlib import Path
from threading import Event

import pytest

from backend.service.application.runtime.deployment.deployment_process_supervisor import (
    DeploymentProcessSupervisor,
)
from tests.api_test_support import build_test_headers
from tests.test_inference_records_and_batches_api import (
    _create_detection_deployment,
    _seed_detection_model_version,
)
from tests.yolox_test_support import create_yolox_api_test_context


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_api_and_reconciler_share_model_state_through_stop_and_restart(
    tmp_path: Path, monkeypatch, mode: str,
) -> None:
    """真实后台协调轮次读取 API 模拟状态，不误启动模型，确认退出后允许恢复。"""

    ctx = create_yolox_api_test_context(
        tmp_path, database_name="binding.db", attach_fake_deployment_supervisors=True,
    )
    runtime = ctx.client.app.state.backend_service_runtime
    reconciler = runtime.deployment_runtime_reconciler
    supervisor = getattr(runtime, f"detection_{mode}_deployment_process_supervisor")
    binding = reconciler.bindings_by_task_type["detection"]
    assert binding.get_supervisor(mode) is supervisor
    assert getattr(ctx.client.app.state, f"detection_{mode}_deployment_process_supervisor") is supervisor
    assert getattr(
        runtime.workflow_service_node_runtime_context,
        f"detection_{mode}_deployment_process_supervisor",
    ) is supervisor
    unexpected_starts: list[str] = []

    def forbid_model_process(self, state):
        """本回归的权重为占位内容，任何真实模型启动都属于替身接线错误。"""
        unexpected_starts.append(state.config.deployment_instance_id)
        raise AssertionError("API 模拟部署不得启动真实模型进程")

    monkeypatch.setattr(
        DeploymentProcessSupervisor, "_start_process_with_capacity_locked", forbid_model_process,
    )
    observed = Event()
    record = reconciler.state_service.record_process_status

    def record_status(**kwargs):
        """真实协调器完成持久化回写后通知测试，避免用固定 sleep 猜测时序。"""
        result = record(**kwargs)
        if kwargs["runtime_mode"] == mode:
            observed.set()
        return result

    monkeypatch.setattr(reconciler.state_service, "record_process_status", record_status)
    model_version_id = _seed_detection_model_version(
        session_factory=ctx.session_factory, dataset_storage=ctx.dataset_storage,
    )
    with ctx.client as client:
        deployment_id = _create_detection_deployment(client, model_version_id)
        headers = build_test_headers(scopes="models:read,models:write")
        response = client.post(
            f"/api/v1/models/detection/deployment-instances/{deployment_id}/{mode}/start",
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert observed.wait(10), "后台协调没有完成模型状态回写"
        assert not unexpected_starts
        thread = reconciler._thread
        reconciler.stop()
        assert thread is not None and not thread.is_alive()
        state = reconciler.state_service.get_runtime_state(
            deployment_instance_id=deployment_id, runtime_mode=mode,
        )
        assert state.desired_state == "running"
        assert state.observed_state == "running"
        assert state.process_id == response.json()["process_id"]
        assert state.restart_count == 0

        observed.clear()
        reconciler.start()
        assert observed.wait(10)
        assert reconciler._thread is not thread
        assert not unexpected_starts
        dispatcher = binding.async_gateway_registry.get_dispatcher_for_deployment(deployment_id)
        if mode == "async":
            assert dispatcher is not None and dispatcher.is_running
        stopped = client.post(
            f"/api/v1/models/detection/deployment-instances/{deployment_id}/{mode}/stop",
            headers=headers,
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["process_state"] == "stopped"
        if dispatcher is not None:
            assert not dispatcher.is_running
    assert not reconciler.is_running
    assert not unexpected_starts
    for runtime_binding in reconciler.bindings_by_task_type.values():
        assert not runtime_binding.sync_supervisor.is_running
        assert not runtime_binding.async_supervisor.is_running
        assert not runtime_binding.async_gateway_registry._running
        assert not runtime_binding.async_gateway_registry._dispatchers
