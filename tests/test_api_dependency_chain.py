"""FastAPI 依赖注入链最小行为测试。"""

from __future__ import annotations

import json
import mimetypes
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.service.api.app import create_app
from backend.service.api.bootstrap import BackendServiceBootstrap
from backend.service.api.rest.v1.routes.system import diagnostics
from backend.service.api.rest.v1.routes.system.config import build_system_config_payload
from backend.service.application.local_buffers.broker_settings import (
    LocalBufferBrokerSettings,
)
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.settings import (
    BackendServiceAppSettings,
    BackendServiceAuthConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceQueueConfig,
    BackendServiceSettings,
    BackendServiceStaticAccessTokenConfig,
    BackendServiceZeroMqTriggerConfig,
    get_backend_service_settings,
)
from backend.version import BACKEND_VERSION
from tests.api_test_support import (
    build_bearer_headers,
    build_test_headers,
    create_api_test_context,
    issue_test_user_token,
)


def test_health_route_returns_request_id_header(tmp_path: Path) -> None:
    """验证健康检查接口会透传 request_id。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            mailbox_supervisor = client.app.state.workflow_trigger_mailbox_supervisor
            assert mailbox_supervisor is not None
            assert mailbox_supervisor.build_status()["running"] is True
            assert (
                "local-shared-memory"
                in client.app.state.trigger_source_supervisor.adapters
            )
            response = client.get(
                "/api/v1/system/health", headers={"x-request-id": "request-1"}
            )
    finally:
        session_factory.engine.dispose()

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "request-1"
    assert response.json()["request_id"] == "request-1"
    assert response.json()["local_buffer_broker"]["enabled"] is True
    assert response.json()["local_buffer_broker"]["state"] == "healthy"


def test_me_route_requires_principal(tmp_path: Path) -> None:
    """验证需要鉴权的接口在缺少主体时返回统一 401。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            response = client.get("/api/v1/system/me")
    finally:
        session_factory.engine.dispose()

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"


def test_me_route_reads_principal_from_default_user_token(tmp_path: Path) -> None:
    """验证默认本地用户的 Bearer token 会被鉴权依赖解析。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            response = client.get(
                "/api/v1/system/me",
                headers=build_test_headers(scopes="system:read,datasets:write"),
            )
    finally:
        session_factory.engine.dispose()

    assert response.status_code == 200
    assert response.json()["username"] == "amvar"
    assert response.json()["display_name"] == "amvar"
    assert response.json()["auth_source"] == "bearer-token"
    assert response.json()["auth_credential_kind"] == "user-token"
    assert response.json()["scopes"] == ["*"]


def test_database_route_checks_scope_and_uses_unit_of_work(tmp_path: Path) -> None:
    """验证数据库接口会执行 scope 检查并通过 Unit of Work 访问数据库。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            denied_token = issue_test_user_token(
                session_factory,
                username="db-reader",
                scopes=("datasets:read",),
            )
            denied_response = client.get(
                "/api/v1/system/database",
                headers=build_bearer_headers(denied_token),
            )
            allowed_response = client.get(
                "/api/v1/system/database",
                headers=build_test_headers(scopes="system:read"),
            )
    finally:
        session_factory.engine.dispose()

    assert denied_response.status_code == 403
    assert denied_response.json()["error"]["code"] == "permission_denied"
    assert allowed_response.status_code == 200
    assert allowed_response.json()["database"] == "reachable"
    assert allowed_response.json()["scalar"] == 1


def test_system_config_route_returns_resolved_backend_config(tmp_path: Path) -> None:
    """验证系统配置接口返回当前进程已解析配置。"""

    client, session_factory = _create_test_client(tmp_path)
    try:
        with client:
            denied_token = issue_test_user_token(
                session_factory,
                username="config-denied",
                scopes=("datasets:read",),
            )
            denied_response = client.get(
                "/api/v1/system/config",
                headers=build_bearer_headers(denied_token),
            )
            allowed_response = client.get(
                "/api/v1/system/config",
                headers=build_test_headers(scopes="system:read"),
            )
    finally:
        session_factory.engine.dispose()

    assert denied_response.status_code == 403
    assert denied_response.json()["error"]["code"] == "permission_denied"
    assert allowed_response.status_code == 200
    payload = allowed_response.json()
    assert payload["format_id"] == "amvision.backend-service-config.v1"
    assert payload["metadata"]["source"] == "runtime-resolved"
    local_buffer_config = payload["config"]["local_buffer_broker"]
    assert local_buffer_config["arena_id"] == "local-buffer-main"
    assert local_buffer_config["arena_size_bytes"] == 16 * 1024 * 1024
    assert local_buffer_config["min_block_size_bytes"] == 1024 * 1024
    assert local_buffer_config["max_allocation_bytes"] == 8 * 1024 * 1024
    assert "pools" not in local_buffer_config


def test_system_config_payload_redacts_sensitive_config_values() -> None:
    """验证系统配置快照不会暴露明文 token 和数据库密码。"""

    settings = BackendServiceSettings(
        auth=BackendServiceAuthConfig(
            mode="static-bearer",
            static_tokens=[
                BackendServiceStaticAccessTokenConfig(
                    token="secret-static-token",
                    principal_id="service-account-1",
                    scopes=["system:read"],
                )
            ],
        ),
        database=BackendServiceDatabaseConfig(
            url="postgresql://amvision:secret-db-password@127.0.0.1/amvision",
        ),
        local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
    )

    payload = build_system_config_payload(settings)

    assert payload["auth"]["static_tokens"][0]["token"] == "***"
    assert payload["database"]["url"] == "postgresql://amvision:***@127.0.0.1/amvision"
    assert "secret-static-token" not in json.dumps(payload)
    assert "secret-db-password" not in json.dumps(payload)


def test_diagnostics_route_requires_auth_read_and_returns_system_summary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证系统诊断接口需要 auth:read 并返回设置页依赖的摘要字段。"""

    monkeypatch.chdir(tmp_path)
    device_probe_calls = []
    original_device_probe = diagnostics.build_device_diagnostics

    def collect_devices():
        device_probe_calls.append(True)
        return original_device_probe()

    def check_runtime_imports(dependencies):
        for dependency in dependencies:
            if dependency["import_name"] == "torch":
                dependency["import_status"] = "passed"

    monkeypatch.setattr(diagnostics, "_check_runtime_imports", check_runtime_imports)
    monkeypatch.setattr(diagnostics, "build_device_diagnostics", collect_devices)
    client, session_factory = _create_test_client(
        tmp_path, enable_local_buffer_broker=False
    )
    try:
        with client:
            denied_token = issue_test_user_token(
                session_factory,
                username="diagnostics-denied",
                scopes=("datasets:read",),
            )
            denied_response = client.get(
                "/api/v1/system/diagnostics",
                headers=build_bearer_headers(denied_token),
            )
            allowed_response = client.get(
                "/api/v1/system/diagnostics",
                headers=build_test_headers(scopes="auth:read"),
            )
            probed_response = client.get(
                "/api/v1/system/diagnostics?probe_imports=true&include_devices=false",
                headers=build_test_headers(scopes="auth:read"),
            )
    finally:
        session_factory.engine.dispose()

    assert denied_response.status_code == 403
    assert denied_response.json()["error"]["code"] == "permission_denied"
    assert allowed_response.status_code == 200
    payload = allowed_response.json()
    assert payload["request_id"]
    assert payload["about"]["app_name"]
    assert payload["about"]["app_version"] == BACKEND_VERSION
    assert payload["about"]["license"] == "PolyForm Noncommercial License 1.0.0"
    assert payload["about"]["license_spdx"] == "PolyForm-Noncommercial-1.0.0"
    assert payload["about"]["license_documents"] == {
        "original": "LICENSE",
        "translation_zh_cn": "LICENSE.zh-CN",
        "notice": "NOTICE",
        "commercial": "COMMERCIAL_LICENSE.md",
    }
    assert payload["system"]["working_directory"]
    assert payload["devices"]["host"]["system"]
    assert payload["devices"]["host"]["os_platform"]
    assert payload["devices"]["host"]["os_name"]
    assert payload["devices"]["host"]["hostname"]
    assert payload["devices"]["cpu"]["available"] is True
    assert payload["python_runtime"]["executable"]
    assert all("import_status" not in item for item in payload["python_runtime"]["dependencies"])
    assert probed_response.status_code == 200
    assert probed_response.json()["devices"] == {}
    assert len(device_probe_calls) == 1
    probed = probed_response.json()["python_runtime"]["dependencies"]
    assert next(item for item in probed if item["import_name"] == "torch")["import_status"] == "passed"
    assert payload["services"]["database"]["status"] == "ok"
    assert payload["services"]["zeromq"]["status"] == "available"
    assert payload["services"]["backend_worker"]["health"] == "offline"
    assert payload["services"]["backend_worker"]["reason"] == "active_topology_missing"
    assert "task_manager" not in payload["services"]
    assert payload["services"]["zeromq"]["available"] is True
    assert payload["services"]["zeromq"]["adapter_configured"] is True
    assert payload["services"]["local_buffer_broker"]["enabled"] is False
    assert "amvision-default-user-token" not in json.dumps(payload)


def test_app_startup_initializes_missing_database_tables(tmp_path: Path) -> None:
    """验证 FastAPI 应用启动时会初始化缺失的数据表。"""

    database_path = tmp_path / "startup.db"
    session_factory = SessionFactory(
        DatabaseSettings(url=f"sqlite:///{database_path.as_posix()}")
    )
    try:
        settings = BackendServiceSettings(
            database=BackendServiceDatabaseConfig(
                url=f"sqlite:///{database_path.as_posix()}"
            ),
            local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
        )
        with TestClient(create_app(settings=settings, session_factory=session_factory)):
            pass

        connection = sqlite3.connect(database_path)
        try:
            table_names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        finally:
            connection.close()

        assert "dataset_imports" in table_names
        assert "dataset_exports" in table_names
        assert "dataset_versions" in table_names
        assert "models" in table_names
        assert "model_files" in table_names
        assert "tasks" in table_names
        assert "task_attempts" in table_names
        assert "task_events" in table_names
        assert "resource_profiles" in table_names
    finally:
        session_factory.engine.dispose()


def test_create_app_uses_explicit_backend_service_settings(tmp_path: Path) -> None:
    """验证 create_app 会使用显式传入的统一配置。"""

    storage_root = tmp_path / "files"
    settings = BackendServiceSettings(
        app=BackendServiceAppSettings(
            app_name="amvision test-service",
            app_version="0.2.0",
        ),
        database=BackendServiceDatabaseConfig(
            url=f"sqlite:///{(tmp_path / 'explicit.db').as_posix()}"
        ),
        dataset_storage=BackendServiceDatasetStorageConfig(root_dir=str(storage_root)),
        queue=BackendServiceQueueConfig(root_dir=str(tmp_path / "queue-root")),
    )

    application = create_app(settings=settings)
    try:
        assert application.title == "amvision test-service"
        assert application.version == "0.2.0"
        assert application.state.backend_service_settings == settings
        assert application.state.dataset_storage.root_dir == storage_root.resolve()
        assert (
            application.state.queue_backend.root_dir
            == (tmp_path / "queue-root").resolve()
        )
        assert not hasattr(application.state, "background_task_manager_host")
    finally:
        application.state.session_factory.engine.dispose()


def test_create_app_mounts_frontend_static_files_with_spa_fallback(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证存在前端构建产物时会挂载静态资源并保留单页应用路由回退。"""

    frontend_dir = tmp_path / "frontend"
    frontend_dir.mkdir(parents=True, exist_ok=True)
    (frontend_dir / "index.html").write_text(
        "<html><body>amvision frontend</body></html>\n", encoding="utf-8"
    )
    (frontend_dir / "assets").mkdir(parents=True, exist_ok=True)
    (frontend_dir / "assets" / "app.js").write_text(
        "console.log('app');\n", encoding="utf-8"
    )
    (frontend_dir / "assets" / "style.css").write_text(
        "body { color: #111; }\n", encoding="utf-8"
    )

    # 模拟现场 Windows 机器把 .js 注册成 text/plain 的情况，服务端应在挂载前修正。
    mimetypes.add_type("text/plain", ".js", strict=True)
    mimetypes.add_type("text/plain", ".js", strict=False)

    monkeypatch.chdir(tmp_path)

    settings = BackendServiceSettings(
        database=BackendServiceDatabaseConfig(
            url=f"sqlite:///{(tmp_path / 'frontend-static.db').as_posix()}"
        ),
        dataset_storage=BackendServiceDatasetStorageConfig(
            root_dir=str(tmp_path / "files")
        ),
        queue=BackendServiceQueueConfig(root_dir=str(tmp_path / "queue-root")),
        local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
        zeromq_trigger=BackendServiceZeroMqTriggerConfig(
            buffer_ttl_seconds=330.0,
            buffer_ttl_safety_margin_seconds=30.0,
            receive_hwm=1,
            send_hwm=1,
            max_message_size_bytes=1024 * 1024 * 1024,
            poll_timeout_ms=100,
            startup_timeout_seconds=2.0,
            shutdown_timeout_seconds=10.0,
            transport_registry_max_entries=32,
            transport_registry_max_bytes=1024 * 1024 * 1024,
            transport_tracker_timeout_seconds=30.0,
            transport_reaper_poll_interval_seconds=0.005,
        ),
    )

    from backend.service.api.rest import router as rest_router

    register = rest_router.register_rest_routes
    visited = []

    def observe_business_routes(app):
        """在业务路由的起点记录匹配，静态请求不应进入这里。"""
        from starlette.routing import Route

        class ProbeRoute(Route):
            def matches(self, scope):
                visited.append(scope["path"])
                return super().matches(scope)

        app.router.routes.append(ProbeRoute("/api/probe", lambda _: None))
        register(app)

    monkeypatch.setattr(rest_router, "register_rest_routes", observe_business_routes)
    application = create_app(settings=settings)
    try:
        with TestClient(application) as client:
            root_response = client.get("/")
            route_fallback_response = client.get("/workflows/editor")
            asset_response = client.get("/assets/app.js")
            css_response = client.get("/assets/style.css")
            missing_asset_response = client.get("/assets/missing.js")
            assert client.get("/docs").status_code == 200
            assert not visited
            assert client.get("/api/v1/system/startup").json()["format_id"] == "amvision.startup.v1"
            assert client.get("/api/unknown").status_code == 404
            assert client.get("/ws/unknown").status_code == 404
            assert "/api/v1/system/startup" in visited
            assert "/ws/unknown" in visited

        assert root_response.status_code == 200
        assert "amvision frontend" in root_response.text
        assert route_fallback_response.status_code == 200
        assert "amvision frontend" in route_fallback_response.text
        assert asset_response.status_code == 200
        assert asset_response.headers["content-type"].startswith(
            "application/javascript"
        )
        assert css_response.status_code == 200
        assert css_response.headers["content-type"].startswith("text/css")
        assert missing_asset_response.status_code == 404
    finally:
        application.state.session_factory.engine.dispose()


def test_get_backend_service_settings_reads_json_files_and_environment_overrides(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """验证统一配置模块会先读 config JSON，再接受环境变量覆盖。"""

    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "backend-service.json").write_text(
        json.dumps(
            {
                "app": {
                    "app_name": "amvision config-service",
                    "app_version": "0.3.0",
                },
                "database": {
                    "url": "sqlite:///./data/from-config.db",
                    "echo": False,
                },
                "dataset_storage": {
                    "root_dir": "./data/from-config-files",
                },
                "queue": {
                    "root_dir": "./data/from-config-queue",
                },
                "zeromq_trigger": {
                    "buffer_ttl_seconds": 330.0,
                    "buffer_ttl_safety_margin_seconds": 30.0,
                    "receive_hwm": 1,
                    "send_hwm": 1,
                    "max_message_size_bytes": 1073741824,
                    "poll_timeout_ms": 100,
                    "startup_timeout_seconds": 2.0,
                    "shutdown_timeout_seconds": 10.0,
                    "transport_registry_max_entries": 32,
                    "transport_registry_max_bytes": 1073741824,
                    "transport_tracker_timeout_seconds": 30.0,
                    "transport_reaper_poll_interval_seconds": 0.005,
                },
            }
        ),
        encoding="utf-8",
    )
    (config_dir / "backend-service.local.json").write_text(
        json.dumps(
            {
                "app": {
                    "app_version": "0.3.1-local",
                },
                "dataset_storage": {
                    "root_dir": "./data/from-local-config-files",
                },
                "queue": {
                    "root_dir": "./data/from-local-config-queue",
                },
            }
        ),
        encoding="utf-8",
    )

    get_backend_service_settings.cache_clear()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AMVISION_APP__APP_NAME", "amvision env-service")
    monkeypatch.setenv("AMVISION_DATABASE__ECHO", "true")

    settings = get_backend_service_settings()

    assert settings.app.app_name == "amvision env-service"
    assert settings.app.app_version == "0.3.1-local"
    assert settings.database.echo is True
    assert settings.database.url == "sqlite:///./data/from-config.db"
    assert settings.dataset_storage.root_dir == "./data/from-local-config-files"
    assert settings.queue.root_dir == "./data/from-local-config-queue"
    assert settings.zeromq_trigger.max_message_size_bytes == 1073741824

    get_backend_service_settings.cache_clear()


def test_backend_service_settings_reject_removed_task_manager_config() -> None:
    """验证旧 task_manager 配置会显式失败，避免被静默忽略。"""

    with pytest.raises(ValidationError, match="task_manager"):
        BackendServiceSettings(task_manager={})


def test_bootstrap_runs_explicit_seeders_in_initialize(tmp_path: Path) -> None:
    """验证 bootstrap.initialize 会按顺序执行显式传入的 seeders。"""

    settings = BackendServiceSettings(
        app=BackendServiceAppSettings(app_name="amvision seeded-service"),
        database=BackendServiceDatabaseConfig(
            url=f"sqlite:///{(tmp_path / 'seeded.db').as_posix()}"
        ),
        dataset_storage=BackendServiceDatasetStorageConfig(
            root_dir=str(tmp_path / "seeded-files")
        ),
    )
    recorded_steps: list[str] = []

    class RecordingSeeder:
        """记录执行顺序的测试 seeder。"""

        def get_step_name(self) -> str:
            """返回当前测试 seeder 的步骤名。"""

            return "recording-seeder"

        def seed(self, runtime) -> None:
            """记录 bootstrap 传入的运行时信息。

            参数：
            - runtime：当前 backend-service 进程使用的运行时资源。
            """

            recorded_steps.append(runtime.settings.app.app_name)

    bootstrap = BackendServiceBootstrap(
        settings=settings,
        seeders=(RecordingSeeder(),),
    )
    runtime = bootstrap.build_runtime(bootstrap.load_settings())
    try:
        runtime.dataset_storage.write_bytes(
            "workflows/runtime-inputs/project-1/runtime-1/stale.bin",
            b"stale",
        )
        bootstrap.initialize(runtime)
        assert recorded_steps == ["amvision seeded-service"]
        assert bootstrap.get_step_names() == (
            "initialize-database-schema",
            "run-service-seeders",
            "load-service-node-catalog",
            "recover-incomplete-workflow-app-versions",
            "migrate-legacy-workflow-app-runtime-versions",
            "cleanup-interrupted-workflow-runtime-inputs",
            "cleanup-expired-dataset-upload-drafts",
        )
        assert not runtime.dataset_storage.resolve("workflows/runtime-inputs").exists()
    finally:
        runtime.session_factory.engine.dispose()


def test_service_does_not_host_background_task_consumers(
    tmp_path: Path,
) -> None:
    """验证 backend-service 不再托管任何队列消费者。"""

    settings = BackendServiceSettings(
        database=BackendServiceDatabaseConfig(
            url=f"sqlite:///{(tmp_path / 'hosted-lite.db').as_posix()}"
        ),
        dataset_storage=BackendServiceDatasetStorageConfig(
            root_dir=str(tmp_path / "hosted-files")
        ),
        queue=BackendServiceQueueConfig(root_dir=str(tmp_path / "hosted-queue")),
        local_buffer_broker=LocalBufferBrokerSettings(enabled=False),
    )
    application = create_app(settings=settings)
    try:
        assert not hasattr(application.state, "background_task_manager_host")
        with TestClient(application):
            assert not hasattr(application.state, "background_task_manager_host")
    finally:
        application.state.session_factory.engine.dispose()


def _create_test_client(
    tmp_path: Path,
    *,
    enable_local_buffer_broker: bool = True,
) -> tuple[TestClient, SessionFactory]:
    """创建使用文件 SQLite 的测试客户端。

    参数：
    - tmp_path：pytest 提供的临时目录。
    - enable_local_buffer_broker：是否随测试客户端启动 LocalBufferBroker companion process。

    返回：
    - 绑定内存数据库的 TestClient 和 SessionFactory。
    """

    context = create_api_test_context(
        tmp_path,
        database_name="api-dependency-chain.db",
        enable_local_buffer_broker=enable_local_buffer_broker,
    )
    return context.client, context.session_factory
