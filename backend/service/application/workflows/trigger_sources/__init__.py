"""workflow trigger source 应用服务包。"""

from typing import TYPE_CHECKING

from backend.service.application.workflows.trigger_sources.input_binding_mapper import (
    InputBindingMapper,
)
from backend.service.application.workflows.trigger_sources.protocol_adapter import (
    WorkflowTriggerEventHandler,
    WorkflowTriggerProtocolAdapter,
)
from backend.service.application.workflows.trigger_sources.result_dispatcher import (
    WorkflowResultDispatcher,
)
from backend.service.application.workflows.trigger_sources.trigger_event_normalizer import (
    RawTriggerEvent,
    TriggerEventNormalizer,
)

if TYPE_CHECKING:
    from .trigger_source_service import WorkflowTriggerSourceCreateRequest, WorkflowTriggerSourceService


def __getattr__(name: str):
    """Worker 只交付结果，按需加载触发管理服务及目录监听依赖。"""
    if name in {"WorkflowTriggerSourceCreateRequest", "WorkflowTriggerSourceService"}:
        from . import trigger_source_service

        return getattr(trigger_source_service, name)
    raise AttributeError(name)


__all__ = [
    "InputBindingMapper",
    "RawTriggerEvent",
    "TriggerEventNormalizer",
    "WorkflowResultDispatcher",
    "WorkflowTriggerEventHandler",
    "WorkflowTriggerProtocolAdapter",
    "WorkflowTriggerSourceCreateRequest",
    "WorkflowTriggerSourceService",
]
