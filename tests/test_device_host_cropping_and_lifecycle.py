"""设备宿主按需裁剪、传递依赖闭合锁、7 阶段计时与崩溃恢复/写防重回归测试。"""

from __future__ import annotations

from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from backend.contracts.workflows.devices import ProjectDevice
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    FlowApplicationBinding,
    FlowTemplateReference,
    WorkflowGraphEdge,
    WorkflowGraphNode,
    WorkflowGraphOutput,
    WorkflowGraphTemplate,
)
from backend.service.api.app import create_app
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.local_buffers import LocalBufferBrokerSettings
from backend.service.application.local_memory import LocalMemorySettings
from backend.service.application.workflows.node_pack_execution import (
    locked_package_closure,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceInferenceDaemonConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
)
from tests.api_test_support import build_test_headers, create_test_runtime
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_startup_baseline_and_cropping import (
    _install_all_15_packs_with_sim_camera,
    _publish_and_create_runtime,
)
from tests.workflow_device_simulation import simulated_plc


def _build_plc_read_app(
    app_id: str,
    device_id: str,
    channel: str = "sensor_ch",
) -> tuple[WorkflowGraphTemplate, FlowApplication]:
    """构造引用项目共享 PLC 读点位的工作流应用。"""

    tpl_id = f"tpl-{app_id}"
    tpl = WorkflowGraphTemplate(
        template_id=tpl_id,
        template_version="1.0.0",
        display_name=f"PLC 读点位应用-{app_id}",
        nodes=(
            WorkflowGraphNode(
                node_id="plc_conn",
                node_type_id="custom.device.modbus-tcp",
                parameters={"device_id": device_id, "driver": "modbus-tcp"},
            ),
            WorkflowGraphNode(
                node_id="plc_read",
                node_type_id="custom.plc.modbus.read-point",
                parameters={"channel": channel},
            ),
            WorkflowGraphNode(
                node_id="plc_evt",
                node_type_id="core.event.sdk",
                parameters={
                    "display_name": "读取 PLC 点位",
                    "target_node_id": "plc_read",
                    "allow_when_degraded": True,
                },
            ),
        ),
        edges=(
            WorkflowGraphEdge(
                edge_id="e_plc_read",
                source_node_id="plc_conn",
                source_port="device",
                target_node_id="plc_read",
                target_port="device",
            ),
        ),
        template_inputs=(),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="plc_val",
                display_name="PLC 读数",
                payload_type_id="value.v1",
                source_node_id="plc_read",
                source_port="result",
            ),
        ),
    )
    app = FlowApplication(
        application_id=app_id,
        display_name=f"PLC 读点位应用-{app_id}",
        template_ref=FlowTemplateReference(
            template_id=tpl_id,
            template_version="1.0.0",
            source_uri=f"templates/{tpl_id}/1.0.0.json",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="plc_val",
                direction="output",
                template_port_id="plc_val",
                binding_kind="http-response",
            ),
        ),
        metadata={"project_id": "project-1"},
    )
    return tpl, app


def _build_plc_write_app(
    app_id: str,
    device_id: str,
    channel: str = "coil_cmd",
) -> tuple[WorkflowGraphTemplate, FlowApplication]:
    """构造引用项目共享 PLC 写点位的工作流应用。"""

    tpl_id = f"tpl-{app_id}"
    tpl = WorkflowGraphTemplate(
        template_id=tpl_id,
        template_version="1.0.0",
        display_name=f"PLC 写点位应用-{app_id}",
        nodes=(
            WorkflowGraphNode(
                node_id="plc_conn",
                node_type_id="custom.device.modbus-tcp",
                parameters={"device_id": device_id, "driver": "modbus-tcp"},
            ),
            WorkflowGraphNode(
                node_id="plc_write",
                node_type_id="custom.plc.modbus.write-point",
                parameters={"channel": channel},
            ),
            WorkflowGraphNode(
                node_id="plc_evt",
                node_type_id="core.event.sdk",
                parameters={
                    "display_name": "写入 PLC 点位",
                    "target_node_id": "plc_write",
                    "allow_when_degraded": True,
                },
            ),
        ),
        edges=(
            WorkflowGraphEdge(
                edge_id="e_plc_dev",
                source_node_id="plc_conn",
                source_port="device",
                target_node_id="plc_write",
                target_port="device",
            ),
            WorkflowGraphEdge(
                edge_id="e_plc_val",
                source_node_id="plc_evt",
                source_port="value",
                target_node_id="plc_write",
                target_port="value",
            ),
        ),
        template_inputs=(),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="write_res",
                display_name="写入结果",
                payload_type_id="value.v1",
                source_node_id="plc_write",
                source_port="result",
            ),
        ),
    )
    app = FlowApplication(
        application_id=app_id,
        display_name=f"PLC 写点位应用-{app_id}",
        template_ref=FlowTemplateReference(
            template_id=tpl_id,
            template_version="1.0.0",
            source_uri=f"templates/{tpl_id}/1.0.0.json",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="write_res",
                direction="output",
                template_port_id="write_res",
                binding_kind="http-response",
            ),
        ),
        metadata={"project_id": "project-1"},
    )
    return tpl, app


def _make_15pack_client(tmp_path: Path, db_name: str):
    """在全 15 节点包隔离目录下创建测试客户端。"""

    custom_root = _install_all_15_packs_with_sim_camera(tmp_path)
    factory, storage, queue = create_test_runtime(tmp_path, database_name=db_name)
    app = create_app(
        settings=BackendServiceSettings(
            database=BackendServiceDatabaseConfig(url=factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(queue.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(root_dir=str(custom_root)),
            inference_daemon=BackendServiceInferenceDaemonConfig(
                runtime_owner="embedded"
            ),
            local_memory=LocalMemorySettings(
                root_dir=str(tmp_path / "local-buffer-broker")
            ),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=True),
        ),
        session_factory=factory,
        dataset_storage=storage,
        queue_backend=queue,
    )
    return TestClient(app), factory, storage


def test_device_host_shared_lifecycle_cropping_timings_and_crash_recovery(
    tmp_path: Path,
) -> None:
    """验证共享 PLC 宿主按需仅加载 plc.nodes、0 重型视觉模块、双应用共享/单停保活/末停释放与崩溃自动恢复。"""

    client, factory, storage = _make_15pack_client(
        tmp_path, "device-host-shared-lifecycle.db"
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc, client:
            plc.registers[(1, 0)] = 42
            dev_api = "/api/v1/workflows/projects/project-1/devices"
            assert (
                client.put(
                    f"{dev_api}/shared-plc",
                    json=ProjectDevice(
                        device_id="shared-plc",
                        name="双应用共享 PLC",
                        driver="modbus-tcp",
                        connection={"host": plc.host, "port": plc.port, "retries": 0},
                        channels=[
                            {
                                "key": "sensor_ch",
                                "name": "传感器点位",
                                "actions": ["read"],
                                "parameters": {"address": 0, "count": 1},
                                "freshness_ms": 1000,
                            }
                        ],
                    ).model_dump(),
                    headers=headers,
                ).status_code
                == 200
            )

            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            manager = service.worker_manager

            # 在 Worker 获得授权之前取消恢复，空宿主不得持有设备或遗留子进程。
            from backend.service.application.workflows.project_runtime.supervisor import DriverHost
            import psutil

            pending = DriverHost(manager, {"driver": "modbus-tcp"})
            try:
                pending.prewarm()
                child = psutil.Process(pending.process.pid)
                assert pending.unused and pending.client is None
                assert not manager.project_runtime._hosts
            finally:
                pending.close()
            assert not child.is_running()
            assert pending.process is None and pending._pending_pipe is None

            tpl_a, app_a = _build_plc_read_app("app-shared-a", "shared-plc")
            tpl_b, app_b = _build_plc_read_app("app-shared-b", "shared-plc")
            for tpl, app in ((tpl_a, app_a), (tpl_b, app_b)):
                files.save_template(project_id="project-1", template=tpl)
                files.save_application(project_id="project-1", application=app)

            _, rid_a = _publish_and_create_runtime(client, headers, "app-shared-a", "共享A")
            _, rid_b = _publish_and_create_runtime(client, headers, "app-shared-b", "共享B")

            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_a}/start", headers=headers
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_b}/start", headers=headers
                ).status_code
                == 200
            )

            # 1) 两应用共享同一个 DriverHost 与 TCP 连接；核验 7 阶段计时、仅加载 plc.nodes 且 0 重型模块
            hosts = manager.project_runtime._hosts
            assert len(hosts) == 1, list(hosts.keys())
            host = next(iter(hosts.values()))
            old_host_pid = host.process.pid
            timings = dict(host.startup_timings_ms)
            for key in (
                "spawn_and_import_ms",
                "provider_load_ms",
                "pack_catalog_ms",
                "driver_register_ms",
                "broker_pipe_ms",
                "child_total_ms",
                "first_status_ipc_ms",
                "parent_total_owner_start_ms",
                "first_device_attach_ms",
                "first_attach_connect_ms",
            ):
                assert key in timings, f"DriverHost 缺少计时项 {key}: {timings}"
            assert timings.get("loaded_node_packs") == ["plc.nodes"], timings
            assert timings.get("loaded_heavy_modules") == [], timings

            # 2) 两应用均可正常读取 PLC 点位
            ra = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_a}/entries/plc_evt/events",
                json={"sequence": 1, "value": {}},
                headers=headers,
            )
            rb = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_b}/entries/plc_evt/events",
                json={"sequence": 1, "value": {}},
                headers=headers,
            )
            assert ra.status_code == 200 and ra.json()["state"] == "succeeded", ra.text
            assert rb.status_code == 200 and rb.json()["state"] == "succeeded", rb.text
            assert plc.opens == 1

            # 3) 停止应用 A 后，应用 B 仍继续共享存活的 DriverHost 不受影响
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_a}/stop", headers=headers
                ).status_code
                == 200
            )
            assert len(manager.project_runtime._hosts) == 1
            assert host.process.pid == old_host_pid
            assert plc.closes == 0
            rb2 = client.post(
                f"/api/v1/workflows/app-runtimes/{rid_b}/entries/plc_evt/events",
                json={"sequence": 2, "value": {}},
                headers=headers,
            )
            assert rb2.status_code == 200 and rb2.json()["state"] == "succeeded", rb2.text

            # 4) 强杀 DriverHost 子进程，验证自动清理旧租约并受控拉起新宿主且保持按需裁剪
            host.process.kill()
            host.process.join(timeout=5)
            deadline = monotonic() + 15.0
            recovered = False
            while monotonic() < deadline:
                cur_host = next(iter(manager.project_runtime._hosts.values()), None)
                if (
                    cur_host is not None
                    and cur_host.process is not None
                    and cur_host.process.pid != old_host_pid
                    and cur_host.process.is_alive()
                    and bool(cur_host._snapshot)
                    and all(
                        row.get("available") for row in cur_host._snapshot.values()
                    )
                ):
                    rb3 = client.post(
                        f"/api/v1/workflows/app-runtimes/{rid_b}/entries/plc_evt/events",
                        json={"sequence": 3, "value": {}},
                        headers=headers,
                    )
                    if rb3.status_code == 200 and rb3.json().get("state") == "succeeded":
                        recovered = True
                        assert cur_host.startup_timings_ms.get("loaded_heavy_modules") == []
                        assert cur_host.startup_timings_ms["first_device_attach_ms"] >= 0
                        assert cur_host.startup_timings_ms.get("loaded_node_packs") == [
                            "plc.nodes"
                        ]
                        break
                sleep(0.1)
            assert recovered, "DriverHost 崩溃后未在 15s 内自动恢复并完成有效 PLC 读取"

            # 5) 停止最后一个使用者应用 B 后，DriverHost 进程与 PLC TCP 连接必须完全释放
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid_b}/stop", headers=headers
                ).status_code
                == 200
            )
            assert not manager.project_runtime._hosts
            assert plc.wait_for(lambda: plc.opens == plc.closes, timeout=5)
    finally:
        factory.engine.dispose()


def test_device_host_mid_write_unknown_never_auto_replays_and_restart_rejects_stale_identity(
    tmp_path: Path,
) -> None:
    """验证写操作途中回执丢失/宿主断开绝不自动重放，且应用重启后严格拒绝旧代次与旧 Worker 身份。"""

    client, factory, storage = _make_15pack_client(
        tmp_path, "device-host-write-guard.db"
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc, client:
            # 第 1 次 PLC 写调用在写入寄存器后主动断连（模拟在途回执未知）
            plc.faults[1] = "drop"
            dev_api = "/api/v1/workflows/projects/project-1/devices"
            assert (
                client.put(
                    f"{dev_api}/write-plc",
                    json=ProjectDevice(
                        device_id="write-plc",
                        name="防重放写测试 PLC",
                        driver="modbus-tcp",
                        connection={"host": plc.host, "port": plc.port, "retries": 2},
                        channels=[
                            {
                                "key": "coil_cmd",
                                "name": "控制寄存器",
                                "actions": ["read", "write"],
                                "parameters": {"address": 1, "count": 1},
                                "freshness_ms": 1000,
                            }
                        ],
                    ).model_dump(),
                    headers=headers,
                ).status_code
                == 200
            )

            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl, app = _build_plc_write_app("app-plc-write-guard", "write-plc")
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=app)
            _, rid = _publish_and_create_runtime(
                client, headers, "app-plc-write-guard", "防重放写测试"
            )
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers
                ).status_code
                == 200
            )

            # 发起写操作：PLC 已写入 77 后断连，系统必须报失败/回执未知，且即使 retries=2 也绝不能重放写入！
            resp = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/plc_evt/events",
                json={"sequence": 1, "value": 77},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["state"] == "failed", body
            write_calls = [c for c in plc.calls if c[3] in (5, 6, 16)]
            assert len(write_calls) == 1, f"写回执未知被意外重放: {plc.calls}"
            assert plc.registers.get((1, 1)) == 77
            sleep(0.3)
            # 等待后台重连后依然不得补发旧写请求
            assert len([c for c in plc.calls if c[3] in (5, 6, 16)]) == 1

            # 记录当前 worker 身份与代次，重启实例后用旧身份发起请求必须被 409 严格拒绝
            preview_before = client.get(
                f"/api/v1/workflows/app-runtimes/{rid}/preview-snapshot",
                headers=headers,
            ).json()
            old_worker_id = preview_before["worker_instance_id"]
            st_before = client.get(
                f"/api/v1/workflows/app-runtimes/{rid}/status?project_id=project-1",
                headers=headers,
            ).json()
            old_generation = st_before["runtime_generation"]

            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/restart", headers=headers
                ).status_code
                == 200
            )
            stale_worker = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/plc_evt/events",
                json={"sequence": 2, "value": 88},
                headers={
                    **headers,
                    "X-Amvision-Expected-Group-Worker": old_worker_id,
                },
            )
            assert stale_worker.status_code == 409, stale_worker.text
            stale_gen = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/plc_evt/events",
                json={"sequence": 3, "value": 88},
                headers={
                    **headers,
                    "X-Amvision-Expected-Runtime-Generation": str(old_generation - 1),
                },
            )
            assert stale_gen.status_code == 409, stale_gen.text

            # 清理停止
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers
                ).status_code
                == 200
            )
    finally:
        factory.engine.dispose()


def _build_managed_device_pack_pair(
    out_dir: Path, *, provider_version: str = "0.1.0", provider_factor: int = 10
) -> tuple[Path, Path]:
    """用公开 Node SDK 构建带传递依赖的受管设备驱动节点包对（example.dev-provider -> example.dev-driver）。"""

    from amvar_node_sdk.device_catalog import connection_node, operation_node
    from amvar_node_sdk.packaging import build_backend, json_bytes

    out_dir.mkdir(parents=True, exist_ok=True)
    prov_zip = out_dir / f"dev-provider-{provider_version}.zip"
    drv_zip = out_dir / "dev-driver-0.1.0.zip"

    prov_manifest = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": "example.dev-provider",
        "version": provider_version,
        "module": "example_dev_provider",
        "sdk": ">=1.2,<2",
        "displayName": "example.dev-provider",
        "category": "custom-node-pack",
        "capabilities": ["pipeline.node"],
        "entrypoints": {
            "backend": "custom_nodes.example_dev_provider.runtime:register"
        },
        "compatibility": {"api": ">=0.1,<1", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 10, "maxSeconds": 20},
        "customNodeCatalogPath": "catalog.json",
        "algorithms": [
            {
                "id": "example.scale",
                "version": provider_version,
                "inputSchema": {"type": "number"},
                "outputSchema": {"type": "number"},
            }
        ],
    }
    prov_catalog = {
        "node_definitions": [
            {
                "node_type_id": "custom.example.dev-provider.noop",
                "display_name": "noop",
                "category": "example.dev",
                "implementation_kind": "custom-node",
                "runtime_kind": "python-callable",
                "version": provider_version,
                "node_pack_id": "example.dev-provider",
                "node_pack_version": provider_version,
                "parameter_schema": {
                    "type": "object",
                    "additionalProperties": False,
                },
                "output_ports": [
                    {
                        "name": "result",
                        "display_name": "result",
                        "payload_type_id": "value.v1",
                    }
                ],
            }
        ]
    }
    prov_runtime = (
        f"FACTOR = {provider_factor}\n\n"
        "def scale(value, control):\n"
        "    control.checkpoint()\n"
        "    return int(value) * FACTOR\n\n"
        "def noop(request):\n"
        "    return {'result': {'value': FACTOR}}\n\n"
        "def register(context):\n"
        "    context.register_algorithm('example.scale', scale)\n"
        "    context.register_python_callable('custom.example.dev-provider.noop', noop)\n"
    ).encode("utf-8")
    build_backend(
        prov_zip,
        publisher="example-tools",
        release=f"dev-provider-{provider_version.replace('.', '-')}",
        manifest=prov_manifest,
        files={
            "catalog.json": json_bytes(prov_catalog),
            "runtime.py": prov_runtime,
        },
    )

    drv_manifest = {
        "format_id": "amvision.node-pack-manifest.v1",
        "id": "example.dev-driver",
        "version": "0.1.0",
        "module": "example_dev_driver",
        "sdk": ">=1.2,<2",
        "displayName": "example.dev-driver",
        "category": "integration",
        "capabilities": ["pipeline.node", "device.runtime", "device.provider"],
        "entrypoints": {
            "backend": "custom_nodes.example_dev_driver.runtime:register"
        },
        "compatibility": {"api": ">=0.1,<1", "runtime": ">=3.12"},
        "timeout": {"defaultSeconds": 10, "maxSeconds": 20},
        "customNodeCatalogPath": "catalog.json",
        "dependencies": [
            {
                "nodePackId": "example.dev-provider",
                "versionRange": ">=0.1,<1",
                "algorithms": {"example.scale": ">=0.1,<1"},
                "payloads": [],
            }
        ],
    }
    drv_schema = {
        "title": "Demo Sensor",
        "connection": {
            "type": "object",
            "required": ["base"],
            "additionalProperties": False,
            "properties": {
                "base": {
                    "type": "integer",
                    "title": "Base",
                    "minimum": 1,
                    "maximum": 1000,
                    "default": 3,
                }
            },
        },
        "channel": {
            "type": "object",
            "additionalProperties": False,
            "properties": {},
        },
    }
    drv_catalog = {
        "node_definitions": [
            connection_node(
                drv_manifest,
                title="Demo Sensor",
                driver="demo-sensor",
                category="devices.demo",
                schema=drv_schema,
            ),
            operation_node(
                drv_manifest,
                node_type="custom.demo.sensor-read",
                title="Read Demo Sensor",
                driver="demo-sensor",
                category="devices.demo",
                action="read",
            ),
        ]
    }
    drv_runtime = (
        "from amvar_node_sdk.device_catalog import connection_type, device_reference\n"
        "from amvar_node_sdk.devices import DeviceProvider, DeviceReading\n"
        "from amvar_node_sdk.values import build_value_payload\n\n"
        "PROVIDER = DeviceProvider(\n"
        "    identity=lambda cfg: f'device:demo-sensor-{int(cfg[\"base\"])}',\n"
        "    channel=lambda params, action: ('ch', 0, 1),\n"
        "    open=lambda cfg, watch: {'base': int(cfg['base'])},\n"
        "    execute=lambda session, action, params, value, remaining: DeviceReading(value=session['base']),\n"
        "    close=lambda session: None,\n"
        ")\n\n"
        "def operate(request):\n"
        "    raw = request.device_action(None).value['value']\n"
        "    scaled = request.call('example.dev-provider', 'example.scale', raw)\n"
        "    return {'result': build_value_payload(scaled)}\n\n"
        "def register(context):\n"
        "    context.register_device_provider('demo-sensor', PROVIDER)\n"
        "    context.register_python_callable(connection_type('demo-sensor'), device_reference)\n"
        "    context.register_python_callable('custom.demo.sensor-read', operate)\n"
    ).encode("utf-8")
    build_backend(
        drv_zip,
        publisher="example-tools",
        release="dev-driver-0-1-0",
        manifest=drv_manifest,
        files={
            "catalog.json": json_bytes(drv_catalog),
            "runtime.py": drv_runtime,
        },
    )
    return prov_zip, drv_zip


def test_device_host_transitive_dependency_closure_lock_missing_and_version_mismatch(
    tmp_path: Path,
) -> None:
    """验证 locked_package_closure 完整提取传递依赖摘要闭合，且传递依赖升级或缺失时严格阻断启动。"""

    # 1) 单元测试 locked_package_closure 递归展开直接与间接传递依赖
    sample_deps = {
        "execution_lock": {
            "format_id": "amvision.node-pack-execution.v1",
            "packages": {
                "drv.a": {
                    "version": "0.1.0",
                    "content_sha256": "a" * 64,
                    "dependencies": {"lib.b": "0.1.0"},
                },
                "lib.b": {
                    "version": "0.1.0",
                    "content_sha256": "b" * 64,
                    "dependencies": {"lib.c": "0.1.0"},
                },
                "lib.c": {
                    "version": "0.1.0",
                    "content_sha256": "c" * 64,
                    "dependencies": {},
                },
                "unrelated.d": {
                    "version": "0.1.0",
                    "content_sha256": "d" * 64,
                    "dependencies": {},
                },
            },
            "nodes": {"custom.drv.a": {"pack": "drv.a"}},
        }
    }
    closure = locked_package_closure(sample_deps, "drv.a")
    assert closure == {
        "drv.a": "a" * 64,
        "lib.b": "b" * 64,
        "lib.c": "c" * 64,
    }

    # 2) 受管安装库端到端：安装 provider + driver，验证 DriverHost 接收双包摘要并阻断升级/停用
    from tests.test_node_pack_workflow_execution import RUNTIMES, _change, _client

    prov_v1, drv_v1 = _build_managed_device_pack_pair(
        tmp_path / "packs_v1", provider_version="0.1.0", provider_factor=10
    )
    prov_v2, _ = _build_managed_device_pack_pair(
        tmp_path / "packs_v2", provider_version="0.2.0", provider_factor=20
    )
    client, factory = _client(tmp_path)
    try:
        with client:
            _change(client, "example.dev-provider", prov_v1.read_bytes(), enabled=True)
            _change(client, "example.dev-driver", drv_v1.read_bytes(), enabled=True)

            assert (
                client.put(
                    "/api/v1/workflows/projects/project-1/devices/demo-s1",
                    json=ProjectDevice(
                        device_id="demo-s1",
                        name="演示传感器",
                        driver="demo-sensor",
                        connection={"base": 4},
                        channels=[
                            {
                                "key": "ch0",
                                "name": "通道0",
                                "actions": ["read"],
                                "freshness_ms": 1000,
                            }
                        ],
                    ).model_dump(),
                ).status_code
                == 200
            )

            files = LocalWorkflowJsonService(
                dataset_storage=client.app.state.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            tpl = WorkflowGraphTemplate(
                template_id="tpl-demo-sensor",
                template_version="1.0.0",
                display_name="传递依赖设备测试",
                nodes=(
                    WorkflowGraphNode(
                        node_id="dev",
                        node_type_id="custom.device.demo-sensor",
                        parameters={"device_id": "demo-s1", "driver": "demo-sensor"},
                    ),
                    WorkflowGraphNode(
                        node_id="rd",
                        node_type_id="custom.demo.sensor-read",
                        parameters={"channel": "ch0"},
                    ),
                    WorkflowGraphNode(
                        node_id="evt",
                        node_type_id="core.event.sdk",
                        parameters={"display_name": "读传感器", "target_node_id": "rd"},
                    ),
                ),
                edges=(
                    WorkflowGraphEdge(
                        edge_id="e1",
                        source_node_id="dev",
                        source_port="device",
                        target_node_id="rd",
                        target_port="device",
                    ),
                ),
                template_inputs=(),
                template_outputs=(
                    WorkflowGraphOutput(
                        output_id="val",
                        display_name="读数",
                        payload_type_id="value.v1",
                        source_node_id="rd",
                        source_port="result",
                    ),
                ),
            )
            app = FlowApplication(
                application_id="app-demo-sensor",
                display_name="传递依赖设备测试",
                template_ref=FlowTemplateReference(
                    template_id="tpl-demo-sensor",
                    template_version="1.0.0",
                    source_uri="templates/tpl-demo-sensor/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="val",
                        direction="output",
                        template_port_id="val",
                        binding_kind="http-response",
                    ),
                ),
                metadata={"project_id": "project-1"},
            )
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=app)
            version_id = _publish_current_draft(
                client=client,
                headers={},
                application_id="app-demo-sensor",
                release_notes="v1",
            )
            created = client.post(
                RUNTIMES,
                json={
                    "project_id": "project-1",
                    "workflow_app_version_id": version_id,
                    "display_name": "演示传感器实例",
                },
            )
            assert created.status_code == 201, created.text
            rid = created.json()["workflow_runtime_id"]

            # 首次启动成功，DriverHost 完整锁定并加载 example.dev-driver + example.dev-provider
            started = client.post(f"{RUNTIMES}/{rid}/start")
            assert started.status_code == 200, started.text
            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            host = next(iter(service.worker_manager.project_runtime._hosts.values()))
            assert set(host.spec["digests"].keys()) == {
                "example.dev-driver",
                "example.dev-provider",
            }
            assert set(host.startup_timings_ms["loaded_node_packs"]) == {
                "example.dev-driver",
                "example.dev-provider",
            }
            assert host.startup_timings_ms["loaded_heavy_modules"] == []

            ev = client.post(
                f"{RUNTIMES}/{rid}/entries/evt/events",
                json={"sequence": 1, "value": {}},
            )
            assert ev.status_code == 200, ev.text
            assert ev.json()["state"] == "succeeded", ev.json()
            assert ev.json()["outputs"]["val"]["value"] == 40

            # 停机后升级传递依赖 example.dev-provider 0.1.0 -> 0.2.0，原发布版本必须被 409 拒绝复用
            assert client.post(f"{RUNTIMES}/{rid}/stop").status_code == 200
            _change(client, "example.dev-provider", prov_v2.read_bytes(), enabled=True)
            restarted = client.post(f"{RUNTIMES}/{rid}/start")
            assert restarted.status_code == 409, restarted.text
            assert restarted.json()["error"]["details"].get("requires_republish") is True

            # 直接停用传递依赖会被依赖预检拦截；先停用驱动包再停用提供方（模拟缺失）同样必须严格阻断启动
            preview_disable = _change(
                client, "example.dev-provider", action="disable", preview=True
            )
            assert any(
                b.get("node_pack_id") == "example.dev-driver"
                for b in preview_disable["blockers"]
            ), preview_disable
            _change(client, "example.dev-driver", action="disable")
            _change(client, "example.dev-provider", action="disable")
            blocked_missing = client.post(f"{RUNTIMES}/{rid}/start")
            assert blocked_missing.status_code == 409, blocked_missing.text
    finally:
        factory.engine.dispose()


def test_plc_and_camera_driver_host_data_truth_outage_and_lease_recovery(
    tmp_path: Path,
) -> None:
    """验证 PLC 与相机 DriverHost 崩溃前后的真实数据真值、断线期旧读数失效、新连接身份与死进程租约回收。"""

    from tests.test_workflow_startup_baseline_and_cropping import (
        _build_plc_camera_mixed_app,
    )

    client, factory, storage = _make_15pack_client(
        tmp_path, "device-host-data-truth.db"
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc, client:
            plc.registers[(1, 0)] = 111
            dev_api = "/api/v1/workflows/projects/project-1/devices"
            assert (
                client.put(
                    f"{dev_api}/combo-plc",
                    json=ProjectDevice(
                        device_id="combo-plc",
                        name="真值验证 PLC",
                        driver="modbus-tcp",
                        connection={"host": plc.host, "port": plc.port, "retries": 0},
                        channels=[
                            {
                                "key": "sensor_ch",
                                "name": "传感器点位",
                                "actions": ["read"],
                                "parameters": {"address": 0, "count": 1},
                                "freshness_ms": 1000,
                            }
                        ],
                    ).model_dump(),
                    headers=headers,
                ).status_code
                == 200
            )
            assert (
                client.put(
                    f"{dev_api}/bench-cam-0",
                    json=ProjectDevice(
                        device_id="bench-cam-0",
                        name="真值验证相机",
                        driver="hikrobot-mvs",
                        connection={"serial_number": "bench-cam-0"},
                        channels=[
                            {
                                "key": "shot",
                                "name": "主拍",
                                "actions": ["capture", "latest"],
                                "freshness_ms": 2000,
                            }
                        ],
                    ).model_dump(),
                    headers=headers,
                ).status_code
                == 200
            )

            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            files = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            manager = service.worker_manager
            tpl, app_doc = _build_plc_camera_mixed_app()
            files.save_template(project_id="project-1", template=tpl)
            files.save_application(project_id="project-1", application=app_doc)
            _, rid = _publish_and_create_runtime(
                client, headers, app_doc.application_id, "PLC与相机真值恢复"
            )
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/start", headers=headers
                ).status_code
                == 200
            )

            # 1) 崩溃前基线：核对 PLC 读数 == 111 与相机首帧编号/像素/连接 ID
            r_plc_before = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/plc_evt/events",
                json={"sequence": 1, "value": {}},
                headers=headers,
            )
            assert r_plc_before.status_code == 200 and r_plc_before.json()["state"] == "succeeded", r_plc_before.text
            plc_before = r_plc_before.json()["outputs"]["plc_val"]["value"]
            assert plc_before["value"] == 111, plc_before
            conn_plc_1 = plc_before["connection_id"]
            ts_plc_1 = float(plc_before["timestamp"])

            def _extract_image_digest(img_ref: dict[str, object]) -> str:
                """提取相机图像像素内容摘要（校验真实尺寸、格式与像素哈希变化）。"""
                assert img_ref.get("width") == 12 and img_ref.get("height") == 8, img_ref
                assert img_ref.get("pixel_format") == "gray8", img_ref
                digest = img_ref.get("content_sha256")
                assert isinstance(digest, str) and len(digest) == 64, img_ref
                return digest

            r_cam_before = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/cam_evt/events",
                json={"sequence": 1, "value": {}},
                headers=headers,
            )
            assert r_cam_before.status_code == 200 and r_cam_before.json()["state"] == "succeeded", r_cam_before.text
            cam_meta_1 = r_cam_before.json()["outputs"]["cam_meta"]["value"]
            cam_img_1 = r_cam_before.json()["outputs"]["cam_image"]
            conn_cam_1 = cam_meta_1["connection_id"]
            frame_num_1 = cam_meta_1["frame_number"]
            ts_cam_1 = float(cam_meta_1["timestamp"])
            digest_1 = _extract_image_digest(cam_img_1)
            assert conn_cam_1 and frame_num_1 and digest_1

            # 校验两端独立 DriverHost（PLC 与 相机）均已建立，并模拟一条在途未消费的 workflow-device 帧租约
            old_hosts = dict(manager.project_runtime._hosts)
            assert len(old_hosts) == 2, list(old_hosts.keys())
            old_pids = {k: h.process.pid for k, h in old_hosts.items()}
            cam_worker_id = manager._groups[rid].members["cam_group"].worker_instance_id
            broker = client.app.state.local_buffer_broker_supervisor
            cam_host = next(h for h in old_hosts.values() if cam_worker_id in h._leases)
            other_host = next(h for h in old_hosts.values() if h is not cam_host)
            lease = broker.allocate_buffer(
                content_length=64,
                owner_kind="workflow-device",
                owner_id=cam_host.buffer_owner_id(cam_worker_id),
                ttl_seconds=30.0,
            )
            broker.write_lease_bytes(lease=lease, content=bytes([99]) * 64)
            stranded_ref = broker.commit_buffer(
                lease=lease,
                media_type="application/octet-stream",
            ).buffer_ref
            assert broker.read_buffer_ref(stranded_ref)[0] == 99
            # 同一 Worker 的另一驱动退出时，不能误释放相机仍在使用的帧。
            other_host._release_device_buffers((cam_worker_id,))
            assert broker.read_buffer_ref(stranded_ref)[0] == 99

            # 2) 强杀全部 DriverHost，并立刻验证断线窗口不能静默回吐旧读数 111
            for h in old_hosts.values():
                h.process.kill()
                h.process.join(timeout=5)

            # 立刻将 PLC 寄存器改写为 222，确保恢复后的读数只能来自新连接真值
            plc.registers[(1, 0)] = 222

            r_plc_outage = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/plc_evt/events",
                json={"sequence": 2, "value": {}},
                headers=headers,
            )
            # 断线期内若尚未重建完成则必须明确失败或返回 222（绝不允许静默吐出旧值 111）
            if (
                r_plc_outage.status_code == 200
                and r_plc_outage.json().get("state") == "succeeded"
            ):
                outage_val = r_plc_outage.json()["outputs"]["plc_val"]["value"]
                assert outage_val["value"] == 222 and outage_val["connection_id"] != conn_plc_1, outage_val
            else:
                assert (
                    r_plc_outage.status_code in (409, 503)
                    or (r_plc_outage.status_code == 200 and r_plc_outage.json().get("state") == "failed")
                ), r_plc_outage.text

            # 3) 等待所有 DriverHost（严格按完整 key 集合）全部以新 PID 自动恢复
            def _host_ready(k, h) -> bool:
                proc = h.process
                if proc is None:
                    return False
                try:
                    if not proc.is_alive() or proc.pid == old_pids[k]:
                        return False
                except ValueError:
                    return False
                snap = dict(h._snapshot)
                return bool(snap) and all(row.get("available") for row in snap.values())

            deadline = monotonic() + 20.0
            while monotonic() < deadline:
                cur_hosts = dict(manager.project_runtime._hosts)
                if set(cur_hosts.keys()) == set(old_pids.keys()) and all(
                    _host_ready(k, h) for k, h in cur_hosts.items()
                ):
                    break
                sleep(0.1)
            else:
                raise AssertionError("PLC 与相机 DriverHost 未在 20s 内全部以新 PID 恢复")

            # 验证 DriverHost 崩溃清理 (_halt) 已立即回收遗留的 workflow-device 帧租约（不等待 30s TTL）
            from backend.service.application.errors import ResourceNotFoundError, ServiceError

            with pytest.raises((ResourceNotFoundError, ServiceError, KeyError, RuntimeError)):
                broker.read_buffer_ref(stranded_ref)

            # 4) 恢复后真值校验：PLC 必须返回新值 222 + 新 connection_id + 更新 timestamp；相机必须返回新连接/新帧号/新像素
            r_plc_after = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/plc_evt/events",
                json={"sequence": 3, "value": {}},
                headers=headers,
            )
            assert r_plc_after.status_code == 200 and r_plc_after.json()["state"] == "succeeded", r_plc_after.text
            plc_after = r_plc_after.json()["outputs"]["plc_val"]["value"]
            assert plc_after["value"] == 222, plc_after
            assert plc_after["connection_id"] != conn_plc_1
            assert float(plc_after["timestamp"]) > ts_plc_1

            r_cam_after = client.post(
                f"/api/v1/workflows/app-runtimes/{rid}/entries/cam_evt/events",
                json={"sequence": 3, "value": {}},
                headers=headers,
            )
            assert r_cam_after.status_code == 200 and r_cam_after.json()["state"] == "succeeded", r_cam_after.text
            cam_meta_2 = r_cam_after.json()["outputs"]["cam_meta"]["value"]
            cam_img_2 = r_cam_after.json()["outputs"]["cam_image"]
            digest_2 = _extract_image_digest(cam_img_2)
            assert cam_meta_2["connection_id"] != conn_cam_1
            assert cam_meta_2["frame_number"] != frame_num_1
            assert float(cam_meta_2["timestamp"]) > ts_cam_1
            assert digest_2 != digest_1, (digest_1, digest_2)

            # 5) 停机后释放全部 DriverHost 与 PLC 连接
            assert (
                client.post(
                    f"/api/v1/workflows/app-runtimes/{rid}/stop", headers=headers
                ).status_code
                == 200
            )
            assert not manager.project_runtime._hosts
            assert plc.wait_for(lambda: plc.opens == plc.closes, timeout=5)
    finally:
        factory.engine.dispose()
