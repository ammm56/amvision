"""应用包经过真实 API 导入导出的集成验收。"""

import json
from io import BytesIO
from zipfile import ZipFile

import pytest

from tests.api_test_support import build_test_headers
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_runtime_invoke_api import (
    _create_runtime_api_client,
    _save_example_documents,
)

ROOT = "/api/v1/workflows"
PACKAGES = ROOT + "/projects/project-1/app-packages"


def ok(response):
    assert response.is_success, response.text[:1000]
    return response.json()


def test_app_package_rejects_unknown_members_and_credentials():
    """清单不能越界，配置不能携带明文授权。"""
    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.workflows.app_package_archive import (
        FORMAT,
        check_config,
        unpack,
    )

    props = {"object_key": {"type": "string", "minLength": 1}}
    schema = {
        "versions": [
            {"contract": {"inputs": [{"payload_schema": {"properties": props}}]}}
        ]
    }
    check_config(schema)
    props["object_key"]["default"] = "local/reference"
    for value in (
        schema,
        {"object_key": "local/reference"},
        {"object_key": {"type": "string"}},
        {"accessToken": "private"},
        {"headers": {"Authorization": "Basic secret"}},
        {"endpoint": "https://user:password@example.test"},
    ):
        with pytest.raises(InvalidRequestError):
            check_config(value)
    invalid = BytesIO()
    with ZipFile(invalid, "w") as archive:
        archive.writestr(
            "manifest.json", json.dumps({"format_id": FORMAT, "files": {}})
        )
        archive.writestr("../outside.json", b"{}")
    with pytest.raises(InvalidRequestError):
        unpack(invalid.getvalue())


@pytest.mark.parametrize("destination", ["project-1", "project-2"])
def test_app_package_roundtrip(tmp_path, free_tcp_port, monkeypatch, destination):
    """同项目复制及跨项目导入后，在新实例回读五种协议的输出。"""
    from contextlib import ExitStack, closing

    from starlette.requests import Request

    from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
        build_workflow_runtime_service,
    )
    from backend.service.infrastructure.integrations.local_shared_memory.local_shared_memory_trigger_adapter import (
        LocalSharedMemoryTriggerAdapter,
    )
    from tests.test_workflow_trigger_mailbox_supervisor import (
        WorkflowTriggerEventRequestV1,
        WorkflowTriggerMailboxClient,
        _build_pool,
        _build_supervisor,
        _wait_response,
    )

    client, factory, storage = _create_runtime_api_client(
        tmp_path, database_name="packages.db", enable_local_buffer_broker=False
    )
    headers = build_test_headers(scopes="workflows:read,workflows:write")
    try:
        with client, _build_pool(tmp_path) as pool, ExitStack() as cleanup:
            runtime_service = build_workflow_runtime_service(
                Request({"type": "http", "app": client.app})
            )
            mailbox = _build_supervisor(tmp_path, pool, runtime_service)
            cleanup.callback(mailbox.close)
            adapter = LocalSharedMemoryTriggerAdapter(mailbox_supervisor=mailbox)
            monkeypatch.setitem(
                client.app.state.trigger_source_supervisor.adapters,
                "local-shared-memory",
                adapter,
            )
            template, app = _save_example_documents(
                client=client,
                dataset_storage=storage,
                example_name="dataset_export_submit",
            )
            # 借用示例的值输入构造只回传数据的流程，避免实际提交导出任务。
            from backend.service.application.workflows.workflow_service import (
                LocalWorkflowJsonService,
            )

            docs = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            raw = template.model_dump(mode="json")
            raw["nodes"] = raw["nodes"][:1]
            raw["nodes"][0]["node_type_id"] = "core.io.template-input.value"
            raw["edges"] = []
            raw["template_outputs"][0].update(
                payload_type_id="value.v1",
                source_node_id="request_payload_input",
                source_port="value",
            )
            docs.save_template(
                project_id="project-1", template=type(template).model_validate(raw)
            )
            raw = app.model_dump(mode="json")
            raw["bindings"][1]["config"]["payload_type_id"] = "value.v1"
            docs.save_application(
                project_id="project-1", application=type(app).model_validate(raw)
            )

            def export(**selection):
                preview = ok(
                    client.post(
                        PACKAGES + "/export/preview",
                        headers=headers,
                        json={"application_id": app.application_id},
                    )
                )
                response = client.post(
                    PACKAGES + "/export",
                    headers=headers,
                    json={
                        "application_id": app.application_id,
                        "revision": preview["revision"],
                        **selection,
                    },
                )
                assert response.status_code == 200, response.text[:500]
                return response.content

            draft = export()
            assert len(ZipFile(BytesIO(draft)).namelist()) == 3
            assert not ok(
                client.post(
                    PACKAGES + "/import/preview",
                    headers=headers,
                    files={"package": ("draft.zip", draft)},
                )
            )["issues"]
            invalid = BytesIO()
            with ZipFile(BytesIO(draft)) as source, ZipFile(invalid, "w") as target:
                for path in source.namelist():
                    target.writestr(
                        path,
                        source.read(path)
                        + (b" " if path == "application.json" else b""),
                    )
            assert (
                client.post(
                    PACKAGES + "/import/preview",
                    headers=headers,
                    files={"package": ("bad.zip", invalid.getvalue())},
                ).status_code
                == 400
            )
            vid = _publish_current_draft(
                client=client,
                headers=headers,
                application_id=app.application_id,
                release_notes="baseline",
            )
            runtime = ok(
                client.post(
                    ROOT + "/app-runtimes",
                    headers=headers,
                    json={"project_id": "project-1", "workflow_app_version_id": vid},
                )
            )
            for n in range(2):
                ok(
                    client.post(
                        ROOT + "/trigger-sources",
                        headers=headers,
                        json={
                            "trigger_source_id": f"test-source-{n}",
                            "project_id": "project-1",
                            "display_name": f"入口 {n}",
                            "workflow_runtime_id": runtime["workflow_runtime_id"],
                            "trigger_kind": "zeromq-topic",
                            "submit_mode": "sync",
                            "transport_config": {
                                "bind_endpoint": f"tcp://127.0.0.1:{59001 + n}"
                            },
                            "result_mapping": {"result_bindings": ["submission_body"]},
                            "input_binding_mapping": {
                                "request_payload": {"source": "payload.input"}
                            },
                        },
                    )
                )
            ok(
                client.post(
                    ROOT + "/trigger-sources",
                    headers=headers,
                    json={
                        "trigger_source_id": "test-source-2",
                        "project_id": "project-1",
                        "display_name": "本机结构化事件",
                        "workflow_runtime_id": runtime["workflow_runtime_id"],
                        "trigger_kind": "local-shared-memory",
                        "submit_mode": "sync",
                        "transport_config": {},
                        "result_mapping": {"result_bindings": ["submission_body"]},
                        "input_binding_mapping": {
                            "request_payload": {
                                "source": "payload.input",
                                "payload_type_id": "value.v1",
                            }
                        },
                    },
                )
            )
            folder = tmp_path / "incoming"
            folder.mkdir()
            for index, (kind, transport, binding) in enumerate(
                (
                    (
                        "directory-poll",
                        {
                            "directory_path": str(folder),
                            "extensions": ["png"],
                            "scan_interval_seconds": 0.05,
                            "min_stable_age_seconds": 0.0,
                        },
                        {"source": "payload.files_value"},
                    ),
                    (
                        "directory-watch",
                        {
                            "directory_path": str(folder),
                            "extensions": ["png"],
                            "min_trigger_interval_seconds": 1.0,
                        },
                        {"source": "payload.directory_event_value"},
                    ),
                    (
                        "plc-register",
                        {
                            "host": "127.0.0.1",
                            "port": 502,
                            "register_address": "00001",
                            "data_type": "bool",
                            "poll_interval_ms": 30,
                        },
                        {"value": {"value": "coil-ok"}},
                    ),
                ),
                3,
            ):
                ok(
                    client.post(
                        ROOT + "/trigger-sources",
                        headers=headers,
                        json={
                            "trigger_source_id": f"test-source-{index}",
                            "project_id": "project-1",
                            "display_name": kind,
                            "workflow_runtime_id": runtime["workflow_runtime_id"],
                            "trigger_kind": kind,
                            "submit_mode": "async",
                            "transport_config": transport,
                            "result_mapping": {}
                            if kind == "directory-watch"
                            else {"result_bindings": ["submission_body"]},
                            "match_rule": {
                                "operator": "eq",
                                "expected_value": True,
                                "trigger_mode": "enter-match",
                            }
                            if kind == "plc-register"
                            else {},
                            "default_execution_metadata": {
                                "workflow_run_record_mode": "full",
                                "retain_outputs_enabled": True,
                            },
                            "input_binding_mapping": {"request_payload": binding},
                        },
                    )
                )
            content = export()
            assert b"test-source-0" not in content and vid.encode() not in content
            assert "triggers/trigger-2.json" in ZipFile(BytesIO(content)).namelist()
            selected = export(triggers=["trigger-2"])
            assert b"59002" in selected and b"59001" not in selected

            target = PACKAGES.replace("project-1", destination)

            def send(path, options=None, blob=content):
                return client.post(
                    target + path,
                    headers={**headers, "Idempotency-Key": "round-trip"},
                    files={"package": ("demo.zip", blob, "application/zip")},
                    data={"options": json.dumps(options)} if options else {},
                )

            assert send("/import/preview", blob=b"broken").status_code == 400
            report = ok(send("/import/preview"))
            assert len(report["issues"]) == 2, report["issues"]
            assert report["display_name"].endswith("副本") == (destination == "project-1")
            opts = {"display_name": "恢复应用", "triggers": report["triggers"]}
            source_folder = folder
            folder = tmp_path / "target-input"
            folder.mkdir()
            for item in opts["triggers"]:
                if item["trigger_kind"] in ("directory-watch", "directory-poll"):
                    item["transport_config"]["directory_path"] = str(folder)
            for n, item in enumerate(opts["triggers"][:2]):
                item["transport_config"]["bind_endpoint"] = (
                    f"tcp://127.0.0.1:{free_tcp_port if n == 0 else 59402}"
                )
            assert not ok(send("/import/validate", opts))["issues"]
            from backend.service.application.workflows.app_package_archive import (
                pack,
                unpack,
            )

            missing_pack = unpack(content)
            missing_pack.dependencies["version-1"].append(
                {"kind": "pack", "name": "example.missing", "version": "1.0.0", "sha256": "a" * 64}
            )
            for route in ("/import/preview", "/import/validate"):
                report = ok(send(route, opts, pack(missing_pack)))
                assert any(
                    issue["key"] == "version-1"
                    and "example.missing 1.0.0" in issue["message"]
                    and "启用" in issue["message"]
                    for issue in report["issues"]
                )

            legacy = unpack(content)
            legacy.dependencies["version-1"][0]["version"] = "0.1.0"
            old = pack(legacy)
            result = ok(send("/import/validate", opts, old))
            assert [i["key"] for i in result["issues"]] == ["nodes"]
            approved = {**opts, "accepted_node_changes": result["node_change_id"]}
            assert not ok(send("/import/validate", approved, old))["issues"]
            legacy.dependencies["version-1"][0]["version"] = "0.1.1"
            assert ok(send("/import/validate", approved, pack(legacy)))["issues"]
            legacy.versions[0].contract["inputs"] = []
            invalid = ok(send("/import/validate", approved, pack(legacy)))
            assert any("契约" in i["message"] for i in invalid["issues"])
            result = ok(send("/import", opts))
            assert ok(send("/import", opts)) == result
            assert (
                ok(client.get(target + "/imports/round-trip", headers=headers))
                == result
            )
            assert len(result["triggers"]) == 6 and result["state"] == "completed"
            for tid in result["triggers"].values():
                source = ok(
                    client.get(ROOT + "/trigger-sources/" + tid, headers=headers)
                )
                assert source["workflow_runtime_id"] == result["runtimes"]["runtime-1"]
                assert source["project_id"] == destination
                assert not source["enabled"] and source["observed_state"] == "stopped"
            assert send("/import", {**opts, "display_name": "other"}).status_code == 409
            import zmq

            rid = result["runtimes"]["runtime-1"]
            tid = result["triggers"]["trigger-1"]
            rt_url = ROOT + "/app-runtimes/" + rid
            trig_url = ROOT + "/trigger-sources/" + tid
            ok(client.post(rt_url + "/start", headers=headers))
            try:
                ok(client.post(trig_url + "/enable", headers=headers))
                try:
                    with closing(zmq.Context.instance().socket(zmq.REQ)) as sock:
                        sock.linger = 0
                        sock.rcvtimeo = 10000
                        sock.connect(
                            opts["triggers"][0]["transport_config"]["bind_endpoint"]
                        )
                        sock.send_json(
                            {"payload": {"input": {"value": {"echo": "package-ok"}}}}
                        )
                        reply = sock.recv_multipart()
                        assert b"package-ok" in b"".join(reply), reply
                finally:
                    ok(client.post(trig_url + "/disable", headers=headers))
                local_id = result["triggers"]["trigger-3"]
                local_url = ROOT + "/trigger-sources/" + local_id
                ok(client.post(local_url + "/enable", headers=headers))
                try:
                    generation = adapter.get_health(trigger_source_id=local_id)[
                        "route_generation"
                    ]
                    with WorkflowTriggerMailboxClient(buffers_root=tmp_path) as local:
                        event = WorkflowTriggerEventRequestV1(
                            trigger_source_id=local_id,
                            event_id="check-import",
                            payload={"input": {"value": {"echo": "shared-ok"}}},
                        )
                        identity = local.claim_event(
                            timeout_ms=5000,
                            route_generation=generation,
                            event_payload=event.model_dump_json().encode(),
                        )
                        reply = _wait_response(mailbox, local, identity)
                        assert b"shared-ok" in reply.payload, reply.payload
                        local.acknowledge(identity=identity)
                        mailbox.process_once()
                finally:
                    ok(client.post(local_url + "/disable", headers=headers))
                _check_async_triggers(
                    client, headers, folder, runtime_service, rid, result, monkeypatch, destination
                )
                assert not any(source_folder.iterdir())
            finally:
                ok(client.post(rt_url + "/stop", headers=headers))
    finally:
        factory.engine.dispose()


def _check_async_triggers(
    client, headers, folder, runtime_service, rid, result, monkeypatch, destination
):
    """在导入后手动启用目录触发及模拟线圈，核对真实工作流返回值。"""
    from time import monotonic, sleep
    from unittest.mock import Mock

    from backend.service.infrastructure.integrations.modbus import (
        ModbusBitsReadResponse,
    )
    from tests.test_workflow_trigger_source_components import (
        _wait_for_directory_watch_adapter_running,
    )

    plc = Mock()

    def read_coils(*args, **kwargs):
        # 首轮未命中，第二轮进入匹配状态，符合默认不触发初始值的现场语义。
        return ModbusBitsReadResponse(
            bits=[plc.return_value.read_coils.call_count > 1],
            address=0,
            count=1,
            dev_id=1,
            transaction_id=1,
            function_code=1,
            retries=0,
        )

    plc.return_value.read_coils.side_effect = read_coils
    monkeypatch.setattr(
        "backend.service.infrastructure.integrations.modbus.plc_register_trigger_adapter.ProjectModbusTcpClient",
        plc,
    )

    def runs():
        return runtime_service.list_workflow_runs(
            project_id=destination, workflow_runtime_id=rid
        )[0]

    for n, expected in enumerate(("poll.png", "watch.png", "coil-ok"), 4):
        tid = result["triggers"][f"trigger-{n}"]
        url = ROOT + "/trigger-sources/" + tid
        previous = {r.workflow_run_id for r in runs()}
        ok(client.post(url + "/enable", headers=headers))
        try:
            if n == 5:
                _wait_for_directory_watch_adapter_running(
                    client.app.state.trigger_source_supervisor.adapters[
                        "directory-watch"
                    ],
                    tid,
                )
            if n < 6:
                (folder / expected).write_bytes(b"test")
            deadline = monotonic() + 7
            while monotonic() < deadline:
                completed = [
                    r
                    for r in runs()
                    if r.workflow_run_id not in previous and r.finished_at
                ]
                if completed:
                    break
                sleep(0.05)
            if not completed:
                detail = ok(client.get(url, headers=headers))
                health = client.app.state.trigger_source_supervisor.adapters[
                    detail["trigger_kind"]
                ].get_health(trigger_source_id=tid)
                raise AssertionError(
                    f"{expected} {health} {[(r.state, r.error_message) for r in runs()]}"
                )
            assert completed[0].state == "succeeded", completed[0].error_message
            finished = runtime_service.get_workflow_run(completed[0].workflow_run_id)
            assert expected in str(
                finished.template_outputs["submission_body"]["value"]
            ), finished.template_outputs
        finally:
            ok(client.post(url + "/disable", headers=headers))


def test_multiple_versions_and_failure_recovery(tmp_path, monkeypatch):
    """跨项目恢复实际运行版本、五类入口、独立草稿和失败补偿。"""
    from backend.service.application.errors import InvalidRequestError
    from backend.service.application.workflows.trigger_sources.trigger_source_service import (
        WorkflowTriggerSourceService,
    )
    from backend.service.application.workflows.workflow_service import (
        LocalWorkflowJsonService,
    )

    client, factory, storage = _create_runtime_api_client(
        tmp_path, database_name="multi.db", enable_local_buffer_broker=False
    )
    headers = build_test_headers(scopes="*")
    try:
        with client:
            _, app = _save_example_documents(
                client=client,
                dataset_storage=storage,
                example_name="dataset_export_submit",
            )
            service = LocalWorkflowJsonService(
                dataset_storage=storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            # 不接管本机运行中的共享内存 Broker，仅测试适配器存在时的禁用配置恢复。
            from unittest.mock import Mock

            from backend.service.infrastructure.integrations.local_shared_memory.local_shared_memory_trigger_adapter import (
                LocalSharedMemoryTriggerAdapter,
            )

            mailbox = Mock()
            adapter = LocalSharedMemoryTriggerAdapter(mailbox_supervisor=mailbox)
            monkeypatch.setitem(
                client.app.state.trigger_source_supervisor.adapters,
                "local-shared-memory",
                adapter,
            )
            from backend.service.domain.deployments.deployment_instance import (
                DeploymentInstance,
            )
            from backend.service.domain.models.model_input_spec import (
                SpatialSize,
                build_yolo_model_input_spec,
            )
            from backend.service.domain.models.model_records import Model, ModelVersion
            from backend.service.infrastructure.db.unit_of_work import (
                SqlAlchemyUnitOfWork,
            )

            unit = SqlAlchemyUnitOfWork(factory.create_session())
            try:
                for key, project, task in (
                    ("old", "project-1", "detection"),
                    ("new", "project-2", "detection"),
                    ("bad", "project-2", "classification"),
                ):
                    unit.models.save_model(
                        Model(
                            "model-" + key, project, "model " + key, "yolo11", task, "s"
                        )
                    )
                    unit.models.save_model_version(
                        ModelVersion(
                            "mv-" + key,
                            "model-" + key,
                            "training-output",
                            metadata={"category_names": ["object"], "model_input_spec": build_yolo_model_input_spec(
                                spatial_size=SpatialSize(width=640, height=640), task_type=task).to_payload()},
                        )
                    )
                    unit.deployments.save_deployment_instance(
                        DeploymentInstance(
                            "deploy-" + key, project, "model-" + key, "mv-" + key
                        )
                    )
                unit.commit()
            finally:
                unit.close()
            app = app.model_copy(
                update={
                    "metadata": {**app.metadata, "deployment_instance_id": "deploy-old"}
                }
            )

            def save(name):
                service.save_application(
                    project_id="project-1",
                    application=app.model_copy(update={"display_name": name}),
                )

            ids = []
            for i in range(2):
                save(f"发布快照 {i}")
                version = _publish_current_draft(
                    client=client,
                    headers=headers,
                    application_id=app.application_id,
                    release_notes=f"line {i}",
                )
                rt = ok(
                    client.post(
                        ROOT + "/app-runtimes",
                        headers=headers,
                        json={
                            "project_id": "project-1",
                            "workflow_app_version_id": version,
                            "display_name": f"工位 {i}",
                        },
                    )
                )
                ids.append(rt["workflow_runtime_id"])
            save("独立草稿")
            protocols = {
                "directory-poll": {"directory_path": str(tmp_path)},
                "directory-watch": {"directory_path": str(tmp_path)},
                "plc-register": {
                    "driver": "modbus-tcp",
                    "host": "127.0.0.1",
                    "port": 502,
                    "unit_id": 1,
                    "register_address": "00001",
                    "data_type": "bool",
                    "poll_interval_ms": 50,
                },
                "local-shared-memory": {},
                "zeromq-topic": {"bind_endpoint": "tcp://127.0.0.1:59883"},
            }
            for n, (kind, transport) in enumerate(protocols.items()):
                ok(
                    client.post(
                        ROOT + "/trigger-sources",
                        headers=headers,
                        json={
                            "trigger_source_id": f"src-{n}",
                            "project_id": "project-1",
                            "display_name": kind,
                            "workflow_runtime_id": ids[n % 2],
                            "trigger_kind": kind,
                            "submit_mode": "sync" if n == 3 else "async",
                            "transport_config": transport,
                            "match_rule": {
                                "operator": "eq",
                                "expected_value": True,
                                "trigger_mode": "enter-match",
                            }
                            if n == 2
                            else {},
                            "input_binding_mapping": {
                                "request_payload": {"source": "payload.input"}
                            },
                        },
                    )
                )
            preview = ok(
                client.post(
                    PACKAGES + "/export/preview",
                    headers=headers,
                    json={"application_id": app.application_id},
                )
            )
            selection = {
                "application_id": app.application_id,
                "revision": preview["revision"],
            }
            response = client.post(
                PACKAGES + "/export", headers=headers, json=selection
            )
            assert response.is_success, response.text
            save("草稿已变化")
            assert (
                client.post(
                    PACKAGES + "/export", headers=headers, json=selection
                ).status_code
                == 409
            )
            target = PACKAGES.replace("project-1", "project-2")
            files = {"package": ("test.zip", response.content)}
            report = ok(
                client.post(target + "/import/preview", headers=headers, files=files)
            )
            assert report["display_name"] == "独立草稿"
            assert b"deploy-old" not in response.content
            assert len(report["issues"]) == 2, report["issues"]
            (resource,) = report["resources"]
            (option,) = resource["options"]
            assert "model new" in option["label"] and option["value"] != "deploy-new"
            opts = {
                "display_name": "重建草稿",
                "triggers": report["triggers"],
                "mappings": {resource["key"]: option["value"]},
            }
            opts["triggers"][-1]["transport_config"]["bind_endpoint"] = (
                "tcp://127.0.0.1:59884"
            )
            with monkeypatch.context() as m:
                m.delitem(
                    client.app.state.trigger_source_supervisor.adapters,
                    "local-shared-memory",
                )
                missing = ok(
                    client.post(
                        target + "/import/validate",
                        headers=headers,
                        files=files,
                        data={"options": json.dumps(opts)},
                    )
                )
                assert any("未启用" in row["message"] for row in missing["issues"])
            folder = tmp_path / "target"
            opts["triggers"][0]["transport_config"]["directory_path"] = str(folder)
            invalid = ok(
                client.post(
                    target + "/import/validate",
                    headers=headers,
                    files=files,
                    data={"options": json.dumps(opts)},
                )
            )
            assert any("目录" in row["message"] for row in invalid["issues"])
            folder.mkdir()

            def submit():
                return client.post(
                    target + "/import",
                    headers={**headers, "Idempotency-Key": "multi"},
                    files=files,
                    data={"options": json.dumps(opts)},
                )

            with monkeypatch.context() as m:
                original = WorkflowTriggerSourceService.create_trigger_source

                def interrupt(self, request, **kwargs):
                    if request.trigger_kind == "plc-register":
                        raise InvalidRequestError("模拟中断")
                    return original(self, request, **kwargs)

                m.setattr(
                    WorkflowTriggerSourceService, "create_trigger_source", interrupt
                )
                assert submit().status_code == 400
                assert not service.list_applications(project_id="project-2")
                assert (
                    ok(client.get(target + "/imports/multi", headers=headers))["state"]
                    == "failed"
                )
                # 模拟服务在异常处理前退出，保留导入中日志和已经创建的资源。
                from backend.service.application.workflows import app_package_operations

                m.setattr(app_package_operations, "recover", lambda *args: None)
                assert submit().status_code == 400
                assert service.list_applications(project_id="project-2")
                assert (
                    ok(client.get(target + "/imports/multi", headers=headers))["state"]
                    == "importing"
                )
            m_state = client.app.state
            monkeypatch.setattr(
                m_state, "settings", m_state.backend_service_settings, raising=False
            )
            app_package_operations.recover_pending_imports(m_state)
            assert not service.list_applications(project_id="project-2")
            assert (
                ok(client.get(target + "/imports/multi", headers=headers))["state"]
                == "failed"
            )
            result = ok(submit())
            assert (
                service.get_application(
                    project_id="project-2", application_id=result["application_id"]
                ).application.metadata["deployment_instance_id"]
                == "deploy-new"
            )
            assert (
                len(result["versions"]) == 2
                and len(result["runtimes"]) == 2
                and len(result["triggers"]) == 5
            )
            after = ok(
                client.post(
                    target + "/export/preview",
                    headers=headers,
                    json={"application_id": result["application_id"]},
                )
            )
            assert after["display_name"] == "重建草稿"
            assert {rt["display_name"]: rt["version"] for rt in after["runtimes"]} == {
                "工位 0": "version-1",
                "工位 1": "version-2",
            }
            for data in (preview, after):
                index = {r["key"]: r["display_name"] for r in data["runtimes"]}
                assert {
                    t["trigger_kind"]: index[t["runtime"]] for t in data["triggers"]
                } == {k: f"工位 {i % 2}" for i, k in enumerate(protocols)}
    finally:
        factory.engine.dispose()
