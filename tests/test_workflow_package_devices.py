"""设备迁移必须取得目标确认，限制应用的点位不得静默放权。"""

import json
from pathlib import Path

import pytest

from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from tests.api_test_support import build_test_headers, create_api_test_context
from tests.test_workflow_app_packages import PACKAGES, ROOT, ok
from tests.test_workflow_app_version_runtime import _publish_current_draft
from tests.test_workflow_project_device_runtime import device_graph
from tests.workflow_device_simulation import simulated_plc


@pytest.mark.parametrize("shared", [False, True], ids=["private", "restricted"])
def test_cross_project_devices(tmp_path, shared):
    """草稿和发布版共用一次确认，回读目标设备，检查撤权和重试。"""
    ctx = create_api_test_context(
        tmp_path, database_name="transfer.db", reference_node_root=Path("custom_nodes").resolve()
    )
    headers = build_test_headers(scopes="*")
    try:
        with simulated_plc() as source, simulated_plc() as dest, ctx.client as client:
            client.headers.update(headers)
            graph, app = device_graph("probe")

            def settings(plc, address):
                return {
                    "driver": "modbus-tcp",
                    "connection": {"host": plc.host, "port": plc.port},
                    "channels": [
                        {
                            "key": "temperature",
                            "name": "采样",
                            "actions": ["read"],
                            "parameters": {"address": address},
                        }
                    ],
                }

            dev_url = ROOT + "/projects/project-2/devices/line-plc"
            if shared:
                for project, config in [("project-1", settings(source, 22)), ("project-2", settings(dest, 31))]:
                    config["channels"][0]["applications"] = [app.application_id]
                    row = ok(
                        client.put(
                            dev_url.replace("project-2", project),
                            json={**config, "name": "PLC", "device_id": "line-plc"},
                        )
                    )
            else:
                graph.nodes[0].parameters.pop("device_id")
                graph.nodes[0].parameters.update(settings(source, 22))
            docs = LocalWorkflowJsonService(
                dataset_storage=ctx.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            docs.save_template(project_id="project-1", template=graph)
            docs.save_application(project_id="project-1", application=app)
            vid = _publish_current_draft(
                client=client, headers=headers, application_id=app.application_id, release_notes="source"
            )
            ok(
                client.post(
                    ROOT + "/app-runtimes", json={"project_id": "project-1", "workflow_app_version_id": vid}
                )
            )
            body = {"application_id": app.application_id}
            rev = ok(client.post(PACKAGES + "/export/preview", json=body))["revision"]
            archive = client.post(PACKAGES + "/export", json={**body, "revision": rev})
            assert archive.is_success, archive.text
            opts = {"display_name": "副本", "mappings": {}}

            def send(route, key="probe"):
                return client.post(
                    PACKAGES.replace("project-1", "project-2") + "/import" + route,
                    files={"package": ("app.zip", archive.content)},
                    headers={"Idempotency-Key": key},
                    data={} if route == "/preview" else {"options": json.dumps(opts)},
                )

            preview = ok(send("/preview"))
            assert preview["issues"]
            app_id = preview["target_application_id"]
            assert ok(send("/preview", "other"))["target_application_id"] != app_id
            if shared:

                def select(report):
                    (resource,) = report["resources"]
                    opts["mappings"][resource["key"]] = resource["options"][0]["value"]

                select(preview)
                report = ok(send("/validate"))
                assert report["issues"] and report["required_grants"][0]["channel"] == "temperature"
                assert send("", "denied").status_code == 409
                row["channels"][0]["applications"].append(app_id)
                row = ok(client.put(dev_url, json=row))
                changed = ok(send("/validate"))
                assert changed["issues"]
                select(changed)
                assert not ok(send("/validate"))["issues"]
                assert ok(send("/validate", "other"))["issues"]
                row["channels"][0]["applications"].remove(app_id)
                row = ok(client.put(dev_url, json=row))
                assert send("").status_code == 409
                row["channels"][0]["applications"].append(app_id)
                ok(client.put(dev_url, json=row))
                select(ok(send("/validate")))
            else:
                (item,) = preview["private_devices"]
                assert len(item["locations"]) == 2
                assert send("", "denied").status_code == 409
                opts["confirmed_devices"] = {item["key"]: item["settings"]}
                assert not ok(send("/validate"))["issues"]
                opts["confirmed_devices"] = {item["key"]: settings(dest, 31)}
            assert not ok(send("/validate"))["issues"]
            result = ok(send(""))
            assert result["application_id"] == app_id
            assert ok(send(""))["runtimes"] == result["runtimes"]
            uri = ROOT + "/app-runtimes/" + result["runtimes"]["runtime-1"]
            assert ok(client.get(uri))["observed_state"] == "stopped"
            assert source.opens == dest.opens == 0
            ok(client.post(uri + "/start"))
            try:
                run = ok(client.post(uri + "/invoke?response_mode=run", json={}))
                assert run["state"] == "succeeded" and run["outputs"]["point"]["value"]["value"] == 31
                assert not source.opens and [call[4] for call in dest.calls] == [31]
            finally:
                ok(client.post(uri + "/stop"))
    finally:
        ctx.session_factory.engine.dispose()
