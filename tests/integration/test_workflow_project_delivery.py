"""完整应用在两个独立项目间迁移，验证包、设备、部署和不同版本的运行结果。"""

import base64
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from amvar_node_sdk.build import build_directory
from amvar_node_sdk.examples.vue_node.__main__ import scaffold
from amvar_node_sdk.examples.vue_node.package_ui import build
from starlette.requests import Request

from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service,
)
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from tests.api_test_support import (
    build_test_headers,
    build_valid_test_png_bytes,
    create_api_test_context,
)
from tests.test_node_pack_workflow_execution import _change
from tests.test_workflow_app_packages import PACKAGES, ROOT, ok
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_project_device_runtime import device_graph
from tests.test_workflow_startup_baseline_and_cropping import (
    _build_19node_4g_9panel_vue_combo_app,
    _build_model_deployment_app,
    _import_cpu_model,
)
from tests.workflow_device_simulation import simulated_plc

RUNTIMES = ROOT + "/app-runtimes"
HEADERS = build_test_headers(scopes="*")


def _build_meter(tmp_path):
    """用工作台现有的离线依赖编译 SDK 示例。"""
    web = Path(__file__).resolve().parents[2] / "frontend/web-ui"
    with TemporaryDirectory(dir=web, prefix=".meter-") as tmp:
        source = Path(tmp) / "author"
        scaffold(source)
        output = tmp_path / "dist"
        subprocess.run(["node", "build.mjs", str(output)], cwd=source, check=True)
        return build(output, tmp_path).read_bytes()


@contextmanager
def _project(root, project, device, plc, deployment, image):
    """创建真实服务、独立安装库和仅测试使用的部署。"""
    root.mkdir()
    ctx = create_api_test_context(root, database_name="delivery.db")
    try:
        with ctx.client as client:
            client.headers.update(HEADERS)
            for key, folder in [
                ("plc.nodes", "plc_nodes"),
                ("amvar.ui-nodes", "amvar_ui_nodes"),
            ]:
                archive = build_directory(
                    Path("custom_nodes") / folder,
                    root / (key + ".zip"),
                    publisher="amvar",
                )
                _change(client, key, archive.read_bytes(), enabled=True)
            ok(
                client.put(
                    f"{ROOT}/projects/{project}/devices/{device}",
                    json={
                        "device_id": device,
                        "name": device,
                        "driver": "modbus-tcp",
                        "connection": {
                            "host": plc.host,
                            "port": plc.port,
                            "retries": 0,
                        },
                        "channels": [
                            {
                                "key": "sensor_ch",
                                "name": "采样",
                                "actions": ["read"],
                                "parameters": {"address": 0, "count": 1},
                                "freshness_ms": 1000,
                            }
                        ],
                    },
                )
            )
            expected = _import_cpu_model(
                root,
                ctx.session_factory,
                ctx.dataset_storage,
                image,
                project=project,
                deployment=deployment,
            )
            yield client, ctx.dataset_storage, expected
    finally:
        ctx.session_factory.engine.dispose()


def _export(client, storage, meter):
    """第一个版本绑定实例，第二个版本修改校正量并独立发布。"""
    _change(client, "example.vue-meter", meter, parts=["backend", "ui"], enabled=True)
    docs = LocalWorkflowJsonService(
        dataset_storage=storage,
        node_catalog_registry=client.app.state.node_catalog_registry,
    )
    graph, app = _build_19node_4g_9panel_vue_combo_app()
    next(n for n in graph.nodes if n.node_id == "vision_invoke").parameters[
        "target_node_id"
    ] = "vision_decode"
    model, binding = _build_model_deployment_app("src-model")
    graph = graph.model_copy(
        update={
            "nodes": (
                *(
                    n.model_copy(update={"node_type_id": "custom.amvar.ui.metric"})
                    if n.node_id == "ui_ind_a"
                    else n
                    for n in graph.nodes
                ),
                model.nodes[1],
            ),
            "edges": (
                *graph.edges,
                model.edges[0].model_copy(update={"source_node_id": "vision_decode"}),
            ),
            "template_outputs": graph.template_outputs + model.template_outputs,
        }
    )
    displays = [
        {
            "node_id": n.node_id,
            "output_port": "body",
            "size": "medium",
            "title": n.node_id,
        }
        for n in graph.nodes
        if n.node_id.startswith(("ui_", "vue_meter"))
    ]
    assert len(displays) == 9
    app = app.model_copy(
        update={
            "bindings": (*app.bindings, binding.bindings[-1]),
            "metadata": {
                **app.metadata,
                "app_mode": {
                    "format_id": "amvision.workflow-app-mode.v2",
                    "title": "采样",
                    "displays": displays,
                },
            },
        }
    )
    for offset in (2, 3):
        next(n for n in graph.nodes if n.node_id == "vue_meter_a").parameters[
            "offset"
        ] = offset
        docs.save_template(project_id="project-1", template=graph)
        docs.save_application(project_id="project-1", application=app)
        vid = _publish_current_draft(
            client=client,
            headers=HEADERS,
            application_id=app.application_id,
            release_notes=str(offset),
        )
        if offset == 2:
            ok(
                client.post(
                    RUNTIMES,
                    json={"project_id": "project-1", "workflow_app_version_id": vid},
                )
            )
    body = {"application_id": app.application_id}
    preview = ok(client.post(PACKAGES + "/export/preview", json=body))
    archive = client.post(
        PACKAGES + "/export", json={**body, "revision": preview["revision"]}
    )
    assert archive.is_success, archive.text
    return archive.content


def _restore(client, meter, archive):
    """缺包不允许提交，安装后重新选择目标设备与部署。"""
    url = PACKAGES.replace("project-1", "project-2") + "/import"
    files = {"package": ("app.zip", archive)}

    def send(route, options=None, key="deliver"):
        return client.post(
            url + route,
            files=files,
            headers={"Idempotency-Key": key},
            data={"options": json.dumps(options)} if options else {},
        )

    missing = ok(send("/preview"))
    assert "example.vue-meter" in str(missing["issues"]), missing["issues"]
    _change(client, "example.vue-meter", meter, parts=["backend", "ui"], enabled=True)
    report = ok(send("/preview"))
    assert {v["kind"] for v in report["resources"]} == {
        "project_device",
        "deployment_instance_id",
    }, report["issues"]
    opts = {
        "display_name": "目标验收",
        "mappings": {v["key"]: v["options"][0]["value"] for v in report["resources"]},
        "triggers": report["triggers"],
    }
    assert not ok(send("/validate", opts))["issues"], report["issues"]
    devices = ROOT + "/projects/project-2/devices"
    row = ok(client.get(devices))["devices"][0]
    row = {
        key: row[key]
        for key in ("name", "driver", "connection", "device_id", "revision", "channels")
    }
    row["channels"][0]["parameters"]["address"] = 7
    ok(client.put(devices + "/dst-plc", json=row))
    stale = ok(send("/validate", opts))
    assert stale["issues"], "点位地址已更改，旧选择仍通过预检"
    assert send("", opts, "stale").status_code in (400, 409, 422)
    opts["mappings"] = {v["key"]: v["options"][0]["value"] for v in stale["resources"]}
    result = ok(send("", opts))
    assert result["state"] == "completed" and len(result["versions"]) == 2
    assert ok(send("", opts))["runtimes"] == result["runtimes"]
    return result


def _check_group_recovery(client, uri, plc):
    """目标项目的必需采集组中断时，核对两个控件的实时准入与实际调用。"""
    service = build_workflow_runtime_service(Request({"type": "http", "app": client.app}))
    groups = service.worker_manager._groups[uri.rsplit("/", 1)[1]]
    group = "plc_poll"
    before = groups.members.copy()
    client.app.state.service_status_monitor.refresh()

    def status(entry=""):
        path = f"/entries/evt_meter_{entry}" if entry else ""
        return client.get(f"{uri}{path}/status?project_id=project-2")

    def event(entry, seq):
        return client.post(
            f"{uri}/entries/evt_meter_{entry}/events", json={"sequence": seq, "value": 229}
        )

    # 暂缓自动恢复，保证有足够时间验证故障窗口内两条入口的区别。
    groups.next_attempt[group] = monotonic() + 30
    try:
        before[group].process.terminate()
        end = monotonic() + 15
        while group in groups.members:
            assert monotonic() < end
            sleep(0.05)
        assert status().status_code == 503
        assert status("a").json()["reason"] == "required_group_unavailable"
        assert status("b").json()["can_accept"]
        assert event("a", 2).status_code == 409
        assert ok(event("b", 2))["outputs"]["out_meter_b"]["value"] == 228
    finally:
        groups.next_attempt[group] = 0

    end = monotonic() + 45
    while group not in groups.members or not status().json()["ready"]:
        assert monotonic() < end, groups.failures
        sleep(0.1)
    assert groups.members[group] is not before[group]
    assert all(groups.members[k] is member for k, member in before.items() if k != group)
    assert status("a").json()["can_accept"]
    assert ok(event("a", 3))["outputs"]["out_meter_a"]["value"] == 231
    replay = event("b", 2)
    assert replay.status_code == 409
    assert replay.json()["error"]["details"]["reason"] == "event_sequence_consumed"
    count = len(plc.calls)
    assert plc.wait_for(lambda: len(plc.calls) > count)


def _check_shared_host_recovery(client, docs, uri, plc):
    """另一应用与周期采样共用连接，设备宿主退出后只重建一条连接。"""
    graph, app = device_graph("reader", device_id="dst-plc")
    next(n for n in graph.nodes if n.node_id == "read").parameters["channel"] = "sensor_ch"
    docs.save_template(project_id="project-2", template=graph)
    docs.save_application(project_id="project-2", application=app)
    created = ok(client.post(RUNTIMES, json={
        "project_id": "project-2", "application_id": app.application_id, "display_name": "reader",
    }))
    other = RUNTIMES + "/" + created["workflow_runtime_id"]
    service = build_workflow_runtime_service(Request({"type": "http", "app": client.app}))
    project = service.worker_manager.project_runtime

    def read():
        run = ok(client.post(other + "/invoke?response_mode=run", json={}))
        assert run["state"] == "succeeded", run.get("error")
        return run["outputs"]["point"]["value"]["connection_id"]

    def connected():
        return project.list_devices("project-2")[0]

    opens = plc.opens
    ok(client.post(other + "/start"))
    try:
        original = read()
        assert plc.opens == opens
        assert set(connected()["runtime_ids"]) == {uri.rsplit("/", 1)[1], created["workflow_runtime_id"]}
        project._hosts["project-2", "modbus-tcp"].process.terminate()
        end = monotonic() + 60
        while True:
            state = connected()["status"]
            if state["available"] and state["connection_id"] != original:
                break
            assert monotonic() < end, state
            sleep(0.1)
        assert read() == state["connection_id"]
    finally:
        ok(client.post(other + "/stop"))
    # 读数应用停止后，原应用仍能经同一条新连接周期采样。
    count = len(plc.calls)
    assert plc.wait_for(lambda: len(plc.calls) > count)
    assert plc.opens == opens + 1 and plc.calls[-1][0] == plc.opens


def test_project_delivery(tmp_path):
    """只启动目标项目，检查切版和回滚前后两个事件、周期设备及模型分支。"""
    meter = _build_meter(tmp_path)
    image = {
        "image_base64": base64.b64encode(build_valid_test_png_bytes()).decode("ascii"),
        "media_type": "image/png",
    }
    with simulated_plc() as source, simulated_plc() as dest:
        with _project(
            tmp_path / "source", "project-1", "combo-plc", source, "src-model", image
        ) as (client, storage, _):
            archive = _export(client, storage, meter)
        with _project(
            tmp_path / "target", "project-2", "dst-plc", dest, "dst-model", image
        ) as (client, storage, expected):
            result = _restore(client, meter, archive)
            docs = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            restored = docs.get_application(
                project_id="project-2", application_id=result["application_id"]
            ).application
            layout = restored.metadata["app_mode"]
            assert (
                layout["format_id"] == "amvision.workflow-app-mode.v2"
                and len(layout["displays"]) == 9
            )
            uri = RUNTIMES + "/" + result["runtimes"]["runtime-1"]
            assert ok(client.get(uri))["observed_state"] == "stopped"
            assert not dest.calls
            dep = "/api/v1/models/classification/deployment-instances/dst-model/sync"
            ok(client.post(dep + "/start"))
            try:
                for gen, offset in enumerate([2, 3, 2]):
                    if gen:
                        ok(
                            client.post(
                                uri + "/select-version",
                                json={
                                    "workflow_app_version_id": result["versions"][
                                        f"version-{offset - 1}"
                                    ],
                                    "expected_generation": gen,
                                },
                            )
                        )
                    ok(client.post(uri + "/start"))
                    try:
                        count = len(dest.calls)
                        for key, reading in [("a", 229 + offset), ("b", 228)]:
                            out = ok(
                                client.post(
                                    uri + f"/entries/evt_meter_{key}/events",
                                    # 事件进度跨切版保留；首版恢复测试已经用到序号 3。
                                    json={"sequence": 1 if gen == 0 else gen + 3, "value": 229},
                                )
                            )
                            assert (
                                out["outputs"]["out_meter_" + key]["value"] == reading
                            )
                        out = ok(
                            client.post(
                                uri + "/invoke?response_mode=run",
                                json={
                                    "input_bindings": {"request_image_base64": image}
                                },
                            )
                        )
                        assert out["state"] == "succeeded", str(out)[:800]
                        assert (
                            out["outputs"]["categories"]["items"][0]["class_name"]
                            in expected
                        )
                        assert dest.wait_for(lambda before=count: len(dest.calls) > before)
                        if gen == 0:
                            _check_group_recovery(client, uri, dest)
                            _check_shared_host_recovery(client, docs, uri, dest)
                        assert all(call[4] == 7 for call in dest.calls)
                        assert not source.calls
                    finally:
                        ok(client.post(uri + "/stop"))
            finally:
                ok(client.post(dep + "/stop"))
