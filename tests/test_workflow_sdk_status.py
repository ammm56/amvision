"""使用临时回环端口，实测 net472 SDK 的全局、运行实例与入口查询。"""

from collections import Counter
from contextlib import contextmanager
import json
import os
import secrets
import socket
import subprocess
from time import monotonic, monotonic_ns, process_time, sleep

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from starlette.responses import Response
import uvicorn

from tests.test_workflow_execution_groups import _graph, running
from tests.test_workflow_trigger_binary_contract import _build_dotnet_probe


@contextmanager
def _serve_status(client, rid, headers):
    """仅为当前测试开放三个只读路径。随机回环凭据通过标准输入交给测试进程。"""
    base = f"/api/v1/workflows/app-runtimes/{rid}"
    paths = {"/api/v1/system/status", base + "/status", base + "/entries/call/status"}
    token = secrets.token_urlsafe(32)

    async def app(scope, receive, send):
        request_headers = dict(scope["headers"])
        if (scope["method"] != "GET" or scope["path"] not in paths or not secrets.compare_digest(
            request_headers.get(b"authorization", b""), ("Bearer " + token).encode()
        )):
            return await Response(status_code=403)(scope, receive, send)
        request_headers[b"authorization"] = headers["Authorization"].encode()
        await client.app({**scope, "headers": list(request_headers.items())}, receive, send)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, lifespan="off", access_log=False, ws="none",
        ))
        task = client.portal.start_task_soon(server.serve, [listener])
        try:
            end = monotonic() + 20
            while not server.started:
                assert monotonic() < end and not task.done()
                sleep(.02)
            yield f"http://127.0.0.1:{port}/", token
        finally:
            server.should_exit = True
            task.result(timeout=30)


@pytest.mark.skipif(os.name != "nt", reason="net472 SDK 在 Windows 验收")
def test_net472_status(tmp_path, monkeypatch):
    """真实进程按 200 和 503 分别解析，设置 AMVAR_STATUS_LOAD=1 启用多客户端对照。"""
    probe = _build_dotnet_probe()
    with running(tmp_path, _graph(False)) as (service, rid, client, headers):
        client.app.state.service_status_monitor.refresh()
        snapshot = client.get("/api/v1/system/status")
        assert snapshot.is_success, client.app.state.service_status_monitor.response(details=True)
        counts = Counter()

        def observe(conn, cursor, statement, params, context, many):
            counts["auth" if "auth_" in statement.lower() else "other"] += 1

        engine = service.session_factory.engine
        event.listen(engine, "before_cursor_execute", observe)
        try:
            with _serve_status(client, rid, headers) as (url, token):
                for mode in ("load" if os.environ.get("AMVAR_STATUS_LOAD") == "1" else "ready", "stale"):
                    if mode == "stale":
                        monkeypatch.setattr(service.worker_manager.readiness, "max_age", -1)
                    start, cpu = monotonic(), process_time()
                    counts.clear()
                    with subprocess.Popen(
                        [str(probe), "--workflow-status", url, rid, mode], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                    ) as proc:
                        proc.stdin.write(token + "\n")
                        proc.stdin.close()
                        for line in proc.stdout:
                            row = json.loads(line)
                            print({**row, "cpu_cores": (process_time()-cpu)/(monotonic()-start), **counts}, flush=True)
                            counts.clear()
                            start, cpu = monotonic(), process_time()
                        assert proc.wait(timeout=60) == 0
        finally:
            event.remove(engine, "before_cursor_execute", observe)


@pytest.mark.skipif(os.name != "nt", reason="net472 SDK 在 Windows 验收")
def test_net472_status_with_simulated_daemon_status_ring(tmp_path):
    """在 runtime_owner='daemon' 路径下，使用模拟 mmap 状态环验证后端状态投影与 net472 SDK 状态解析（真实 daemon 子进程联调见 tests/integration/test_real_inference_daemon_dotnet_sdk.py）。"""

    import hashlib

    from backend.contracts.deployments.model_package import ImportOptions, PortableBuild
    from backend.contracts.workflows.workflow_graph import (
        FlowApplication,
        FlowApplicationBinding,
        FlowTemplateReference,
        WorkflowGraphEdge,
        WorkflowGraphInput,
        WorkflowGraphNode,
        WorkflowGraphOutput,
        WorkflowGraphTemplate,
    )
    from backend.service.api.app import create_app
    from backend.service.application.deployments.transfer_service import (
        ModelDeploymentTransferService,
    )
    from backend.service.application.local_buffers import LocalBufferBrokerSettings
    from backend.service.application.local_memory import LocalMemorySettings
    from backend.service.application.workflows.workflow_service import (
        LocalWorkflowJsonService,
    )
    from backend.service.domain.deployments.deployment_runtime_configuration import (
        build_default_runtime_configuration,
        serialize_deployment_runtime_configuration,
    )
    from backend.service.domain.deployments.deployment_runtime_state import (
        DeploymentRuntimeState,
    )
    from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
    from backend.service.infrastructure.ipc.local_message.event_ring import (
        MmapEventRingPublisher,
    )
    from backend.service.infrastructure.ipc.service_status_channel import (
        STATUS_PROFILE,
        status_paths,
    )
    from backend.service.infrastructure.object_store.model_package_archive import (
        write_package,
    )
    from backend.service.settings import (
        BackendServiceDatabaseConfig,
        BackendServiceDatasetStorageConfig,
        BackendServiceInferenceDaemonConfig,
        BackendServiceQueueConfig,
        BackendServiceSettings,
    )
    from tests.api_test_support import build_test_headers, create_test_runtime
    from tests.test_model_deployment_package_archive import sample_package
    from tests.test_workflow_startup_baseline_and_cropping import (
        _build_tiny_classification_onnx,
        _publish_and_create_runtime,
    )

    probe = _build_dotnet_probe()
    shm_root = tmp_path / "daemon-shm"
    factory, storage, queue = create_test_runtime(
        tmp_path, database_name="net472-daemon-lifecycle.db"
    )
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            inference_daemon=BackendServiceInferenceDaemonConfig(
                runtime_owner="daemon"
            ),
            local_memory=LocalMemorySettings(root_dir=str(shm_root)),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=True),
        ),
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
    )
    headers = build_test_headers(
        scopes="workflows:read,workflows:write,models:read,models:write"
    )

    def run_workflow_probe(url: str, rid: str, token: str, mode: str) -> int:
        with subprocess.Popen(
            [str(probe), "--workflow-status", url, rid, mode],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as proc:
            proc.stdin.write(token + "\n")
            proc.stdin.close()
            _ = proc.stdout.read()
            return proc.wait(timeout=60)

    def run_service_probe(url: str, *, expect_ready: bool) -> dict[str, object]:
        result = subprocess.run(
            [str(probe), "--service-status", url, "3"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        expected_code = 0 if expect_ready else 2
        assert (
            result.returncode == expected_code
        ), f"service-status rc={result.returncode} stderr={result.stderr} stdout={result.stdout}"
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        assert payload["ready_count"] == (3 if expect_ready else 0), payload
        assert payload["last"]["ready"] is expect_ready, payload
        return payload

    try:
        with TestClient(app) as client:
            # 1) 导入真实分类部署（deployment-1）并登记期望运行状态（sync）
            onnx_file = _build_tiny_classification_onnx(tmp_path / "daemon_cls.onnx")
            onnx_bytes = onnx_file.read_bytes()
            transfer = ModelDeploymentTransferService(factory, storage)
            pkg = sample_package()
            pkg.model_build = PortableBuild(
                model_build_id="build-daemon-cls",
                build_format="onnx",
                runtime_backend="onnxruntime",
                runtime_precision="fp32",
            )
            pkg.deployment.runtime_backend = "onnxruntime"
            pkg.deployment.runtime_configuration = (
                serialize_deployment_runtime_configuration(
                    build_default_runtime_configuration(
                        runtime_backend="onnxruntime", device_name="cpu"
                    )
                )
            )
            pkg.inference.input_size = {"width": 64, "height": 64}
            pkg.inference.checkpoint_file = None
            pkg.files[0].owner = "build"
            pkg.files[0].path = "model.onnx"
            pkg.files[0].logical_name = "model.onnx"
            pkg.files[0].file_type = "onnx"
            pkg.files[0].sha256 = hashlib.sha256(onnx_bytes).hexdigest()
            pkg.files[0].byte_size = len(onnx_bytes)
            op = transfer.create("project-1", "import")
            write_package(
                storage.resolve(f"{transfer.root(op)}/package.zip"),
                pkg,
                {"weights": onnx_file},
            )
            transfer.uploaded(op["operation_id"])
            transfer.run(op["operation_id"])
            ready_op = transfer.get(op["operation_id"])
            assert ready_op["state"] == "ready", ready_op
            transfer.commit(
                op["operation_id"],
                ImportOptions(
                    analysis_revision=ready_op["analysis_revision"],
                    idempotency_key="daemon-cls-import",
                ),
            )
            transfer.run(op["operation_id"])
            assert transfer.get(op["operation_id"])["state"] == "completed"

            uow = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                uow.deployment_runtime_states.save_deployment_runtime_state(
                    DeploymentRuntimeState(
                        deployment_instance_id="deployment-1",
                        runtime_mode="sync",
                        desired_state="running",
                        created_at="2026-12-25T00:00:00Z",
                        updated_at="2026-12-25T00:00:00Z",
                    )
                )
                uow.commit()
            finally:
                uow.close()

            # 2) 创建绑定 deployment-1 且带入口 call 的工作流应用并启动
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl = WorkflowGraphTemplate(
                template_id="tpl-daemon-sdk-status",
                template_version="1.0.0",
                display_name="Daemon状态联动应用",
                nodes=(
                    WorkflowGraphNode(
                        node_id="detect",
                        node_type_id="core.event.trigger",
                        parameters={"display_name": "detect"},
                    ),
                    WorkflowGraphNode(
                        node_id="count",
                        node_type_id="core.event.trigger",
                        parameters={"display_name": "count"},
                    ),
                    WorkflowGraphNode(
                        node_id="timer",
                        node_type_id="core.event.interval",
                        parameters={"interval_ms": 60000},
                    ),
                    WorkflowGraphNode(
                        node_id="call",
                        node_type_id="core.event.invoke",
                        parameters={
                            "display_name": "调用入口",
                            "target_node_id": "cls_infer",
                        },
                    ),
                    WorkflowGraphNode(
                        node_id="decode_img",
                        node_type_id="core.io.image-base64-decode",
                        parameters={},
                    ),
                    WorkflowGraphNode(
                        node_id="cls_infer",
                        node_type_id="core.model.classification",
                        parameters={
                            "deployment_instance_id": "deployment-1",
                            "top_k": 2,
                            "auto_start_process": False,
                        },
                    ),
                ),
                edges=(
                    WorkflowGraphEdge(
                        edge_id="e_img_cls",
                        source_node_id="decode_img",
                        source_port="image",
                        target_node_id="cls_infer",
                        target_port="image",
                    ),
                ),
                template_inputs=(
                    WorkflowGraphInput(
                        input_id="request_image_base64",
                        display_name="输入图像",
                        payload_type_id="image-base64.v1",
                        target_node_id="decode_img",
                        target_port="payload",
                    ),
                ),
                template_outputs=(
                    WorkflowGraphOutput(
                        output_id="categories",
                        display_name="分类结果",
                        payload_type_id="categories.v1",
                        source_node_id="cls_infer",
                        source_port="categories",
                    ),
                ),
            )
            flow_app = FlowApplication(
                application_id="app-daemon-sdk-status",
                display_name="Daemon状态联动应用",
                template_ref=FlowTemplateReference(
                    template_id=tpl.template_id,
                    template_version="1.0.0",
                    source_uri=f"templates/{tpl.template_id}/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="request_image_base64",
                        direction="input",
                        template_port_id="request_image_base64",
                        binding_kind="api-request",
                    ),
                    FlowApplicationBinding(
                        binding_id="categories",
                        direction="output",
                        template_port_id="categories",
                        binding_kind="http-response",
                    ),
                ),
                metadata={"project_id": "project-1"},
            )
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=flow_app)
            _, rid = _publish_and_create_runtime(
                client, headers, flow_app.application_id, "Daemon联动测试"
            )
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers
                ).status_code
                == 200
            )

            # 为 --service-status 允许公开访问 /api/v1/system/status，并保留 --workflow-status 的 Bearer 鉴权
            base = f"/api/v1/workflows/app-runtimes/{rid}"
            paths = {"/api/v1/system/status", base + "/status", base + "/entries/call/status"}
            token = secrets.token_urlsafe(32)

            async def daemon_status_app(scope, receive, send):
                request_headers = dict(scope["headers"])
                path = scope["path"]
                auth = request_headers.get(b"authorization", b"")
                allowed_public = path == "/api/v1/system/status"
                allowed_token = secrets.compare_digest(auth, ("Bearer " + token).encode())
                if scope["method"] != "GET" or path not in paths or not (allowed_public or allowed_token):
                    return await Response(status_code=403)(scope, receive, send)
                request_headers[b"authorization"] = headers["Authorization"].encode()
                await client.app({**scope, "headers": list(request_headers.items())}, receive, send)

            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
                server = uvicorn.Server(
                    uvicorn.Config(
                        daemon_status_app,
                        host="127.0.0.1",
                        port=port,
                        lifespan="off",
                        access_log=False,
                        ws="none",
                    )
                )
                task = client.portal.start_task_soon(server.serve, [listener])
                try:
                    end = monotonic() + 20
                    while not server.started:
                        assert monotonic() < end and not task.done()
                        sleep(0.02)
                    url = f"http://127.0.0.1:{port}/"

                    # 状态 1：独立 inference-daemon 尚未就绪（无 mmap 状态通道）-> 503 inference_unavailable
                    client.app.state.service_status_monitor.refresh()
                    st1 = client.get(
                        f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                        headers=headers,
                    )
                    assert st1.status_code == 503, st1.text
                    p1 = run_service_probe(url, expect_ready=False)
                    assert any(
                        b["code"] == "inference_unavailable" for b in p1["last"]["blockers"]
                    ), p1

                    # 状态 2：独立 inference-daemon 上线且 deployment-1 健康就绪 -> 200
                    publisher = MmapEventRingPublisher(
                        paths=status_paths(str(shm_root)), profile=STATUS_PROFILE
                    )
                    try:
                        publisher.try_publish(
                            json.dumps(
                                {
                                    "ready": True,
                                    "observed_ns": monotonic_ns(),
                                    "deployments": [
                                        {
                                            "id": "deployment-1",
                                            "mode": "sync",
                                            "ready": True,
                                            "instance_count": 1,
                                        }
                                    ],
                                }
                            ).encode("utf-8")
                        )
                        client.app.state.service_status_monitor.refresh()
                        st2 = client.get(
                            f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                            headers=headers,
                        )
                        assert st2.status_code == 200 and st2.json()["ready"] is True, st2.text
                        run_service_probe(url, expect_ready=True)
                        assert run_workflow_probe(url, rid, token, "ready") == 0

                        # 状态 3：推理服务心跳过期/崩溃（observed_ns 超期 10s）-> 503 inference_unavailable
                        publisher.try_publish(
                            json.dumps(
                                {
                                    "ready": True,
                                    "observed_ns": monotonic_ns() - 10_000_000_000,
                                    "deployments": [
                                        {
                                            "id": "deployment-1",
                                            "mode": "sync",
                                            "ready": True,
                                            "instance_count": 1,
                                        }
                                    ],
                                }
                            ).encode("utf-8")
                        )
                        client.app.state.service_status_monitor.refresh()
                        st3 = client.get(
                            f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                            headers=headers,
                        )
                        assert st3.status_code == 503, st3.text
                        p3 = run_service_probe(url, expect_ready=False)
                        assert any(
                            b["code"] == "inference_unavailable"
                            for b in p3["last"]["blockers"]
                        ), p3

                        # 状态 4a：推理服务恢复但部署 deployment-1 停止（ready=False）-> 503 deployment_not_running
                        publisher.try_publish(
                            json.dumps(
                                {
                                    "ready": True,
                                    "observed_ns": monotonic_ns(),
                                    "deployments": [
                                        {
                                            "id": "deployment-1",
                                            "mode": "sync",
                                            "ready": False,
                                            "instance_count": 0,
                                        }
                                    ],
                                }
                            ).encode("utf-8")
                        )
                        client.app.state.service_status_monitor.refresh()
                        st4a = client.get(
                            f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                            headers=headers,
                        )
                        assert st4a.status_code == 503, st4a.text
                        p4a = run_service_probe(url, expect_ready=False)
                        assert any(
                            b["code"] == "deployment_not_running"
                            for b in p4a["last"]["blockers"]
                        ), p4a

                        # 状态 4b：部署 deployment-1 重新启动恢复就绪 -> 200
                        publisher.try_publish(
                            json.dumps(
                                {
                                    "ready": True,
                                    "observed_ns": monotonic_ns(),
                                    "deployments": [
                                        {
                                            "id": "deployment-1",
                                            "mode": "sync",
                                            "ready": True,
                                            "instance_count": 1,
                                        }
                                    ],
                                }
                            ).encode("utf-8")
                        )
                        client.app.state.service_status_monitor.refresh()
                        st4b = client.get(
                            f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                            headers=headers,
                        )
                        assert st4b.status_code == 200 and st4b.json()["ready"] is True, st4b.text
                        run_service_probe(url, expect_ready=True)
                        assert run_workflow_probe(url, rid, token, "ready") == 0
                    finally:
                        publisher.close(deadline_ns=monotonic_ns())
                finally:
                    server.should_exit = True
                    task.result(timeout=30)

            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers
                ).status_code
                == 200
            )
    finally:
        factory.engine.dispose()
