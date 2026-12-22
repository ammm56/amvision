"""T4/T5：共用单包的跨项目切换和两个独立安装库的执行一致性。"""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from time import monotonic, sleep
from uuid import uuid4
from zipfile import ZipFile

from amvar_node_sdk.examples.build import build
from amvar_node_sdk.packaging import build_backend
from backend.service.application.workflows.workflow_service import (
    LocalWorkflowJsonService,
)
from tests.test_node_pack_workflow_execution import (
    CONSUMER,
    PROVIDER,
    RUNTIMES,
    _change,
    _client,
    _documents,
    _replacement,
)
from tests.test_node_pack_workflow_recovery import _runtime
from tests.test_workflow_runtime_invoke_api import _build_file_metadata_application


@contextmanager
def _installed(root, provider, consumer):
    """在 root 下新建库，先尝试缺依赖安装，再单独补齐同一对 ZIP。"""
    root.mkdir()
    client, factory = _client(root)
    try:
        with client:
            missing = _change(client, CONSUMER, consumer, preview=True, enabled=True)
            assert missing["blockers"] and missing["generation"] == 0
            _change(client, PROVIDER, provider, enabled=True)
            _change(client, CONSUMER, consumer, enabled=True)
            yield client, factory
    finally:
        factory.engine.dispose()


def _publish(client, project, *, core=False):
    """在 project 发布同名消费图，core 项目只处理 JSON 文件。"""
    state = client.app.state
    service = LocalWorkflowJsonService(
        dataset_storage=state.dataset_storage,
        node_catalog_registry=state.node_catalog_registry,
    )
    template, app = (
        _build_file_metadata_application(multiple=False) if core else _documents()
    )
    app = app.model_copy(update={"metadata": {"project_id": project}})
    service.save_template(project_id=project, template=template)
    service.save_application(project_id=project, application=app)
    path = f"/api/v1/workflows/projects/{project}/applications/{app.application_id}"
    draft = client.get(path)
    assert draft.status_code == 200, draft.text
    published = client.post(
        path + "/versions",
        json={
            "expected_draft_fingerprint": draft.json()["draft_fingerprint"],
            "release_notes": project,
        },
    )
    assert published.status_code == 201, published.text
    version = published.json()["workflow_app_version_id"]
    created = client.post(
        RUNTIMES,
        json={
            "project_id": project,
            "workflow_app_version_id": version,
            "display_name": version,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["workflow_runtime_id"]


def _action(client, runtime, action):
    """执行 runtime 生命周期动作并保留错误信息。"""
    started = monotonic()
    response = client.post(f"{RUNTIMES}/{runtime}/{action}")
    elapsed = monotonic() - started
    # pytest 在失败时打印各次启动和停止耗时，按实例号关联子进程的标准错误。
    print(f"{runtime} {action} HTTP {response.status_code} {elapsed:.3f}s", flush=True)
    assert response.status_code == 200, (runtime, action, elapsed, response.text)


def _identity(factory, runtime):
    """读取 runtime 实际 Worker 身份和进程号。"""
    record = _runtime(factory, runtime)
    assert record.worker_instance_id and record.worker_process_id
    return record.worker_instance_id, record.worker_process_id


def _core(client, runtime):
    """向无关 runtime 提交可识别的真实输入。"""
    response = client.post(
        f"{RUNTIMES}/{runtime}/invoke/upload",
        params={"response_mode": "run"},
        files={
            "request_file": ("recipe.json", b'{"threshold":0.7}', "application/json")
        },
    )
    assert response.status_code == 200 and "recipe.json" in response.text, response.text


def _measure(client, runtime, expected):
    """校验 runtime 算法实际结果并返回发布摘要。"""
    path = f"{RUNTIMES}/{runtime}"
    response = client.post(path + "/invoke", json={"input_bindings": {}})
    assert response.status_code == 200, response.text
    assert f'"mm":{expected}' in response.text.replace(" ", ""), response.text
    digests = client.get(path + "/preview-snapshot").json()["package_digests"]
    assert set(digests) == {PROVIDER, CONSUMER}
    return digests


def _parallel(client, factory, shared, core, expected):
    """三个项目并发调用，核对 shared 两份锁定摘要和独立进程。"""
    assert len({_identity(factory, item)[1] for item in (*shared, core)}) == 3
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks = [pool.submit(_measure, client, item, expected) for item in shared]
        pool.submit(_core, client, core).result()
        first, second = (task.result() for task in tasks)
    assert first == second
    return first


def _gated_consumer(consumer, gate):
    """在 gate 文件存在时通知父进程并等待释放，避免用固定延时猜测预览时机。"""
    with ZipFile(consumer) as archive:
        code = archive.read("backend/runtime.py").replace(
            b"    return",
            f"""    from pathlib import Path
    from time import sleep
    gate = Path({str(gate)!r})
    if gate.exists():
        gate.with_suffix(".ready").touch()
        while gate.exists():
            request.control.checkpoint()
            sleep(0.02)
    return""".encode(),
        )
        return build_backend(
            consumer.with_name("gated.zip"),
            publisher="example-tools",
            release="gated",
            manifest=json.loads(archive.read("backend/manifest.json")),
            files={
                "catalog.json": archive.read("backend/catalog.json"),
                "runtime.py": code,
            },
        ).read_bytes()


def _preview_busy(client, gate, upgrade, baseline):
    """等待真实预览进入消费函数，确认间接依赖受锁保护，最后释放 gate。"""
    template, app = _documents()
    base = "/api/v1/workflows/preview-sessions"
    sid = client.post(
        base,
        json={
            "project_id": "project-1",
            "application_id": app.application_id,
            "editor_session_id": "test",
        },
    ).json()["session_id"]
    manager = client.app.state.workflow_preview_sessions
    session = manager.authorize(sid, None)
    sub, _ = manager.subscribe(sid, session.principal_id)
    try:
        gate.touch()
        try:
            result = client.post(
                f"{base}/{sid}/runs",
                json={
                    "template": template.model_dump(mode="json"),
                    "application": app.model_dump(mode="json"),
                    "request_id": str(uuid4()),
                    "document_revision": "r1",
                },
            )
            assert result.status_code == 202, result.text
            deadline = monotonic() + 45
            while not gate.with_suffix(".ready").exists():
                assert monotonic() < deadline and session.run["state"] in {
                    "accepted",
                    "running",
                }, session.run
                sleep(0.02)
            assert session.run["package_digests"] == baseline
            check = _change(
                client, PROVIDER, upgrade, action="upgrade", enabled=True, preview=True
            )
            assert any(
                item.get("reason") == "runtime_in_use"
                for item in check["blockers"]
                if isinstance(item, dict)
            ), check
        finally:
            gate.unlink(missing_ok=True)
        while (
            session.run["state"] in {"accepted", "running"} and monotonic() < deadline
        ):
            sleep(0.02)
        assert session.run["state"] == "succeeded", session.run
    finally:
        manager.unsubscribe(sid, sub)
        manager.release(sid, session.principal_id)


def _conflict(provider):
    """保持提供包 ID，升级算法主版本使消费方范围失效。"""
    with ZipFile(provider) as archive:
        manifest = json.loads(archive.read("backend/manifest.json"))
        manifest["version"] = "1.1.0"
        manifest["algorithms"][0]["version"] = "2.0.0"
        catalog = json.loads(archive.read("backend/catalog.json"))
        catalog["node_definitions"][0]["node_pack_version"] = "1.1.0"
        return build_backend(
            provider.with_name("conflict.zip"),
            publisher="example-tools",
            release="conflict",
            manifest=manifest,
            files={
                "catalog.json": json.dumps(catalog).encode(),
                "runtime.py": archive.read("backend/runtime.py"),
            },
        ).read_bytes()


def test_multi_project_switch_and_clean_install(tmp_path):
    """两项目逐一释放后才允许升级，第三项目保持运行，另一空库复用原件。"""
    provider, consumer = build(tmp_path / "outside")
    gate = tmp_path / "pause"
    archives = provider.read_bytes(), _gated_consumer(consumer, gate)
    projects = ("project-1", "project-2")
    with _installed(tmp_path / "first", *archives) as (client, factory):
        shared = [_publish(client, project) for project in projects]
        core = _publish(client, "project-3", core=True)
        for runtime in (*shared, core):
            _action(client, runtime, "start")
        identity = _identity(factory, core)
        baseline = _parallel(client, factory, shared, core, 42)
        upgrade = _replacement(provider)
        for index, runtime in enumerate(shared):
            busy = _change(
                client, PROVIDER, upgrade, action="upgrade", enabled=True, preview=True
            )
            assert busy["blockers"]
            assert set(busy["affected_pack_ids"]) == {PROVIDER, CONSUMER}
            assert {row["project_id"] for row in busy["impact"]["published"]} == set(
                projects
            )
            assert {
                row["runtime_id"]: row["release"] for row in busy["impact"]["runtimes"]
            } == {
                item: "stopped" if i < index else "busy_or_unconfirmed"
                for i, item in enumerate(shared)
            }
            _action(client, runtime, "stop")
        stopped = _runtime(factory, shared[0])
        assert stopped.health_summary["shutdown"]["confirmed"] is True
        _runtime(factory, shared[0], health_summary={"shutdown": {"confirmed": False}})
        try:
            incomplete = _change(
                client, PROVIDER, upgrade, action="upgrade", enabled=True, preview=True
            )
            assert incomplete["blockers"]
        finally:
            _runtime(factory, shared[0], health_summary=stopped.health_summary)
        _preview_busy(client, gate, upgrade, baseline)
        disabled = _change(client, PROVIDER, action="disable", preview=True)
        assert disabled["blockers"] and CONSUMER in disabled["affected_pack_ids"]
        conflict = _change(
            client,
            PROVIDER,
            _conflict(provider),
            action="upgrade",
            enabled=True,
            preview=True,
        )
        assert {"reason": "backend_unavailable", "node_pack_id": CONSUMER} in conflict[
            "blockers"
        ], conflict
        assert conflict["dependency_issues"] == [{
            "node_pack_id": CONSUMER, "version": "1.0.0", "code": "algorithm_version",
            "dependency": "example.double", "provider": PROVIDER,
            "required": ">=1,<2", "actual": "2.0.0", "blocking": True,
        }]
        _change(client, PROVIDER, upgrade, action="upgrade", enabled=True)
        for runtime in shared:
            rejected = client.post(f"{RUNTIMES}/{runtime}/start")
            print(f"{runtime} start-old HTTP {rejected.status_code}", flush=True)
            assert rejected.status_code == 409 and "requires_republish" in rejected.text
        updated = [_publish(client, project) for project in projects]
        for runtime in updated:
            _action(client, runtime, "start")
        changed = _parallel(client, factory, updated, core, 63)
        assert (
            changed[PROVIDER] != baseline[PROVIDER]
            and changed[CONSUMER] == baseline[CONSUMER]
        )
        for runtime in updated:
            _action(client, runtime, "stop")
        _change(
            client,
            PROVIDER,
            action="rollback",
            versions={"backend": "1.0.0"},
            enabled=True,
        )
        for runtime in shared:
            _action(client, runtime, "start")
        assert _parallel(client, factory, shared, core, 42) == baseline
        assert _identity(factory, core) == identity
        for runtime in (*shared, core):
            _action(client, runtime, "stop")
        manager = client.app.state.workflow_runtime_worker_manager
        for runtime in (*shared, *updated, core):
            assert not manager.is_runtime_available(runtime)
            assert not manager.list_execution_token_run_ids(runtime)
            assert not manager.list_async_run_ids(runtime)
    with _installed(tmp_path / "second", *archives) as (client, factory):
        runtime = _publish(client, projects[0])
        _action(client, runtime, "start")
        assert _measure(client, runtime, 42) == baseline
        _action(client, runtime, "stop")
