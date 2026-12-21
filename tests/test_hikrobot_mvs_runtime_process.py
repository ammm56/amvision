"""正式 Runtime API 多次运行相机模板，在子进程记录模拟厂商调用。"""

import json
import os
from collections import Counter
from hashlib import sha256
from pathlib import Path
from shutil import copytree, ignore_patterns
from time import monotonic, sleep

from fastapi.testclient import TestClient

from backend.nodes.local_node_pack_loader import LocalNodePackLoader
from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.app import create_app
from backend.service.application.local_memory import LocalMemorySettings
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
)
from tests.api_test_support import build_test_headers, create_test_runtime
from tests.test_hikrobot_mvs_nodes import ROOT, SERIAL, graph
from tests.test_workflow_application_process_executor import (
    _wait_for_workflow_run_state,
)


def _instrument_camera_pack(backend: Path) -> None:
    """仅给临时包 backend 中的单拍路径加时间戳，锚点变化时拒绝输出错误的分段。"""
    # 每项为原语句、语句前后的事件名。原有调用、错误分支、文件模式和刷盘均保留。
    marks = {
        "entry.py": [
            ("key = request.definition.node_type_id.removeprefix(PREFIX)", "node_begin", None),
            ("p = parameters(key, request.parameters)", "parameters_begin", "parameters_end"),
            ('result["summary"]["value"]["elapsed_ms"] = elapsed_ms(started)', None, "node_end"),
        ],
        "sessions.py": [
            ("self.reused = slot.call(slot.prepare, sdk_factory, control)", "borrow_submit", "borrow_return"),
        ],
        "physical.py": [
            ('if self.health.state in ("blocked", "backoff", "released"):', "borrow_begin", None),
            ("return reused", "borrow_end", None),
        ],
        "capture.py": [
            ("image, metadata, post_frame, actual = s.call(", "acquire_submit", None),
            ("checkpoint = len(s.settings.history)", "acquire_begin", None),
            ("actual = s.settings.prepare(p, single=True)", "settings_begin", "settings_end"),
        ],
    }
    header = "from .camera_fixture import mark_camera_stage\n"
    for filename, points in marks.items():
        path = backend / filename
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        for anchor, before, after in points:
            (index,) = (i for i, line in enumerate(lines) if line.strip() == anchor)
            line = lines[index]
            indent = line[: len(line) - len(line.lstrip())]
            prefix = f"{indent}mark_camera_stage({before!r})\n" if before else ""
            suffix = f"{indent}mark_camera_stage({after!r})\n" if after else ""
            lines[index] = prefix + line + suffix
        path.write_text(header + "".join(lines), encoding="utf-8")

    # 在同一 with 语句内单独量取 fsync，创建、写入与关闭的时间计入外层。
    path = backend / "guard.py"
    source = path.read_text(encoding="utf-8")
    opening = '        with path.open("x", encoding="utf-8") as file:\n'
    sync = "            os.fsync(file.fileno())\n"
    linking = "                linked = _link_pending(path, pending)\n"
    assert source.count(opening) == source.count(sync) == source.count(linking) == 1
    source = source.replace(
        opening,
        '        stage = "guard_" + path.suffix[1:]\n'
        '        mark_camera_stage(stage + "_begin")\n' + opening
        + '            mark_camera_stage(stage + "_opened")\n',
    ).replace(
        linking,
        linking + '                mark_camera_stage(stage + "_linked")\n',
    ).replace(
        sync,
        '            mark_camera_stage(stage + "_fsync_begin")\n'
        + sync
        + '            mark_camera_stage(stage + "_fsync_end")\n'
        '        mark_camera_stage(stage + "_end")\n',
    )
    path.write_text(header + source, encoding="utf-8")


def _install_test_pack(root: Path, *, timed: bool = False) -> Path:
    """独立目录只在测试装配注入模拟绑定，不向工作流暴露测试开关。"""
    pack = copytree(
        ROOT / "hikrobot_mvs_nodes",
        root / "custom_nodes" / "hikrobot_mvs_nodes",
        ignore=ignore_patterns("__pycache__", "frontend"),
    )
    path = pack / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["enabledByDefault"] = True
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    entry = pack / "backend" / "entry.py"
    source = entry.read_text(encoding="utf-8")
    camera_type = "TimedCamera" if timed else "LoggedCamera"
    assert source.count("handler = Handlers(lambda: MvsSdk(load_binding(load_driver)))") == 1
    entry.write_text(
        source.replace(
            "handler = Handlers(lambda: MvsSdk(load_binding(load_driver)))",
            f"from .camera_fixture import {camera_type}\n"
            f"    camera = {camera_type}()\n"
            "    handler = Handlers(lambda: MvsSdk(camera.binding))",
        ),
        encoding="utf-8",
    )
    if timed:
        _instrument_camera_pack(pack / "backend")
    fixture = Path(__file__).with_name("hikrobot_mvs_camera.py").read_text(encoding="utf-8")
    fixture = fixture.replace("from custom_nodes.hikrobot_mvs_nodes.backend.features", "from .features").replace(
        "from custom_nodes.hikrobot_mvs_nodes.spec", "from ..spec"
    )
    (pack / "backend/camera_fixture.py").write_text(fixture, encoding="utf-8")
    from amvar_node_sdk.packaging import _record

    manifest["files"] = [
        _record(item.relative_to(pack).as_posix(), item.read_bytes())
        for item in sorted([*pack.rglob("*.py"), pack / "workflow/catalog.json"])
    ]
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return pack.parent


def _wait_device(client, url, headers, serial, state):
    """读取正式 API 的实例健康，区分进程运行和相机状态。"""
    deadline = monotonic() + 80
    while True:
        response = client.get(url + "/health", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["observed_state"] == "running"
        devices = body["health_summary"].get("worker_resources", {}).get("devices", [])
        if devices:
            assert [d["serial_number"] for d in devices] == [serial]
            if devices[0]["state"] == state:
                return devices[0]
        assert monotonic() < deadline, body
        sleep(0.15)


def _maintenance_request(client, url, headers, status, action):
    """以真实接口返回的实例身份和设备状态构造带确认的维护请求。"""
    health = client.get(url + "/health", headers=headers).json()
    return {
        "format_id": "amvar.runtime-device-action.v1",
        "action": action,
        "provider": status["provider"],
        "serial_number": status["serial_number"],
        "state_token": status["state_token"],
        "workflow_runtime_revision_id": health["active_revision_id"],
        "runtime_generation": health["revision_generation"],
        "worker_instance_id": health["worker_instance_id"],
        "confirmed": True,
        "reason": "双实例测试，交接设备并核验基线",
    }


def test_runtime_worker_reuses_camera_and_confirms_shutdown(tmp_path, monkeypatch):
    """两个正式工作流分别使用 GigE 和 USB。断开一台，另一台继续执行同步和异步调用。"""
    monkeypatch.setenv("AMVAR_MVS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("MVCAM_COMMON_RUNENV", str(tmp_path / "no-sdk"))
    custom_nodes_root_dir = _install_test_pack(tmp_path)
    node_pack_loader = LocalNodePackLoader(custom_nodes_root_dir)
    node_pack_loader.refresh()
    node_catalog_registry = NodeCatalogRegistry(node_pack_loader=node_pack_loader)
    data = json.loads(
        (
            ROOT.parent / "docs/examples/workflows/hikrobot_mvs_single.workflow.json"
        ).read_text(encoding="utf-8")
    )
    template = graph.WorkflowGraphTemplate.model_validate(data["template"])
    app = graph.FlowApplication.model_validate(data["application"])
    shot = next(node for node in template.nodes if node.node_id == "shot_single")
    shot.parameters.update(serial_number=SERIAL, connection_scope="runtime")
    session_factory, dataset_storage, queue_backend = create_test_runtime(
        tmp_path, database_name="camera-worker.db"
    )
    workflow_service = LocalWorkflowJsonService(
        dataset_storage=dataset_storage, node_catalog_registry=node_catalog_registry
    )
    workflow_service.save_template(project_id="project-1", template=template)
    workflow_service.save_application(project_id="project-1", application=app)
    usb_id = "hikrobot-mvs-usb"
    data["application"]["application_id"] = usb_id
    data["application"]["template_ref"]["template_id"] = usb_id
    data["template"]["template_id"] = usb_id
    usb_template = graph.WorkflowGraphTemplate.model_validate(data["template"])
    usb_shot = next(
        node for node in usb_template.nodes if node.node_id == "shot_single"
    )
    usb_shot.parameters.update(
        serial_number="009",
        transport="usb3",
        connection_scope="runtime",
        preconnect_on_start=True,
    )
    workflow_service.save_template(project_id="project-1", template=usb_template)
    workflow_service.save_application(
        project_id="project-1",
        application=graph.FlowApplication.model_validate(data["application"]),
    )
    application = create_app(
        settings=BackendServiceSettings(
            local_memory=LocalMemorySettings(root_dir=str(tmp_path / "buffers")),
            database=BackendServiceDatabaseConfig(url=session_factory.settings.url),
            dataset_storage=BackendServiceDatasetStorageConfig(
                root_dir=str(dataset_storage.root_dir)
            ),
            queue=BackendServiceQueueConfig(root_dir=str(queue_backend.root_dir)),
            custom_nodes=BackendServiceCustomNodesConfig(
                root_dir=str(custom_nodes_root_dir)
            ),
        ),
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
    )
    log = tmp_path / "operations.log"
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    root = "/api/v1/workflows/app-runtimes"
    try:
        with TestClient(application) as client:
            created = client.post(
                root,
                headers=headers,
                json={
                    "project_id": "project-1",
                    "application_id": app.application_id,
                    "display_name": "MVS",
                },
            )
            assert created.status_code == 201, created.text
            url = f"{root}/{created.json()['workflow_runtime_id']}"
            start = client.post(url + "/start", headers=headers)
            assert start.status_code == 200, start.text
            pid = start.json()["worker_process_id"]
            assert pid != os.getpid() and not log.exists()
            second = client.post(
                root,
                headers=headers,
                json={
                    "project_id": "project-1",
                    "application_id": usb_id,
                    "display_name": "USB",
                },
            )
            assert second.status_code == 201, second.text
            usb_url = f"{root}/{second.json()['workflow_runtime_id']}"
            usb_started = client.post(usb_url + "/start", headers=headers)
            assert usb_started.status_code == 200, usb_started.text
            usb_pid = usb_started.json()["worker_process_id"]
            assert usb_pid not in (pid, os.getpid())
            ready = _wait_device(client, usb_url, headers, "009", "idle")
            assert "trigger" not in log.read_text(encoding="utf-8")
            actions_url = usb_url + "/devices/actions"
            handoff = _maintenance_request(client, usb_url, headers, ready, "release")
            released = client.post(actions_url, headers=headers, json=handoff)
            assert released.status_code == 200, released.text
            assert released.json()["state"] == "released"
            replay = client.post(actions_url, headers=headers, json=handoff)
            assert replay.status_code == 409, replay.text
            request = _maintenance_request(
                client, usb_url, headers, released.json(), "reconnect"
            )
            connected = client.post(actions_url, headers=headers, json=request)
            assert connected.status_code == 200, connected.text
            assert connected.json()["state"] == "idle"
            assert "trigger" not in log.read_text(encoding="utf-8")
            initial = client.post(
                usb_url + "/invoke",
                headers=headers,
                params={"response_mode": "run"},
                json={"input_bindings": {}},
            )
            assert initial.status_code == 200, initial.text
            original = _wait_device(client, usb_url, headers, "009", "idle")
            cable = tmp_path / f"{usb_pid}.offline"
            cable.touch()
            assert not _wait_device(client, usb_url, headers, "009", "backoff")[
                "available"
            ]
            run_ids = set()
            for _ in range(2):
                response = client.post(
                    url + "/invoke",
                    headers=headers,
                    params={"response_mode": "run"},
                    json={"input_bindings": {}},
                )
                assert response.status_code == 200, response.text
                run_ids.add(response.json()["workflow_run_id"])
            queued = client.post(
                url + "/runs", headers=headers, json={"input_bindings": {}}
            )
            assert queued.status_code == 201, queued.text
            run_id = queued.json()["workflow_run_id"]
            run_ids.add(run_id)
            completed = _wait_for_workflow_run_state(
                client, run_id, expected_states={"succeeded"}
            )
            assert completed.json()["state"] == "succeeded"
            assert len(run_ids) == 3
            first = _wait_device(client, url, headers, SERIAL, "idle")
            assert first["reconnect_attempts"] == 0 and first["available"]
            assert f"{pid} close" not in log.read_text(encoding="utf-8").splitlines()
            cable.unlink()
            recovered = _wait_device(client, usb_url, headers, "009", "idle")
            assert recovered["connection_id"] != original["connection_id"]
            assert recovered["reconnect_count"] == 2
            # 模拟现场出现未决记录，复位不得绕过，独立归档后再次核验成功。
            guard = tmp_path / (sha256(b"009").hexdigest() + ".pending")
            guard.write_bytes(b"unconfirmed")
            blocked = _wait_device(client, usb_url, headers, "009", "blocked")
            reset = _maintenance_request(client, usb_url, headers, blocked, "reset")
            rejected = client.post(actions_url, headers=headers, json=reset)
            assert (
                rejected.status_code == 409 and guard.read_bytes() == b"unconfirmed"
            ), rejected.text
            guard.rename(guard.with_suffix(".archived"))
            blocked = _wait_device(client, usb_url, headers, "009", "blocked")
            reset = _maintenance_request(client, usb_url, headers, blocked, "reset")
            restored = client.post(actions_url, headers=headers, json=reset)
            assert restored.status_code == 200, restored.text
            assert restored.json()["state"] == "idle"
            usb_stop = client.post(usb_url + "/stop", headers=headers)
            assert usb_stop.status_code == 200, usb_stop.text
            stop = client.post(url + "/stop", headers=headers)
            assert stop.status_code == 200, stop.text
            assert stop.json()["observed_state"] == "stopped"
            records = [
                line.split() for line in log.read_text(encoding="utf-8").splitlines()
            ]
            assert {int(process) for process, _ in records} == {pid, usb_pid}
            usb_counts = Counter(
                action for process, action in records if int(process) == usb_pid
            )
            assert usb_counts["open"] == usb_counts["close"] == 4
            assert usb_counts["trigger"] == usb_counts["free"] == 1
            counts = Counter(
                action for process, action in records if int(process) == pid
            )
            for action in (
                "init",
                "enum",
                "create",
                "open",
                "close",
                "destroy",
                "finalize",
            ):
                assert counts[action] == 1, counts
            for action in ("start", "trigger", "free", "stop"):
                assert counts[action] == 3, counts
    finally:
        session_factory.engine.dispose()
