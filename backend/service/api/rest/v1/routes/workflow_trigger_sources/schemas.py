"""WorkflowTriggerSource REST 请求模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field
from backend.contracts.workflows import WorkflowTriggerSourceContract


class WorkflowTriggerSourceCreateRequestBody(BaseModel):
    """描述 WorkflowTriggerSource 创建请求体。

    字段：
    - trigger_source_id：触发源 id。
    - project_id：所属 Project id。
    - display_name：展示名称。
    - trigger_kind：触发类型。
    - workflow_runtime_id：绑定的 WorkflowAppRuntime id。
    - expected_runtime_revision_id：提交前已核对的 Runtime revision id。
    - submit_mode：提交模式。
    - enabled：创建后是否启用。
    - transport_config：协议连接配置。
    - match_rule：触发匹配规则。
    - input_binding_mapping：输入绑定映射。
    - result_mapping：结果回执映射。
    - default_execution_metadata：默认执行元数据。
    - ack_policy：接收确认策略。
    - result_mode：结果回执模式。
    - reply_timeout_seconds：同步回执超时秒数。
    - debounce_window_ms：去抖窗口毫秒数。
    - idempotency_key_path：幂等键来源路径。
    - metadata：附加元数据。
    """

    trigger_source_id: str = Field(description="触发源 id")
    project_id: str = Field(description="所属 Project id")
    entry_id: str | None = Field(default=None, min_length=1, max_length=256, description="发布图的目标入口标识，普通图留空")
    display_name: str = Field(description="展示名称")
    trigger_kind: str = Field(description="触发类型")
    workflow_runtime_id: str = Field(description="绑定的 WorkflowAppRuntime id")
    expected_runtime_revision_id: str | None = Field(
        default=None, min_length=1, description="提交前已核对的 Runtime revision id"
    )
    submit_mode: str = Field(default="sync", description="提交模式")
    enabled: bool = Field(default=False, description="创建后是否启用")
    transport_config: dict[str, object] = Field(
        default_factory=dict, description="协议连接配置"
    )
    match_rule: dict[str, object] = Field(
        default_factory=dict, description="触发匹配规则"
    )
    input_binding_mapping: dict[str, object] = Field(
        default_factory=dict, description="输入绑定映射"
    )
    result_mapping: dict[str, object] = Field(
        default_factory=dict, description="结果回执映射"
    )
    default_execution_metadata: dict[str, object] = Field(
        default_factory=dict, description="默认执行元数据"
    )
    ack_policy: str | None = Field(default=None, description="接收确认策略")
    result_mode: str | None = Field(default=None, description="结果回执模式")
    reply_timeout_seconds: int | None = Field(
        default=None, description="同步回执超时秒数"
    )
    debounce_window_ms: int | None = Field(default=None, description="去抖窗口毫秒数")
    idempotency_key_path: str | None = Field(default=None, description="幂等键来源路径")
    metadata: dict[str, object] = Field(default_factory=dict, description="附加元数据")


class WorkflowTriggerCapabilitiesResponse(BaseModel):
    """当前服务能配置的触发协议与 ZeroMQ 图片传输能力。"""

    trigger_kinds: list[str] = Field(description="已注册的触发协议")
    zeromq_image_ref: bool = Field(description="ZeroMQ 是否配置本地图像缓冲写入")


class TriggerCreationResultBody(BaseModel):
    """定位同一主体提交的原创建请求。"""

    project_id: str = Field(min_length=1, description="项目标识")
    trigger_source_id: str = Field(min_length=1, description="原入口标识")
    creation_request_id: str = Field(min_length=1, description="原创建请求 UUID")


class TriggerCreationResultResponse(BaseModel):
    """创建结果及服务端核对时间。"""

    state: Literal["created", "not_created", "removed"] = Field(
        description="已创建、未创建或创建后已删除"
    )
    checked_at: str = Field(description="核对时间")
    source: WorkflowTriggerSourceContract | None = Field(description="核对到的入口")


class TriggerDirectoryCheckBody(BaseModel):
    """检查配置指向的服务端目录。"""

    project_id: str = Field(min_length=1, description="项目标识")
    directory_path: str = Field(
        min_length=1, max_length=4096, description="服务端绝对路径"
    )


class TriggerDirectoryCheckResponse(BaseModel):
    """服务进程的目录访问检查结果。"""

    state: Literal["available", "invalid", "missing", "denied", "unavailable"]
    directory_path: str


class WorkflowTriggerConfigurationUpdateBody(BaseModel):
    """编辑停用入口时提交的完整可编辑配置。"""

    expected_updated_at: str = Field(
        min_length=1, description="编辑前的入口 updated_at"
    )
    expected_runtime_revision_id: str = Field(
        min_length=1, description="已核对的实例修订版本"
    )
    workflow_runtime_id: str | None = Field(
        default=None, min_length=1, description="原运行实例已删除时明确选定的新实例"
    )
    operation_id: str = Field(
        min_length=1, max_length=100, description="本次写入标识，用于结果回查"
    )
    entry_id: str | None = Field(default=None, min_length=1, max_length=256, description="发布图的目标入口标识，普通图留空")
    display_name: str = Field(min_length=1, max_length=120, description="展示名称")
    transport_config: dict[str, object] = Field(description="协议连接配置")
    input_binding_mapping: dict[str, object] = Field(description="输入绑定映射")
    result_mapping: dict[str, object] = Field(description="结果回执映射")
    default_execution_metadata: dict[str, object] = Field(description="默认执行设置")
    result_mode: str = Field(description="结果回执模式")
    reply_timeout_seconds: int | None = Field(description="同步回执超时秒数")
    match_rule: dict[str, object] | None = Field(default=None, description="PLC 匹配条件，省略时沿用原配置")
    rescan_confirmed: bool = Field(default=False, description="已确认按新规则重新扫描")


class DirectoryPollProgressChangeBody(BaseModel):
    """恢复或重置停用入口的目录轮询进度。"""

    action: Literal["restore", "rescan"] = Field(
        description="恢复备份或下次启用时重新扫描"
    )
    expected_updated_at: str = Field(
        min_length=1, description="已核对的入口 updated_at"
    )
    operation_id: str = Field(min_length=1, max_length=100, description="本次写入标识")


class DirectoryPollScanSummary(BaseModel):
    """最近完成的扫描统计。"""

    last_scan_at: str = Field(description="扫描时间")
    last_visible_count: int = Field(description="可见文件数")
    last_new_candidate_count: int = Field(description="新候选数")
    last_batch_file_count: int = Field(description="已提交文件数")


class DirectoryPollProgressOperation(BaseModel):
    """最近一次进度操作的确认结果。"""

    action: Literal["restore", "rescan"] = Field(description="进度操作")
    operation_id: str = Field(description="提交操作时提供的标识")


class DirectoryPollProgressResponse(BaseModel):
    """目录轮询扫描与持久化进度。"""

    state: Literal[
        "initial", "ready", "missing", "invalid", "incompatible", "disabled"
    ] = Field(description="进度状态")
    updated_at: str = Field(description="入口更新时间")
    enabled: bool = Field(description="入口是否启用")
    confirmed_stopped: bool = Field(description="是否已确认停用")
    scanning: bool = Field(description="是否正在扫描")
    last_scan: DirectoryPollScanSummary | None = Field(description="最近完成的扫描")
    last_error: str | None = Field(description="最近扫描错误")
    checkpoint_path: str | None = Field(default=None, description="当前入口的扫描进度文件完整路径")
    checkpoint_sequence: int | None = Field(default=None, description="进度文件记录的批次序号")
    checkpoint_from_backup: bool = Field(default=False, description="进度数值是否来自已校验的备份")
    recorded_count: int | None = Field(description="已记录的文件数")
    checkpoint_updated_at: str | None = Field(description="进度保存时间")
    restore_available: bool = Field(description="是否有已校验的可用备份")
    operation: DirectoryPollProgressOperation | None = Field(
        description="最近一次进度操作"
    )
