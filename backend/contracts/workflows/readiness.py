"""供工作台和外部 SDK 使用的只读就绪契约，不包含运行配置或工件数据。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class AdmissionStatus(BaseModel):
    """可用性、当前占用和是否可接单分别报告。"""

    model_config = ConfigDict(extra="forbid")
    ready: bool
    busy: bool
    can_accept: bool
    reason: str | None


class TriggerAdmission(BaseModel):
    """只返回绑定标识、协议和监听状态。"""

    trigger_source_id: str
    trigger_kind: str
    ready: bool


class EntryAdmission(AdmissionStatus):
    """单条入口的实际组和 Worker 身份。"""

    entry_id: str
    kind: str
    display_name: str
    group_id: str
    group_name: str
    required: bool
    allow_when_degraded: bool
    worker_instance_id: str | None
    bindings: list[TriggerAdmission]


class WorkflowStatus(AdmissionStatus):
    """当前运行版本、代次和采样时间。"""

    format_id: Literal["amvar.workflow-status.v1"]
    project_id: str
    workflow_runtime_id: str
    workflow_app_version_id: str | None
    workflow_runtime_revision_id: str | None
    runtime_generation: int
    checked_at: str | None
    runtime_ready: bool
    failed_groups: list[str]


class WorkflowRuntimeStatus(WorkflowStatus):
    """实例就绪按必需组汇总，返回各入口的具体阻塞原因。"""

    entries: list[EntryAdmission]


class WorkflowEntryStatus(WorkflowStatus, EntryAdmission):
    """入口就绪可以与当前实例就绪不同。"""
