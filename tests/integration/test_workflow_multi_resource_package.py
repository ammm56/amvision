"""用独立 Node SDK 安装包验证完整 ZIP 中第三方数组引用的重绑。"""

import json
from dataclasses import replace
from zipfile import ZipFile

from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend

from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from tests.api_test_support import build_test_headers, create_api_test_context
from tests.test_dataset_export_api import _build_dataset_version, _seed_dataset_version
from tests.test_node_pack_workflow_execution import _change, _documents
from tests.test_workflow_app_packages import PACKAGES, ok
from tests.test_workflow_app_version_runtime import _publish_current_draft


def test_array_parent_zip(tmp_path):
    """首项错配不能被第二项覆盖，修正后只写入目标项目的标识。"""
    provider, consumer = build(tmp_path)
    with ZipFile(consumer) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        catalog = json.loads(archive.read("backend/catalog.json"))
        schema = catalog["node_definitions"][0]["parameter_schema"]
        schema["properties"] = {
            "dataset": {"type": "string", "x-amvar-resource": "dataset_id"},
            "versions": {
                "type": "array",
                "items": {"type": "string", "x-amvar-resource": "dataset_version_id"},
            },
        }
        package = build_backend(
            tmp_path / "multi.zip",
            publisher="example-tools",
            release="inspect-multi",
            manifest=manifest,
            files={
                "catalog.json": json.dumps(catalog).encode(),
                "runtime.py": archive.read("backend/runtime.py"),
            },
        )
    ctx = create_api_test_context(tmp_path, database_name="sdk.db", enable_local_buffer_broker=False)
    try:
        with ctx.client as client:
            headers = build_test_headers(scopes="*")
            client.headers.update(headers)
            _change(client, "example.gauge", provider.read_bytes(), enabled=True)
            _change(client, "example.inspect", package.read_bytes(), enabled=True)
            for name, parent in [
                ("first", "original"),
                ("second", "original"),
                ("a", "target"),
                ("b", "elsewhere"),
            ]:
                version = _build_dataset_version(dataset_version_id=name)
                sample = version.samples[0]
                image = replace(
                    sample,
                    sample_id="img-" + name,
                    annotations=(replace(sample.annotations[0], annotation_id="ann-" + name),),
                )
                _seed_dataset_version(
                    session_factory=ctx.session_factory,
                    dataset_storage=ctx.dataset_storage,
                    dataset_version=replace(
                        version,
                        project_id="project-1" if parent == "original" else "project-2",
                        dataset_id=parent,
                        samples=(image,),
                    ),
                )
            docs = LocalWorkflowJsonService(
                dataset_storage=ctx.dataset_storage,
                node_catalog_registry=client.app.state.node_catalog_registry,
            )
            graph, app = _documents()
            graph.nodes[0].parameters.update(dataset="original", versions=["first", "second"])
            docs.save_template(project_id="project-1", template=graph)
            docs.save_application(project_id="project-1", application=app)
            _publish_current_draft(
                client=client, headers=headers, application_id=app.application_id, release_notes="multi"
            )
            body = {"application_id": app.application_id}
            rev = ok(client.post(PACKAGES + "/export/preview", json=body))["revision"]
            response = client.post(PACKAGES + "/export", json={**body, "revision": rev})
            assert response.is_success, response.text
            url = PACKAGES.replace("project-1", "project-2") + "/import"
            files = {"package": ("test.zip", response.content)}
            report = ok(client.post(url + "/preview", files=files))
            mappings = {r["key"]: "target" if r["kind"] == "dataset_id" else "a" for r in report["resources"]}
            assert len(mappings) == 3

            def submit():
                return client.post(
                    url,
                    files=files,
                    headers={"Idempotency-Key": "test-array"},
                    data={"options": json.dumps({"display_name": "copy", "mappings": mappings})},
                )

            for key in [key for key, value in mappings.items() if value == "a"]:
                mappings[key] = "b"
                failed = submit()
                assert failed.status_code == 409 and "versions[" in failed.text, failed.text
                mappings[key] = "a"
            result = ok(submit())
            ref = docs.get_application(
                project_id="project-2", application_id=result["application_id"]
            ).application.template_ref
            restored = docs.get_template(
                project_id="project-2", template_id=ref.template_id, template_version=ref.template_version
            )
            assert restored.template.nodes[0].parameters == {"dataset": "target", "versions": ["a", "a"]}
    finally:
        ctx.session_factory.engine.dispose()
