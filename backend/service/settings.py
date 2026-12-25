"""backend-service 统一配置定义。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from backend.bootstrap.settings import build_json_config_sources
from backend.contracts.deployments.model_package import TransferLimits
from backend.service.application.local_buffers import LocalBufferBrokerSettings
from backend.service.application.local_memory import LocalMemorySettings
from backend.service.application.runtime.deployment.deployment_process_settings import (
    DeploymentProcessSupervisorConfig,
)
from backend.service.application.workflows.point_cloud.execution_policy import (
    PointCloudExecutionPolicy,
)
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
)
from backend.service.infrastructure.queue.local_file import LocalFileQueueSettings
from backend.version import BACKEND_VERSION

if TYPE_CHECKING:
    from backend.service.application.workflows.trigger_sources.zeromq_transport import (
        ZeroMqTriggerRuntimeConfig,
    )
    from backend.service.infrastructure.db.session import DatabaseSettings

CONFIG_DIR = Path("config")
BACKEND_SERVICE_CONFIG_FILE = CONFIG_DIR / "backend-service.json"
BACKEND_SERVICE_LOCAL_CONFIG_FILE = CONFIG_DIR / "backend-service.local.json"


class BackendServiceAppSettings(BaseModel):
    """描述 backend-service 自身的基础应用配置。

    字段：
    - app_name：FastAPI 应用标题。
    - app_version：FastAPI 应用版本号。
    """

    app_name: str = "amvision backend-service"
    app_version: str = BACKEND_VERSION


class BackendServiceCorsConfig(BaseModel):
    """描述 backend-service 面向浏览器调用方的 CORS 配置。

    字段：
    - enabled：是否启用 CORS 中间件。
    - allow_origins：显式允许的 origin 列表。
    - allow_origin_regex：可选 origin 正则；默认允许 localhost 和 127.0.0.1。
    - allow_credentials：是否允许浏览器发送凭证。
    - allow_methods：允许的 HTTP 方法列表。
    - allow_headers：允许的请求头列表。
    - expose_headers：浏览器端可读取的响应头列表。
    """

    enabled: bool = True
    allow_origins: list[str] = Field(default_factory=list)
    allow_origin_regex: str | None = Field(
        default=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
    )
    allow_credentials: bool = True
    allow_methods: list[str] = Field(default_factory=lambda: ["*"])
    allow_headers: list[str] = Field(default_factory=lambda: ["*"])
    expose_headers: list[str] = Field(
        default_factory=lambda: [
            "x-request-id",
            "etag",
            "x-offset",
            "x-limit",
            "x-total-count",
            "x-has-more",
            "x-next-offset",
        ]
    )


class BackendServiceStaticAccessTokenConfig(BaseModel):
    """描述一个静态 access token 对应的主体配置。

    字段：
    - token：Bearer token 明文。
    - principal_id：绑定的主体 id。
    - principal_type：主体类型。
    - project_ids：该 token 的 Project 可见范围；为空表示全部 Project。
    - scopes：该 token 持有的 scopes。
    - metadata：附加主体元数据。
    """

    token: str = Field(description="Bearer token 明文")
    principal_id: str = Field(description="主体 id")
    principal_type: str = Field(default="user", description="主体类型")
    project_ids: list[str] = Field(
        default_factory=list, description="Project 可见范围列表；为空表示全部 Project"
    )
    scopes: list[str] = Field(
        default_factory=list, description="当前 token 持有的 scopes"
    )
    metadata: dict[str, object] = Field(
        default_factory=dict, description="附加主体元数据"
    )


class BackendServiceLocalAuthConfig(BaseModel):
    """描述 backend-service 本地用户与会话鉴权配置。

    字段：
    - enabled：是否启用本地用户与登录会话。
    - access_token_ttl_hours：兼容字段；表示登录会话 access token 默认有效期小时数。
    - session_access_token_ttl_hours：登录会话 access token 默认有效期小时数；为空时回退到 access_token_ttl_hours。
    - refresh_token_ttl_hours：登录会话 refresh token 默认有效期小时数；小于等于 0 表示不设置过期时间。
    - user_token_default_ttl_hours：长期调用 user token 默认有效期小时数；小于等于 0 表示默认永久有效。
    - password_min_length：本地密码最小长度。
    - initialize_default_user_on_empty_db：当本地用户表为空时是否自动初始化默认本地用户。
    """

    enabled: bool = Field(default=True, description="是否启用本地用户与登录会话")
    access_token_ttl_hours: int = Field(
        default=168, description="兼容字段；登录会话 access token 默认有效期小时数"
    )
    session_access_token_ttl_hours: int | None = Field(
        default=None,
        description="登录会话 access token 默认有效期小时数",
    )
    refresh_token_ttl_hours: int = Field(
        default=720, description="登录会话 refresh token 默认有效期小时数"
    )
    user_token_default_ttl_hours: int = Field(
        default=0,
        description="长期调用 user token 默认有效期小时数；0 表示永久有效",
    )
    password_min_length: int = Field(default=1, ge=1, description="本地密码最小长度")
    initialize_default_user_on_empty_db: bool = Field(
        default=True,
        description="当本地用户表为空时是否自动初始化默认本地用户",
    )

    def resolve_session_access_token_ttl_hours(self) -> int:
        """返回登录会话 access token 的默认有效期小时数。"""

        if self.session_access_token_ttl_hours is not None:
            return self.session_access_token_ttl_hours
        return self.access_token_ttl_hours


class BackendServiceAuthProviderConfig(BaseModel):
    """描述一个可公开发现的账号 provider 配置。

    字段：
    - provider_id：provider 的稳定标识，用于前端和工作站选择登录源。
    - provider_kind：provider 类型，例如 oidc、oauth2。
    - display_name：展示名称。
    - enabled：是否公开该 provider。
    - login_mode：登录模式，例如 external-browser。
    - issuer_url：可选 issuer 地址。
    - metadata：附加目录元数据。
    """

    provider_id: str = Field(description="provider 的稳定标识")
    provider_kind: str = Field(default="oidc", description="provider 类型")
    display_name: str = Field(description="provider 展示名称")
    enabled: bool = Field(default=True, description="是否公开该 provider")
    login_mode: str = Field(default="external-browser", description="provider 登录模式")
    issuer_url: str | None = Field(default=None, description="可选 issuer 地址")
    metadata: dict[str, object] = Field(
        default_factory=dict, description="附加目录元数据"
    )


class BackendServiceAuthConfig(BaseModel):
    """描述 backend-service 当前阶段使用的鉴权配置。

    字段：
    - mode：鉴权模式；支持 static-bearer、local、hybrid。
    - websocket_query_token_enabled：是否允许 WebSocket 使用 access_token 查询参数。
    - local_auth：本地用户与会话配置。
    - providers：可公开发现的在线账号 provider 目录配置。
    - static_tokens：静态 Bearer token 列表。
    """

    mode: str = Field(default="local", description="鉴权模式")
    websocket_query_token_enabled: bool = Field(
        default=True,
        description="是否允许 WebSocket 使用 access_token 查询参数",
    )
    local_auth: BackendServiceLocalAuthConfig = Field(
        default_factory=BackendServiceLocalAuthConfig,
        description="本地用户与会话配置",
    )
    providers: list[BackendServiceAuthProviderConfig] = Field(
        default_factory=list,
        description="可公开发现的在线账号 provider 目录配置",
    )
    static_tokens: list[BackendServiceStaticAccessTokenConfig] = Field(
        default_factory=list,
        description="静态 Bearer token 列表",
    )

    def bearer_auth_enabled(self) -> bool:
        """判断当前配置是否启用了 Bearer token 鉴权。

        返回：
        - bool：当当前模式允许 Bearer token 时返回 True。
        """

        return self.static_token_auth_enabled() or self.local_session_auth_enabled()

    def static_token_auth_enabled(self) -> bool:
        """判断当前配置是否启用了静态 Bearer token 鉴权。"""

        return self.mode in {"static-bearer", "hybrid"}

    def local_session_auth_enabled(self) -> bool:
        """判断当前配置是否启用了本地会话 Bearer token 鉴权。"""

        return self.local_auth.enabled and self.mode in {"local", "hybrid"}


class BackendServiceProjectCatalogItemConfig(BaseModel):
    """描述一个可对外公开的 Project 目录项。

    字段：
    - project_id：Project id。
    - display_name：展示名称。
    - description：项目说明。
    - metadata：附加元数据。
    """

    project_id: str = Field(description="Project id")
    display_name: str | None = Field(default=None, description="展示名称")
    description: str | None = Field(default=None, description="项目说明")
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")


class BackendServiceProjectsConfig(BaseModel):
    """描述 backend-service 当前公开的 Project 目录配置。

    字段：
    - default_project_id：受保护的默认 Project id。
    - items：Project 目录项列表。
    """

    default_project_id: str = Field(
        default="project-1",
        description="受保护的默认 Project id",
    )
    items: list[BackendServiceProjectCatalogItemConfig] = Field(
        default_factory=list,
        description="Project 目录项列表",
    )


class BackendServiceDatabaseConfig(BaseModel):
    """描述 backend-service 使用的数据库配置。

    字段：
    - url：数据库连接串。
    - echo：是否输出 SQL 日志。
    """

    url: str = "sqlite:///./data/amvision.db"
    echo: bool = False


class BackendServiceDatasetStorageConfig(BaseModel):
    """描述 backend-service 使用的本地文件存储配置。

    字段：
    - root_dir：数据集文件根目录。
    """

    root_dir: str = "./data/files"
    max_import_package_bytes: int = Field(default=20 * 1024**3, gt=0)
    max_import_extracted_bytes: int = Field(default=200 * 1024**3, gt=0)
    max_import_member_count: int = Field(default=2_000_000, gt=0)
    max_import_compression_ratio: float = Field(default=1000.0, gt=0)
    max_import_metadata_file_bytes: int = Field(default=256 * 1024**2, gt=0)
    max_import_label_file_bytes: int = Field(default=16 * 1024**2, gt=0)
    max_import_sample_count: int = Field(default=100_000, gt=0)
    max_import_annotation_count: int = Field(default=1_000_000, gt=0)
    max_annotation_image_pixels: int = Field(default=89_478_485, gt=0)


class BackendServiceQueueConfig(BaseModel):
    """描述 backend-service 使用的本地队列配置。

    字段：
    - root_dir：队列根目录。
    - lease_timeout_seconds：普通任务 leased 文件的默认恢复超时秒数。
    - completed_retention_seconds：completed 任务文件保留秒数。
    - failed_retention_seconds：failed 任务文件保留秒数。
    - response_queue_retention_seconds：一次性响应队列目录保留秒数。
    - file_operation_retry_timeout_seconds：Windows 文件短暂占用的重试预算秒数。
    """

    root_dir: str = "./data/queue"
    lease_timeout_seconds: float = 86400.0
    completed_retention_seconds: float = 86400.0
    failed_retention_seconds: float = 604800.0
    response_queue_retention_seconds: float = 3600.0
    file_operation_retry_timeout_seconds: float = Field(default=2.0, ge=0)


class BackendServiceAsyncInferenceGatewayConfig(BaseModel):
    """描述 async inference gateway 的服务标识配置。

    字段：
    - service_id：当前 async inference service 的稳定 id，用于构建专属请求队列。
    """

    service_id: str = "backend-service-main"


class BackendServiceWorkflowRuntimeConfig(BaseModel):
    """描述 workflow runtime 的执行资源和结果缓存配置。

    字段：
    - operator_thread_count：Workflow 子进程内 OpenCV/BLAS 算子线程上限。
    - decoded_image_cache_max_entries：单次 Workflow Run 解码图片缓存条目上限。
    - decoded_image_cache_max_bytes：单次 Workflow Run 解码图片私有内存缓存硬字节上限。
    - storage_image_cache_max_entries：同一 runtime scope 跨 Run 复用的磁盘图片缓存条目上限。
    - storage_image_cache_max_bytes：跨 Run 磁盘图片解码缓存的总字节上限。
    - raw_result_cache_ttl_seconds：异步 WorkflowRun 原始公开 outputs 的进程内保留秒数。
    - raw_result_cache_max_items：异步 WorkflowRun 原始公开 outputs 的最大缓存条数。
    - model_startup_timeout_seconds：等待图中 Load Checkpoint 节点完成加载、warmup 和验证的上限。
    - model_startup_parallelism：不同 Load Checkpoint 节点并行准备的线程上限。
    - preview_model_session_scope_limit：API 进程最多保留的编辑态 Preview 模型 scope 数量。
    - local_shared_trigger_executor_worker_count：本机共享内存 Trigger 严格有界执行槽数量。
    - local_shared_trigger_mailbox_poll_interval_seconds：全局 Trigger mailbox 空闲轮询间隔。
    - local_shared_trigger_default_reply_timeout_seconds：本机共享内存同步请求唯一默认总预算。
    - local_shared_trigger_response_ack_timeout_seconds：响应和输出图片 lease 的独立 ACK 窗口。
    - local_shared_trigger_cancellation_grace_seconds：取消后等待当前 Runtime 协作停止的上限。
    """

    point_cloud: PointCloudExecutionPolicy | None = Field(
        default=None, description="3D Metrology 显式运行与显示预算；未配置时不启用",
    )
    operator_thread_count: int = Field(
        default=1,
        gt=0,
        description="Workflow Preview、临时执行和 Runtime worker 的 OpenCV/BLAS 线程上限",
    )
    decoded_image_cache_max_entries: int = Field(
        default=8,
        gt=0,
        description="单次 Workflow Run 最多缓存的解码图片数量",
    )
    decoded_image_cache_max_bytes: int = Field(
        default=256 * 1024 * 1024,
        gt=0,
        description="单次 Workflow Run 解码图片私有内存缓存硬上限；broker mmap view 不重复计费",
    )
    storage_image_cache_max_entries: int = Field(
        default=16,
        gt=0,
        description="同一 Workflow runtime scope 跨 Run 复用的磁盘图片解码缓存条目上限",
    )
    storage_image_cache_max_bytes: int = Field(
        default=256 * 1024 * 1024,
        gt=0,
        description="跨 Run 磁盘图片解码缓存总字节上限；文件版本变化后自动失效",
    )
    raw_result_cache_ttl_seconds: float = Field(
        default=900.0,
        ge=0.0,
        description="异步 WorkflowRun 原始公开 outputs 的进程内保留秒数，0 表示禁用",
    )
    raw_result_cache_max_items: int = Field(
        default=64,
        ge=0,
        description="异步 WorkflowRun 原始公开 outputs 的最大缓存条数，0 表示禁用",
    )
    model_startup_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        description="等待 Workflow AppRuntime 模型 session 全部 ready 的最长秒数",
    )
    runtime_startup_parallelism: int = Field(
        default=2, ge=1, le=8, description="跨应用同时恢复工作流运行实例的并发上限",
    )
    group_startup_parallelism: int = Field(
        default=4,
        ge=1,
        le=8,
        description="单个工作流应用内允许同时启动的执行组数量上限；受主机 CPU 与可用内存限幅",
    )
    worker_spawn_parallelism: int = Field(
        default=4,
        ge=1,
        le=16,
        description="整机全局同时创建与初始化 Worker 子进程的并发槽位上限；受主机 CPU 与可用内存限幅",
    )
    model_startup_parallelism: int = Field(
        default=2,
        gt=0,
        description="不同 Load Checkpoint 节点并行执行加载、warmup 和验证的线程上限",
    )
    preview_model_session_scope_limit: int = Field(
        default=1,
        gt=0,
        description="每个 Preview 执行进程最多保留的模型 scope 数量",
    )
    preview_worker_count: int = Field(
        default=2, ge=1, le=8,
        description="编辑态 Preview 常驻执行进程上限；容量满立即拒绝，不影响正式 Runtime",
    )
    preview_default_timeout_seconds: int = Field(
        default=1800, ge=1, le=86400,
        description="异步编辑态 Preview 默认执行期限；不作为 HTTP 存活判断依据",
    )
    local_shared_trigger_executor_worker_count: int = Field(
        default=16,
        gt=0,
        description="本机共享内存 Trigger 的固定 executor 容量；满载立即拒绝，不排队",
    )
    local_shared_trigger_mailbox_poll_interval_seconds: float = Field(
        default=0.001,
        gt=0,
        description="全局 Workflow Trigger mailbox 空闲轮询间隔秒数",
    )
    local_shared_trigger_default_reply_timeout_seconds: int = Field(
        default=30,
        gt=0,
        description="local-shared-memory sync TriggerSource 的唯一默认请求总预算秒数",
    )
    local_shared_trigger_response_ack_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        description="local-shared-memory RESPONSE 与输出 lease 的独立 ACK 窗口秒数",
    )
    local_shared_trigger_cancellation_grace_seconds: float = Field(
        default=2.0,
        ge=0,
        description="local-shared-memory 请求取消后等待当前 Runtime 协作停止的秒数",
    )


class BackendServiceZeroMqTriggerConfig(BaseModel):
    """描述 ZeroMQ TriggerSource 的全局缺省值与 listener 生命周期配置。

    字段：
    - buffer_ttl_seconds：输入 frame 的默认 LocalBuffer lease TTL。
    - buffer_ttl_safety_margin_seconds：同步调用超时之外的 lease 安全余量。
    - receive_hwm：接收队列高水位，单位为消息数。
    - send_hwm：发送队列高水位，单位为消息数。
    - max_message_size_bytes：单个 ZeroMQ frame 的默认最大字节数。
    - poll_timeout_ms：listener 轮询停止信号的间隔毫秒数。
    - startup_timeout_seconds：listener bind 启动超时秒数。
    - shutdown_timeout_seconds：listener 完整停止超时秒数。
    - transport_registry_max_entries：进程内 tracked 图片发送数量上限。
    - transport_registry_max_bytes：进程内 tracked 图片发送总字节上限。
    - transport_tracker_timeout_seconds：发送 tracker 诊断超时秒数。
    - transport_reaper_poll_interval_seconds：发送生命周期回收轮询秒数。

    说明：
    - 所有字段必须由 config JSON、环境变量或启动参数显式提供。
    - 进程内所有 ZeroMQ listener 使用同一套资源约束，避免持久化 TriggerSource 快照覆盖现场配置。
    """

    buffer_ttl_seconds: float = Field(gt=0)
    buffer_ttl_safety_margin_seconds: float = Field(ge=0)
    receive_hwm: int = Field(gt=0)
    send_hwm: int = Field(gt=0)
    max_message_size_bytes: int = Field(gt=0)
    poll_timeout_ms: int = Field(gt=0)
    startup_timeout_seconds: float = Field(gt=0)
    shutdown_timeout_seconds: float = Field(gt=0)
    transport_registry_max_entries: int = Field(gt=0)
    transport_registry_max_bytes: int = Field(gt=0)
    transport_tracker_timeout_seconds: float = Field(gt=0)
    transport_reaper_poll_interval_seconds: float = Field(gt=0)

    def to_runtime_config(self) -> ZeroMqTriggerRuntimeConfig:
        """转换为 application/infrastructure 共用的不可变运行配置。"""

        # 仅读取配置的启动器和探针不需要触发器实现。
        from backend.service.application.workflows.trigger_sources.zeromq_transport import (
            ZeroMqTriggerRuntimeConfig,
        )

        return ZeroMqTriggerRuntimeConfig(
            buffer_ttl_seconds=self.buffer_ttl_seconds,
            buffer_ttl_safety_margin_seconds=self.buffer_ttl_safety_margin_seconds,
            receive_hwm=self.receive_hwm,
            send_hwm=self.send_hwm,
            max_message_size_bytes=self.max_message_size_bytes,
            poll_timeout_ms=self.poll_timeout_ms,
            startup_timeout_seconds=self.startup_timeout_seconds,
            shutdown_timeout_seconds=self.shutdown_timeout_seconds,
            transport_registry_max_entries=self.transport_registry_max_entries,
            transport_registry_max_bytes=self.transport_registry_max_bytes,
            transport_tracker_timeout_seconds=self.transport_tracker_timeout_seconds,
            transport_reaper_poll_interval_seconds=(
                self.transport_reaper_poll_interval_seconds
            ),
        )


class BackendServiceCustomNodesConfig(BaseModel):
    """描述 backend-service 使用的 custom_nodes 目录配置。

    字段：
    - root_dir：仅由开发工具显式提供的源码目录。生产进程使用解析后的安装根。
    - installation_root：整机共享的持久安装根，默认位于本机数据区。
    """

    root_dir: str = ""
    installation_root: str | None = None


# backend-service 对外使用的 deployment supervisor 配置别名。
BackendServiceDeploymentProcessSupervisorConfig = DeploymentProcessSupervisorConfig


class BackendServiceDeploymentRuntimeReconcilerConfig(BaseModel):
    """描述 deployment 持久化期望状态协调器配置。

    字段：
    - enabled：是否启用数据库期望状态恢复。
    - reconcile_interval_seconds：正常协调间隔。
    - controller_lease_seconds：单个 controller 的租约时长。
    - startup_parallelism：首轮恢复同时处理的 deployment 上限，1 表示串行。
    - restart_backoff_initial_seconds：连续启动失败后的初始退避。
    - restart_backoff_max_seconds：连续启动失败后的最大退避。
    - restart_backoff_jitter_ratio：退避时间的确定性抖动比例。
    """

    enabled: bool = True
    reconcile_interval_seconds: float = Field(default=2.0, gt=0)
    controller_lease_seconds: float = Field(default=15.0, gt=0)
    startup_parallelism: int = Field(default=2, ge=1, le=8)
    # 手动管理的部署即使被工作流引用，也不得在停止状态下自动启动。
    manual_deployments: tuple[str, ...] = ()
    restart_backoff_initial_seconds: float = Field(default=1.0, gt=0)
    restart_backoff_max_seconds: float = Field(default=60.0, gt=0)
    restart_backoff_jitter_ratio: float = Field(default=0.2, ge=0, le=1)


class BackendServiceInferenceMmapMailboxConfig(BaseModel):
    """控制是否启用冻结 profile 的 inference LocalMessage Mailbox Channel。"""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True


class BackendServiceInferenceDaemonConfig(BaseModel):
    """描述独立 inference daemon 所有权和本地控制通道。

    字段：
    - runtime_owner：embedded 仅供进程内单元测试；daemon 表示服务只使用控制客户端。
    - service_id：控制队列和 async inference 队列使用的稳定 daemon id。
    - control_max_concurrent_requests：daemon 控制请求执行池上限。
    - max_concurrent_inference_requests：推理热路径 handler admission 上限。
    - control_poll_interval_seconds：控制队列空闲轮询间隔。
    - control_lease_timeout_seconds：异常退出后控制请求 lease 恢复时间。
    - control_read_timeout_seconds：ping、status、health 等轻量只读控制请求最长等待时间；不用于 stop、reset。
    - availability_probe_timeout_seconds：执行长操作前探测 daemon 的最长等待时间。
    - mmap_mailbox：跨平台低延迟 inference 请求/响应 Mailbox 配置；变更控制仍使用持久 Queue。
    """

    runtime_owner: Literal["embedded", "daemon"] = "daemon"
    service_id: str = "inference-daemon-main"
    control_max_concurrent_requests: int = Field(default=8, gt=0)
    max_concurrent_inference_requests: int = Field(default=16, gt=0)
    control_poll_interval_seconds: float = Field(default=0.05, gt=0)
    control_lease_timeout_seconds: float = Field(default=900.0, gt=0)
    control_read_timeout_seconds: float = Field(default=2.0, gt=0)
    availability_probe_timeout_seconds: float = Field(default=1.0, gt=0)
    mmap_mailbox: BackendServiceInferenceMmapMailboxConfig = Field(
        default_factory=BackendServiceInferenceMmapMailboxConfig
    )


class BackendServiceTrainingTelemetryConfig(BaseModel):
    """控制 backend-service 是否接收独立训练 worker 的 EventRing。"""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True


class BackendServiceQueueOutboxConfig(BaseModel):
    """描述 Transactional Outbox 的投递、租约与退避边界。"""

    enabled: bool = True
    batch_size: int = Field(default=32, ge=1, le=1000)
    poll_interval_seconds: float = Field(default=0.2, gt=0)
    lease_seconds: float = Field(default=30.0, gt=0)
    retry_base_seconds: float = Field(default=0.5, gt=0)
    retry_max_seconds: float = Field(default=30.0, gt=0)
    shutdown_timeout_seconds: float = Field(default=5.0, gt=0)

    @model_validator(mode="after")
    def validate_retry_window(self) -> BackendServiceQueueOutboxConfig:
        """校验最大退避不能小于初始退避。"""

        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError("retry_max_seconds 不能小于 retry_base_seconds")
        return self


class BackendServiceSettings(BaseSettings):
    """描述 backend-service 启动阶段使用的统一配置。

    字段：
    - app：FastAPI 应用基础配置。
    - cors：浏览器跨域访问配置。
    - auth：当前阶段鉴权配置。
    - projects：Project 公开目录配置。
    - database：数据库连接配置。
    - dataset_storage：本地数据集文件存储配置。
    - queue：本地任务队列配置。
    - 后台任务只由独立 backend-worker Topology 消费。
    - async_inference_gateway：异步推理 gateway 配置。
    - workflow_runtime：workflow runtime 结果缓存配置。
    - zeromq_trigger：ZeroMQ TriggerSource 全局缺省值与 listener 生命周期配置。
    - custom_nodes：自定义节点目录配置。
    - local_memory：全部本机共享内存数据面的受信根目录。
    - local_buffer_broker：本机图片 buffer broker 进程配置。
    - deployment_process_supervisor：deployment 进程监督器配置。
    """

    model_config = SettingsConfigDict(
        env_prefix="AMVISION_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    app: BackendServiceAppSettings = Field(default_factory=BackendServiceAppSettings)
    cors: BackendServiceCorsConfig = Field(default_factory=BackendServiceCorsConfig)
    auth: BackendServiceAuthConfig = Field(default_factory=BackendServiceAuthConfig)
    projects: BackendServiceProjectsConfig = Field(
        default_factory=BackendServiceProjectsConfig
    )
    database: BackendServiceDatabaseConfig = Field(
        default_factory=BackendServiceDatabaseConfig
    )
    model_deployment_transfers: TransferLimits = Field(default_factory=TransferLimits)
    dataset_storage: BackendServiceDatasetStorageConfig = Field(
        default_factory=BackendServiceDatasetStorageConfig
    )
    queue: BackendServiceQueueConfig = Field(default_factory=BackendServiceQueueConfig)
    queue_outbox: BackendServiceQueueOutboxConfig = Field(
        default_factory=BackendServiceQueueOutboxConfig
    )
    async_inference_gateway: BackendServiceAsyncInferenceGatewayConfig = Field(
        default_factory=BackendServiceAsyncInferenceGatewayConfig
    )
    workflow_runtime: BackendServiceWorkflowRuntimeConfig = Field(
        default_factory=BackendServiceWorkflowRuntimeConfig
    )
    zeromq_trigger: BackendServiceZeroMqTriggerConfig
    custom_nodes: BackendServiceCustomNodesConfig = Field(
        default_factory=BackendServiceCustomNodesConfig
    )
    local_memory: LocalMemorySettings = Field(default_factory=LocalMemorySettings)
    local_buffer_broker: LocalBufferBrokerSettings = Field(
        default_factory=LocalBufferBrokerSettings
    )
    deployment_process_supervisor: DeploymentProcessSupervisorConfig = Field(
        default_factory=DeploymentProcessSupervisorConfig
    )
    deployment_runtime_reconciler: BackendServiceDeploymentRuntimeReconcilerConfig = (
        Field(default_factory=BackendServiceDeploymentRuntimeReconcilerConfig)
    )
    inference_daemon: BackendServiceInferenceDaemonConfig = Field(
        default_factory=BackendServiceInferenceDaemonConfig
    )
    training_telemetry: BackendServiceTrainingTelemetryConfig = Field(
        default_factory=BackendServiceTrainingTelemetryConfig
    )

    @model_validator(mode="after")
    def resolve_installation_root(self) -> BackendServiceSettings:
        """一次解析安装根，子进程继承同一绝对路径，不依赖进程工作目录。"""
        config = self.custom_nodes
        if config.installation_root is not None or not config.root_dir:
            if config.installation_root is not None and not config.installation_root.strip():
                raise ValueError("custom_nodes.installation_root 不能为空")
            root = (Path(config.installation_root) if config.installation_root is not None
                    else Path(self.dataset_storage.root_dir).resolve().parent / "node-packs")
            self.custom_nodes = config.model_copy(
                update={"root_dir": str(root.resolve()), "installation_root": str(root.resolve())}
            )
        return self

    @model_validator(mode="after")
    def validate_main_local_buffer_arena(self) -> BackendServiceSettings:
        """正式 backend 配置只允许公开、稳定的主图片 arena。"""

        if self.local_buffer_broker.arena_id != "local-buffer-main":
            raise ValueError(
                "backend-service 的 LocalBufferBroker arena_id 必须固定为 "
                "local-buffer-main"
            )
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """定义统一配置的加载优先级。

        参数：
        - settings_cls：当前 Settings 类型。
        - init_settings：显式传入构造参数的配置源。
        - env_settings：环境变量配置源。
        - dotenv_settings：dotenv 配置源。
        - file_secret_settings：file secret 配置源。

        返回：
        - 按优先级排列的配置源元组。

        说明：
        - 当前项目本地优先，默认先从 config 目录读取 JSON 配置。
        - 环境变量保留为覆盖层，便于调试、测试和部署时临时改写。
        - 显式传参仍保持最高优先级，便于测试和 launcher 注入。
        """

        return (
            init_settings,
            env_settings,
            *build_json_config_sources(
                settings_cls,
                (BACKEND_SERVICE_LOCAL_CONFIG_FILE, BACKEND_SERVICE_CONFIG_FILE),
            ),
            dotenv_settings,
            file_secret_settings,
        )

    def to_database_settings(self) -> DatabaseSettings:
        """把统一配置转换为数据库连接配置。

        返回：
        - 供 SessionFactory 使用的 DatabaseSettings。
        """

        from backend.service.infrastructure.db.session import DatabaseSettings

        return DatabaseSettings(
            url=self.database.url,
            echo=self.database.echo,
        )

    def to_dataset_storage_settings(self) -> DatasetStorageSettings:
        """把统一配置转换为本地文件存储配置。

        返回：
        - 供 LocalDatasetStorage 使用的 DatasetStorageSettings。
        """

        return DatasetStorageSettings(
            root_dir=self.dataset_storage.root_dir,
            max_import_package_bytes=self.dataset_storage.max_import_package_bytes,
            max_import_extracted_bytes=self.dataset_storage.max_import_extracted_bytes,
            max_import_member_count=self.dataset_storage.max_import_member_count,
            max_import_compression_ratio=self.dataset_storage.max_import_compression_ratio,
            max_import_metadata_file_bytes=self.dataset_storage.max_import_metadata_file_bytes,
            max_import_label_file_bytes=self.dataset_storage.max_import_label_file_bytes,
            max_import_sample_count=self.dataset_storage.max_import_sample_count,
            max_import_annotation_count=self.dataset_storage.max_import_annotation_count,
            max_annotation_image_pixels=self.dataset_storage.max_annotation_image_pixels,
        )

    def to_queue_settings(self) -> LocalFileQueueSettings:
        """把统一配置转换为本地队列配置。

        返回：
        - 供 LocalFileQueueBackend 使用的 LocalFileQueueSettings。
        """

        return LocalFileQueueSettings(
            root_dir=self.queue.root_dir,
            lease_timeout_seconds=self.queue.lease_timeout_seconds,
            completed_retention_seconds=self.queue.completed_retention_seconds,
            failed_retention_seconds=self.queue.failed_retention_seconds,
            response_queue_retention_seconds=self.queue.response_queue_retention_seconds,
            file_operation_retry_timeout_seconds=(
                self.queue.file_operation_retry_timeout_seconds
            ),
        )


@lru_cache
def get_backend_service_settings() -> BackendServiceSettings:
    """读取并缓存 backend-service 的统一配置。

    返回：
    - 当前进程共享的 BackendServiceSettings。
    """

    return BackendServiceSettings()


def startup_parallelism_limit(configured: int) -> int:
    """按主机资源限制启动并行数，不调整运行期计算线程与模型预热参数。"""
    if configured <= 2:
        return configured
    import psutil

    cores = psutil.cpu_count() or 1
    if cores < 8 or psutil.virtual_memory().available < 8 * 1024**3:
        return 2
    return min(3, configured) if cores < 16 else configured
