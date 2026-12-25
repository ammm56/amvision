"""workflow trigger source 仓储接口定义。"""

from __future__ import annotations

from typing import Protocol

from backend.service.domain.workflows.workflow_trigger_source_records import (
    WorkflowTriggerSource,
)


class WorkflowTriggerSourceRepository(Protocol):
    """定义 WorkflowTriggerSource 的最小读写接口。"""

    def count_application_trigger_sources(
        self, project_id: str, application_ids: tuple[str, ...],
    ) -> dict[str, int]:
        """批量统计指定项目内各应用的触发入口数量。"""
        ...

    def save_trigger_source(self, trigger_source: WorkflowTriggerSource) -> None:
        """保存一条 WorkflowTriggerSource。"""

        ...

    def get_trigger_source(
        self, trigger_source_id: str
    ) -> WorkflowTriggerSource | None:
        """按 id 读取一条 WorkflowTriggerSource。"""

        ...

    def list_trigger_sources(
        self, project_id: str
    ) -> tuple[WorkflowTriggerSource, ...]:
        """按 Project id 列出 WorkflowTriggerSource。"""

        ...

    def list_enabled_trigger_sources(self) -> tuple[WorkflowTriggerSource, ...]:
        """列出当前标记为 enabled 的 WorkflowTriggerSource。"""

        ...

    def list_trigger_sources_by_kind(
        self, trigger_kind: str
    ) -> tuple[WorkflowTriggerSource, ...]:
        """按 TriggerSource 类型列出资源。"""

        ...

    def list_trigger_sources_by_runtime(
        self, workflow_runtime_id: str, *, enabled_only: bool = False
    ) -> tuple[WorkflowTriggerSource, ...]:
        """按 Runtime id 列出绑定的 TriggerSource；enabled_only=True 时仅返回已启用入口。"""

        ...

    def has_trigger_sources_for_runtime(self, workflow_runtime_id: str) -> bool:
        """判断 Runtime 是否仍绑定任意 TriggerSource。"""

        ...

    def delete_trigger_source(self, trigger_source_id: str) -> bool:
        """按 id 删除一条 WorkflowTriggerSource。

        参数：
        - trigger_source_id：目标 TriggerSource id。

        返回：
        - bool：存在并已删除时返回 True；不存在时返回 False。
        """

        ...
