"""通用 API 测试辅助模块。"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient

from backend.service.api.app import create_app
from backend.service.application.auth.default_local_auth_seeder import (
    DEFAULT_LOCAL_AUTH_TOKEN,
    DEFAULT_LOCAL_AUTH_USERNAME,
)
from backend.service.application.auth.local_auth_service import (
    LocalAuthService,
    LocalAuthUserCreateRequest,
)
from backend.service.application.local_buffers.broker_settings import (
    LocalBufferBrokerSettings,
)
from backend.service.application.local_memory import LocalMemorySettings
from backend.service.application.tasks.queue_outbox import QueueOutboxDispatcher
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)
from backend.service.infrastructure.queue.local_file import (
    LocalFileQueueBackend,
    LocalFileQueueSettings,
)
from backend.service.settings import (
    BackendServiceCustomNodesConfig,
    BackendServiceDatabaseConfig,
    BackendServiceDatasetStorageConfig,
    BackendServiceInferenceDaemonConfig,
    BackendServiceQueueConfig,
    BackendServiceQueueOutboxConfig,
    BackendServiceSettings,
    BackendServiceZeroMqTriggerConfig,
)

_VALID_TEST_IMAGE_BASE64 = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAE0lEQVQIHWNk+M8ABIwM/xmAAAAREgIB9FemLQAAAABJRU5ErkJggg=="
_DEFAULT_TEST_AUTH_TOKEN = DEFAULT_LOCAL_AUTH_TOKEN
_DEFAULT_TEST_AUTH_USERNAME = DEFAULT_LOCAL_AUTH_USERNAME


def _build_test_zeromq_trigger_config() -> BackendServiceZeroMqTriggerConfig:
    """构建不依赖仓库现场配置文件的测试 ZeroMQ Trigger 配置。"""

    return BackendServiceZeroMqTriggerConfig(
        buffer_ttl_seconds=330.0,
        buffer_ttl_safety_margin_seconds=30.0,
        receive_hwm=1,
        send_hwm=1,
        max_message_size_bytes=128 * 1024 * 1024,
        poll_timeout_ms=100,
        startup_timeout_seconds=2.0,
        shutdown_timeout_seconds=10.0,
        transport_registry_max_entries=8,
        transport_registry_max_bytes=1024 * 1024 * 1024,
        transport_tracker_timeout_seconds=2.0,
        transport_reaper_poll_interval_seconds=0.001,
    )


@dataclass(frozen=True)
class ApiTestContext:
    """描述一个通用 API 测试上下文。

    字段：
    - client：FastAPI TestClient。
    - session_factory：数据库会话工厂。
    - dataset_storage：本地文件存储。
    - queue_backend：本地任务队列后端。
    """

    client: TestClient
    session_factory: SessionFactory
    dataset_storage: LocalDatasetStorage
    queue_backend: LocalFileQueueBackend


def create_test_runtime(
    tmp_path: Path,
    *,
    database_name: str,
) -> tuple[SessionFactory, LocalDatasetStorage, LocalFileQueueBackend]:
    """创建通用 API 快测试使用的数据库、文件存储和队列。

    参数：
    - tmp_path：pytest 提供的临时目录。
    - database_name：SQLite 数据库文件名。

    返回：
    - tuple[SessionFactory, LocalDatasetStorage, LocalFileQueueBackend]：测试基础运行时。
    """

    database_path = tmp_path / database_name
    session_factory = SessionFactory(
        DatabaseSettings(url=f"sqlite:///{database_path.as_posix()}")
    )
    initialize_database_schema(session_factory)
    dataset_storage = LocalDatasetStorage(
        DatasetStorageSettings(root_dir=str(tmp_path / "dataset-files"))
    )
    queue_backend = LocalFileQueueBackend(
        LocalFileQueueSettings(root_dir=str(tmp_path / "queue-files"))
    )
    return session_factory, dataset_storage, queue_backend


def create_api_test_context(
    tmp_path: Path,
    *,
    database_name: str,
    enable_local_buffer_broker: bool = True,
    enable_queue_outbox_dispatcher: bool = True,
    reference_node_root: Path | None = None,
) -> ApiTestContext:
    """创建绑定测试数据库、本地文件存储和队列的通用 API 测试上下文。

    参数：
    - tmp_path：pytest 提供的临时目录。
    - database_name：SQLite 数据库文件名。
    - enable_local_buffer_broker：是否启用 LocalBufferBroker companion process。
    - enable_queue_outbox_dispatcher：是否启动后台投递；手动驱动 worker 的测试可关闭。
    - reference_node_root：旧源码包测试显式提供的隔离目录，默认走受管安装库。

    返回：
    - ApiTestContext：构建完成的 API 测试上下文。
    """

    session_factory, dataset_storage, queue_backend = create_test_runtime(
        tmp_path,
        database_name=database_name,
    )
    settings = BackendServiceSettings(
        # 派生 Worker 从可序列化设置重建连接，必须与父进程注入的测试库、队列一致。
        database=BackendServiceDatabaseConfig(url=session_factory.settings.url),
        queue=BackendServiceQueueConfig(root_dir=str(queue_backend.root_dir)),
        # API 单元测试在同一进程内替换 supervisor/registry；正式发布配置
        # 使用 daemon，但测试必须显式选择 embedded，不能隐式读取现场 JSON。
        inference_daemon=BackendServiceInferenceDaemonConfig(runtime_owner="embedded"),
        # 安装目录在创建 settings 时推导，随后注入对象存储不会更改已解析的路径。
        dataset_storage=BackendServiceDatasetStorageConfig(root_dir=str(tmp_path / "dataset-files")),
        custom_nodes=(
            BackendServiceCustomNodesConfig(root_dir=str(reference_node_root))
            if reference_node_root is not None else BackendServiceCustomNodesConfig()
        ),
        queue_outbox=BackendServiceQueueOutboxConfig(
            enabled=enable_queue_outbox_dispatcher
        ),
        zeromq_trigger=_build_test_zeromq_trigger_config(),
        local_memory=LocalMemorySettings(
            root_dir=str(tmp_path / "local-buffer-broker")
        ),
        local_buffer_broker=LocalBufferBrokerSettings(
            enabled=enable_local_buffer_broker,
            startup_timeout_seconds=10.0,
            arena_size_bytes=16 * 1024 * 1024,
            min_block_size_bytes=1024 * 1024,
            max_allocation_bytes=8 * 1024 * 1024,
            reader_guard_slots=4,
        ),
    )
    application = create_app(
        settings=settings,
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
    )
    return ApiTestContext(
        client=TestClient(application),
        session_factory=session_factory,
        dataset_storage=dataset_storage,
        queue_backend=queue_backend,
    )


def dispatch_queue_outbox(
    *,
    session_factory: SessionFactory,
    queue_backend: LocalFileQueueBackend,
) -> int:
    """显式模拟 backend-service dispatcher 投递已提交的 Outbox 消息。

    参数：
    - session_factory：测试数据库会话工厂。
    - queue_backend：接收 Outbox 消息的测试队列后端。

    返回：
    - int：本轮成功投递的消息数量。
    """

    return QueueOutboxDispatcher(
        session_factory=session_factory,
        queue_backend=queue_backend,
    ).dispatch_once()


def build_test_headers(*, scopes: str) -> dict[str, str]:
    """构建默认本地测试用户的 Bearer 请求头。

    参数：
    - scopes：保留给调用点表达预期权限范围；当前默认本地测试用户始终持有全部 scopes。

    返回：
    - dict[str, str]：统一格式的 Bearer 鉴权请求头。
    """

    _ = scopes
    return build_bearer_headers(_DEFAULT_TEST_AUTH_TOKEN)


def build_bearer_headers(token: str) -> dict[str, str]:
    """按显式 Bearer token 构建测试请求头。

    参数：
    - token：要发送的 Bearer token 明文。

    返回：
    - dict[str, str]：带 Authorization 头的请求头字典。
    """

    return {"Authorization": f"Bearer {token}"}


def get_default_test_principal_id(session_factory: SessionFactory) -> str:
    """解析默认本地测试用户当前实际 principal_id。

    参数：
    - session_factory：测试数据库会话工厂。

    返回：
    - str：默认本地测试用户当前解析得到的 user_id。
    """

    service = LocalAuthService(
        settings=BackendServiceSettings(
            zeromq_trigger=_build_test_zeromq_trigger_config()
        ),
        session_factory=session_factory,
    )
    resolved_credential = service.resolve_bearer_token(_DEFAULT_TEST_AUTH_TOKEN)
    if resolved_credential is None:
        raise AssertionError("默认本地测试用户尚未初始化")
    if resolved_credential.user.username != _DEFAULT_TEST_AUTH_USERNAME:
        raise AssertionError("默认本地测试用户与预期用户名不一致")
    return resolved_credential.user.user_id


def issue_test_user_token(
    session_factory: SessionFactory,
    *,
    username: str,
    scopes: tuple[str, ...],
    project_ids: tuple[str, ...] = (),
    password: str = "123456",
    display_name: str | None = None,
    principal_type: str = "user",
) -> str:
    """为测试数据库签发一个受限本地 user token。

    参数：
    - session_factory：测试数据库会话工厂。
    - username：要创建的本地用户名。
    - scopes：要授予该测试用户的 scopes。
    - project_ids：要授予该测试用户的 Project 可见范围。
    - password：测试用户密码。
    - display_name：可选展示名称。
    - principal_type：主体类型。

    返回：
    - str：新签发的长期调用 user token 明文。
    """

    service = LocalAuthService(
        settings=BackendServiceSettings(
            zeromq_trigger=_build_test_zeromq_trigger_config()
        ),
        session_factory=session_factory,
    )
    result = service.create_user(
        LocalAuthUserCreateRequest(
            username=username,
            password=password,
            display_name=display_name,
            principal_type=principal_type,
            project_ids=project_ids,
            scopes=scopes,
        )
    )
    if result.initial_user_token is None:
        raise AssertionError("测试用户未返回默认长期调用 token")
    return result.initial_user_token.token


def build_valid_test_png_bytes() -> bytes:
    """返回可被 OpenCV 正常读取的最小 PNG 图片字节。

    返回：
    - bytes：最小有效 PNG 图片字节。
    """

    return base64.b64decode(_VALID_TEST_IMAGE_BASE64)


def build_test_jpeg_bytes() -> bytes:
    """构建一个可被 OpenCV 正常读取的最小 JPEG 图片。

    返回：
    - bytes：最小 JPEG 图片字节。
    """

    import cv2
    import numpy as np

    image = np.full((64, 64, 3), 255, dtype=np.uint8)
    success, encoded = cv2.imencode(".jpg", image)
    assert success is True
    return encoded.tobytes()
