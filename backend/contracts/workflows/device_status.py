"""正式工作流健康摘要中的独立设备状态，禁止透传驱动对象和任意字典。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 确保同一份计数可在 Python 和浏览器精确表示。
_Counter = Annotated[int, Field(ge=0, le=2**53 - 1)]
_Label = Annotated[str, Field(max_length=128)]
_Time = Annotated[str, Field(max_length=48)]
# 动作标识及其执行条件由节点包声明，宿主只限制格式和数量。
_Action = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class RuntimeDeviceAction(BaseModel):
    """指定设备维护操作及其前置条件。

    provider 与 serial_number 指向已登记设备，state_token 对应最近观察的状态。
    修订、部署代次和 Worker 实例必须同时匹配。reason 和 confirmed 供确认与审计。
    """

    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, str_strip_whitespace=True
    )

    format_id: Literal["amvar.runtime-device-action.v1"]
    action: _Action
    provider: _Label = Field(min_length=1)
    serial_number: _Label = Field(min_length=1)
    state_token: _Label = Field(min_length=1)
    workflow_runtime_revision_id: str = Field(min_length=1, max_length=256)
    runtime_generation: int = Field(gt=0, le=2**53 - 1)
    worker_instance_id: str = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=1, max_length=256)
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def require_confirmation(cls, value: object) -> bool:
        """拒绝与 True 等值的数字，要求明确的布尔确认。"""
        if value is not True:
            raise ValueError("设备操作需要明确确认")
        return True


class RuntimeDeviceStatus(BaseModel):
    """设备提供方与序列号标识当前 Worker 内的设备，connection_id 标识当前连接。

    state、available、waiting_external 分别表达设备状态、能否借用和等待外部事件。
    detection 表示巡检方式。三个 *_at 字段使用带时区的 ISO 时间。
    state_token 绑定本次操作对应的状态，actions 列出当前允许的操作。
    重连尝试、成功和连续失败独立计数，错误仅保留最近的说明、阶段及驱动码。
    """

    model_config = ConfigDict(strict=True, extra="ignore", frozen=True)

    format_id: Literal["amvar.runtime-device-status.v1"]
    provider: _Label = Field(min_length=1)
    serial_number: _Label = Field(min_length=1)
    model: _Label | None = None
    transport: _Label | None = None
    connection_id: _Label | None = None
    state: Literal[
        "connecting",
        "idle",
        "leased",
        "checking",
        "backoff",
        "blocked",
        "released",
        "stopping",
        "closed",
    ]
    available: bool
    state_token: _Label | None = Field(default=None, min_length=1)
    actions: list[_Action] = Field(default_factory=list, max_length=16)
    waiting_external: bool = False
    detection: Literal["callback+poll", "poll"] | None = None
    last_probe_at: _Time | None = None
    last_frame_at: _Time | None = None
    next_retry_at: _Time | None = None
    reconnect_attempts: _Counter = 0
    reconnect_count: _Counter = 0
    consecutive_failures: _Counter = 0
    last_error: str | None = Field(default=None, max_length=512)
    last_stage: _Label | None = None
    sdk_code: _Label | None = None

    def allows_action(self, request: RuntimeDeviceAction) -> bool:
        """核对目标、状态令牌和提供方当前公布的操作。"""
        return (
            self.provider == request.provider
            and self.serial_number == request.serial_number
            and self.state_token == request.state_token
            and request.action in self.actions
        )

    def matches_action_result(self, request: RuntimeDeviceAction) -> bool:
        """确认维护回执指向同一设备且已撤销操作前的令牌。"""
        return (
            self.provider == request.provider
            and self.serial_number == request.serial_number
            and self.state_token != request.state_token
        )
