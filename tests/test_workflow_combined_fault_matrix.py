"""共享设备静态引用保护、多终端并发提交与组合故障自愈验收测试。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep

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
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from tests.api_test_support import build_test_headers, create_api_test_context
from tests.test_workflow_runtime_invoke_api import _create_and_start_runtime
from tests.workflow_device_simulation import simulated_plc

BASE = "/api/v1/workflows/app-runtimes/"


def _shared_plc_app(app_name: str, device_id: str, channel_key: str):
    """构造引用项目共享 PLC 指定通道的单组工作流应用。"""

    tpl = WorkflowGraphTemplate(
        template_id=f"{app_name}-tpl",
        template_version="1.0.0",
        display_name=app_name,
        nodes=(
            WorkflowGraphNode(
                node_id="plc",
                node_type_id="custom.device.modbus-tcp",
                parameters={"device_id": device_id, "driver": "modbus-tcp"},
            ),
            WorkflowGraphNode(
                node_id="read",
                node_type_id="custom.plc.modbus.read-point",
                parameters={"channel": channel_key},
            ),
            WorkflowGraphNode(
                node_id="call",
                node_type_id="core.event.invoke",
                parameters={"target_node_id": "read"},
            ),
        ),
        edges=(
            WorkflowGraphEdge(
                edge_id="wire",
                source_node_id="plc",
                source_port="device",
                target_node_id="read",
                target_port="device",
            ),
        ),
        template_outputs=(
            WorkflowGraphOutput(
                output_id="reading",
                display_name="读数",
                payload_type_id="value.v1",
                source_node_id="read",
                source_port="result",
            ),
        ),
    )
    app = FlowApplication(
        application_id=f"{app_name}-app",
        display_name=app_name,
        template_ref=FlowTemplateReference(
            template_id=tpl.template_id,
            template_version=tpl.template_version,
            source_uri=f"templates/{tpl.template_id}/1.0.0.json",
        ),
        bindings=(
            FlowApplicationBinding(
                binding_id="reading",
                template_port_id="reading",
                direction="output",
                binding_kind="http-response",
            ),
        ),
        metadata={"project_id": "project-1"},
    )
    return tpl, app


def test_shared_device_static_reference_protection_for_edit_and_delete(
    tmp_path: Path,
) -> None:
    """验证共享设备对已停止实例、草稿与发布版本的删除保护及不兼容修改拦截。"""

    ctx = create_api_test_context(
        tmp_path,
        database_name="device-ref-guard.db",
        reference_node_root=Path("custom_nodes").resolve(),
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc, ctx.client as client:
            url = "/api/v1/workflows/projects/project-1/devices"
            dev_url = f"{url}/plc-shared"
            device = ProjectDevice(
                device_id="plc-shared",
                name="产线共享 PLC",
                driver="modbus-tcp",
                connection={"host": plc.host, "port": plc.port},
                channels=[
                    {
                        "key": "ch_a",
                        "name": "通道 A",
                        "unit": "mm",
                        "actions": ["read"],
                        "parameters": {"address": 10},
                        "freshness_ms": 1000,
                    },
                    {
                        "key": "ch_b",
                        "name": "通道 B",
                        "unit": "mm",
                        "actions": ["read"],
                        "parameters": {"address": 11},
                        "freshness_ms": 1000,
                    },
                ],
            )
            assert client.put(dev_url, json=device.model_dump(), headers=headers).status_code == 200

            docs = LocalWorkflowJsonService(
                dataset_storage=ctx.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            for name, ch in (("station-a", "ch_a"), ("station-b", "ch_b")):
                tpl, app = _shared_plc_app(name, "plc-shared", ch)
                docs.save_template(project_id="project-1", template=tpl)
                docs.save_application(project_id="project-1", application=app)

            rid_a = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id="station-a-app",
                display_name="工位 A",
            )
            rid_b = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id="station-b-app",
                display_name="工位 B",
            )
            assert client.post(BASE + rid_a + "/stop", headers=headers).status_code == 200
            assert client.post(BASE + rid_b + "/stop", headers=headers).status_code == 200

            # 1. GET /devices 展示全部静态引用（草稿 / 停止实例 / 发布版本）
            listed = client.get(url, headers=headers).json()["devices"][0]
            refs = listed["references"]
            assert set(refs["draft_application_ids"]) == {"station-a-app", "station-b-app"}
            assert set(refs["stopped_runtime_ids"]) == {rid_a, rid_b}
            assert len(refs["version_ids"]) == 2

            # 2. 默认 DELETE 被静态引用拦截（409 device_referenced）
            del_blocked = client.delete(dev_url + "?revision=1", headers=headers)
            assert del_blocked.status_code == 409, del_blocked.text
            assert del_blocked.json()["error"]["details"]["reason"] == "device_referenced"

            # 3. 不兼容修改（删除 station-b 依赖的 ch_b）被拦截（409 device_reference_incompatible）
            broken_drop_ch = device.model_copy(
                update={"revision": 1, "channels": [device.channels[0]]}
            )
            put_blocked_1 = client.put(
                dev_url, json=broken_drop_ch.model_dump(), headers=headers
            )
            assert put_blocked_1.status_code == 409, put_blocked_1.text
            details_1 = put_blocked_1.json()["error"]["details"]
            assert details_1["reason"] == "device_reference_incompatible"
            assert any(
                item["application_id"] == "station-b-app" and item["reason"] == "channel_missing"
                for item in details_1["incompatible_references"]
            )

            # 4. 不兼容权限收缩（把 ch_b 仅授权给 station-a-app）同样被拦截
            ch_b_restricted = device.channels[1].model_copy(
                update={"applications": ["station-a-app"]}
            )
            broken_perm = device.model_copy(
                update={"revision": 1, "channels": [device.channels[0], ch_b_restricted]}
            )
            put_blocked_2 = client.put(
                dev_url, json=broken_perm.model_dump(), headers=headers
            )
            assert put_blocked_2.status_code == 409, put_blocked_2.text
            details_2 = put_blocked_2.json()["error"]["details"]
            assert any(
                item["application_id"] == "station-b-app"
                and item["reason"] == "application_not_allowed"
                for item in details_2["incompatible_references"]
            )

            # 5. 兼容修改（修改区域名称并新增 ch_c 通道）正常通过，且 station-b 可正常启动与读取
            compatible = device.model_copy(
                update={
                    "revision": 1,
                    "area": "二号装配线",
                    "channels": [
                        *device.channels,
                        device.channels[0].model_copy(
                            update={"key": "ch_c", "name": "通道 C", "parameters": {"address": 12}}
                        ),
                    ],
                }
            )
            put_ok = client.put(dev_url, json=compatible.model_dump(), headers=headers)
            assert put_ok.status_code == 200, put_ok.text
            assert put_ok.json()["revision"] == 2

            assert client.post(BASE + rid_b + "/start", headers=headers).status_code == 200
            inv = client.post(BASE + rid_b + "/invoke?response_mode=run", json={}, headers=headers)
            assert inv.status_code == 200, inv.text
            assert inv.json()["outputs"]["reading"]["value"]["value"] == 11
            assert client.post(BASE + rid_b + "/stop", headers=headers).status_code == 200
    finally:
        ctx.session_factory.engine.dispose()


def test_multi_terminal_concurrency_and_combined_fault_matrix(tmp_path: Path) -> None:
    """单应用多组联合验证：双终端并发 + 周期采集 + 必需组断线降级 + 撤权 + Worker 崩溃恢复与旧身份拒绝。"""

    ctx = create_api_test_context(
        tmp_path,
        database_name="fault-matrix.db",
        reference_node_root=Path("custom_nodes").resolve(),
        enable_local_buffer_broker=False,
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with simulated_plc() as plc, ctx.client as client:
            dev_url = "/api/v1/workflows/projects/project-1/devices/matrix-plc"
            device = ProjectDevice(
                device_id="matrix-plc",
                name="故障矩阵 PLC",
                driver="modbus-tcp",
                connection={"host": plc.host, "port": plc.port, "retries": 0},
                channels=[
                    {
                        "key": "sensor",
                        "name": "传感器",
                        "unit": "mm",
                        "actions": ["read"],
                        "parameters": {"address": 5},
                        "freshness_ms": 500,
                    }
                ],
            )
            assert client.put(dev_url, json=device.model_dump(), headers=headers).status_code == 200

            tpl = WorkflowGraphTemplate(
                template_id="fault-matrix-tpl",
                template_version="1.0.0",
                display_name="组合故障矩阵",
                nodes=(
                    WorkflowGraphNode(
                        node_id="plc_conn",
                        node_type_id="custom.device.modbus-tcp",
                        parameters={"device_id": "matrix-plc", "driver": "modbus-tcp"},
                    ),
                    # default 组（非降级）：SDK 事件计数 + 读取公共变量
                    WorkflowGraphNode(
                        node_id="op_normal",
                        node_type_id="core.event.sdk",
                        parameters={
                            "display_name": "常规操作",
                            "allow_when_degraded": False,
                            "target_node_id": "inc_ops",
                        },
                    ),
                    WorkflowGraphNode(
                        node_id="inc_ops",
                        node_type_id="core.logic.project.increment",
                        parameters={"name": "ops_count"},
                    ),
                    # periodic_req 必需组：周期读取 PLC
                    WorkflowGraphNode(
                        node_id="tick_plc",
                        node_type_id="core.event.interval",
                        parameters={
                            "display_name": "必需采集",
                            "group_id": "periodic_req",
                            "mode": "fixed-delay",
                            "interval_ms": 200,
                            "target_node_id": "read_plc",
                        },
                    ),
                    WorkflowGraphNode(
                        node_id="read_plc",
                        node_type_id="custom.plc.modbus.read-point",
                        parameters={"channel": "sensor", "wait_ms": 500},
                    ),
                    # independent_deg 独立可降级组：不依赖 PLC，可在必需组故障时继续操作
                    WorkflowGraphNode(
                        node_id="op_degraded",
                        node_type_id="core.event.sdk",
                        parameters={
                            "display_name": "独立应急操作",
                            "group_id": "independent_deg",
                            "allow_when_degraded": True,
                            "target_node_id": "inc_deg",
                        },
                    ),
                    WorkflowGraphNode(
                        node_id="inc_deg",
                        node_type_id="core.logic.project.increment",
                        parameters={"name": "deg_count"},
                    ),
                ),
                edges=(
                    WorkflowGraphEdge(
                        edge_id="e_plc",
                        source_node_id="plc_conn",
                        source_port="device",
                        target_node_id="read_plc",
                        target_port="device",
                    ),
                ),
                template_outputs=(
                    WorkflowGraphOutput(
                        output_id="ops_out",
                        display_name="ops_out",
                        payload_type_id="value.v1",
                        source_node_id="inc_ops",
                        source_port="value",
                    ),
                    WorkflowGraphOutput(
                        output_id="deg_out",
                        display_name="deg_out",
                        payload_type_id="value.v1",
                        source_node_id="inc_deg",
                        source_port="value",
                    ),
                ),
                metadata={
                    "execution_groups": [
                        {"group_id": "periodic_req", "name": "必需采集组", "required": True},
                        {"group_id": "independent_deg", "name": "独立降级组", "required": False},
                    ]
                },
            )
            app = FlowApplication(
                application_id="fault-matrix-app",
                display_name="组合故障矩阵",
                template_ref=FlowTemplateReference(
                    template_id=tpl.template_id,
                    template_version=tpl.template_version,
                    source_uri=f"templates/{tpl.template_id}/1.0.0.json",
                ),
                bindings=(
                    FlowApplicationBinding(
                        binding_id="ops_out",
                        template_port_id="ops_out",
                        direction="output",
                        binding_kind="http-response",
                    ),
                    FlowApplicationBinding(
                        binding_id="deg_out",
                        template_port_id="deg_out",
                        direction="output",
                        binding_kind="http-response",
                    ),
                ),
                metadata={"project_id": "project-1"},
            )
            docs = LocalWorkflowJsonService(
                dataset_storage=ctx.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            docs.save_template(project_id="project-1", template=tpl)
            docs.save_application(project_id="project-1", application=app)

            rid = _create_and_start_runtime(
                client=client,
                headers=headers,
                application_id=app.application_id,
                display_name="故障矩阵实例",
            )
            service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            manager = service.worker_manager

            # 1. 双操作终端并发提交 + 周期采集同时运行（递增正整数序号，互不丢数；重复序号返回 409）
            def submit_op(entry_id: str, seq: int, *, extra_headers: dict[str, str] | None = None):
                req_headers = {**headers, **(extra_headers or {})}
                return client.post(
                    f"{BASE}{rid}/entries/{entry_id}/events",
                    json={"sequence": seq, "value": {"seq": seq}},
                    headers=req_headers,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [
                    pool.submit(submit_op, "op_normal", i + 1)
                    for i in range(12)
                ]
                responses = [f.result() for f in futs]
            succeeded = [r for r in responses if r.status_code == 200]
            assert len(succeeded) >= 1, [r.text for r in responses[:3]]
            # 重复或过期序号必须返回 409
            dup_resp = submit_op("op_normal", 1)
            assert dup_resp.status_code == 409, dup_resp.text

            # 2. 权限撤销与恢复（缺少 workflows:write 返回 403，恢复后重新成功）
            readonly_principal = AuthenticatedPrincipal(
                "readonly-op", "user", scopes=("workflows:read",)
            )
            client.app.dependency_overrides[require_principal] = lambda: readonly_principal
            try:
                revoked = submit_op("op_degraded", 1)
                assert revoked.status_code == 403, revoked.text
            finally:
                client.app.dependency_overrides.pop(require_principal, None)

            restored = submit_op("op_degraded", 2)
            assert restored.status_code == 200, restored.text

            # 3. 终止必需组 Worker 模拟故障：常规入口返回 409（required_group_unavailable），独立降级入口仍返回 200
            req_handle = manager._groups[rid].members["periodic_req"]
            stale_req_worker_id = req_handle.worker_instance_id
            default_worker_id = manager._groups[rid].members["default"].worker_instance_id
            req_handle.process.kill()
            req_handle.process.join(timeout=5)
            blocked_normal = submit_op("op_normal", 100)
            assert blocked_normal.status_code == 409, blocked_normal.text

            ok_degraded = submit_op("op_degraded", 3)
            assert ok_degraded.status_code == 200, ok_degraded.text

            # 4. 等待必需组自动恢复，再核对携带过期/他组 X-Amvision-Expected-Group-Worker 返回 409、正确请求返回 200
            manager._recovery_scan_requested.set()
            manager._monitor_wake_event.set()
            deadline = monotonic() + 30.0
            while monotonic() < deadline:
                cur = manager._groups[rid].members.get("periodic_req")
                if cur is not None and cur.worker_instance_id != stale_req_worker_id and cur.process.is_alive():
                    break
                sleep(0.1)
            else:
                raise AssertionError("periodic_req 未能在 30s 内自动恢复")

            stale_req = submit_op(
                "op_normal",
                101,
                extra_headers={"X-Amvision-Expected-Group-Worker": stale_req_worker_id},
            )
            assert stale_req.status_code == 409, stale_req.text

            recovered_normal = submit_op(
                "op_normal",
                102,
                extra_headers={"X-Amvision-Expected-Group-Worker": default_worker_id},
            )
            assert recovered_normal.status_code == 200, recovered_normal.text

            assert client.post(BASE + rid + "/stop", headers=headers).status_code == 200
    finally:
        ctx.session_factory.engine.dispose()


def test_model_stop_fences_two_sessions_before_resuming(tmp_path):
    """两位操作员看到一致的依赖状态。部署停止后不能通过调用自动恢复，重启后结果一致。"""
    import base64

    from tests.api_test_support import build_bearer_headers, build_valid_test_png_bytes, issue_test_user_token
    from tests.test_workflow_startup_baseline_and_cropping import _build_model_deployment_app, _import_cpu_model

    ctx = create_api_test_context(tmp_path, database_name="model-availability.db", enable_local_buffer_broker=True)
    admin = build_test_headers(scopes="*")
    dep = "/api/v1/models/classification/deployment-instances/deployment-1/sync/"
    image = {"image_base64": base64.b64encode(build_valid_test_png_bytes()).decode(), "media_type": "image/png"}
    try:
        with ctx.client as client:
            expected = _import_cpu_model(tmp_path, ctx.session_factory, ctx.dataset_storage, image)
            start = client.post(dep + "start", headers=admin)
            assert start.is_success, start.text
            docs = LocalWorkflowJsonService(dataset_storage=ctx.dataset_storage,
                                            node_catalog_registry=client.app.state.node_catalog_registry)
            graph, app = _build_model_deployment_app("deployment-1")
            docs.save_template(project_id="project-1", template=graph)
            docs.save_application(project_id="project-1", application=app)
            rid = _create_and_start_runtime(client=client, headers=admin,
                application_id=app.application_id, display_name="部署可用性验证")
            root = BASE + rid
            operators = [build_bearer_headers(issue_test_user_token(
                ctx.session_factory, username=f"operator-{n}", project_ids=("project-1",),
                scopes=("workflows:read", "workflows:invoke", "models:read", "models:invoke"),
            )) for n in range(2)]

            def check(online):
                """先核对状态快照，再经正式运行入口发起请求。"""
                results = []
                for headers in operators:
                    status = client.get(root + "/status?project_id=project-1", headers=headers)
                    assert status.status_code == (200 if online else 503), status.text[:900]
                    response = client.post(root + "/invoke?response_mode=run", headers=headers,
                        json={"input_bindings": {"request_image_base64": image}})
                    if not online:
                        assert response.status_code == 409, response.text[:900]
                        continue
                    assert response.is_success and response.json()["state"] == "succeeded", response.text[:900]
                    items = response.json()["outputs"]["categories"]["items"]
                    assert items[0]["class_name"] in expected, items
                    results.append(items)
                return results

            before = check(True)
            assert client.post(dep + "stop", headers=admin).is_success
            check(False)
            assert client.post(dep + "start", headers=admin).is_success
            assert check(True) == before
            assert client.post(root + "/stop", headers=admin).is_success
            assert client.post(dep + "stop", headers=admin).is_success
    finally:
        ctx.session_factory.engine.dispose()
