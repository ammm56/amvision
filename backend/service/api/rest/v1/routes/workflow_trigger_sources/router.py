"""WorkflowTriggerSource REST 路由。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status

from backend.contracts.workflows import WorkflowTriggerSourceContract
from backend.contracts.workflows.resource_semantics import (
    WorkflowTriggerKind,
    WorkflowTriggerRuntimeState,
)
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.rest.v1.pagination import (
    DEFAULT_LIST_LIMIT,
    MAX_LIST_LIMIT,
    paginate_sequence,
)
from backend.service.api.rest.v1.routes.workflow_trigger_sources.health import (
    WorkflowTriggerSourceHealthResponse,
    build_trigger_source_health_response,
)
from backend.service.api.rest.v1.routes.workflow_trigger_sources.responses import (
    build_trigger_source_contract,
)
from backend.service.api.rest.v1.routes.workflow_trigger_sources.schemas import (
    DirectoryPollProgressChangeBody,
    DirectoryPollProgressResponse,
    TriggerCreationResultBody,
    TriggerCreationResultResponse,
    TriggerDirectoryCheckBody,
    TriggerDirectoryCheckResponse,
    WorkflowTriggerCapabilitiesResponse,
    WorkflowTriggerConfigurationUpdateBody,
    WorkflowTriggerSourceCreateRequestBody,
)
from backend.service.api.rest.v1.routes.workflow_trigger_sources.services import (
    build_trigger_source_service,
    ensure_project_visible,
)
from backend.service.application.workflows.trigger_sources import (
    WorkflowTriggerSourceCreateRequest,
)
from backend.service.infrastructure.integrations.directory._directory_trigger_support import (
    check_trigger_directory,
)


workflow_trigger_sources_router = APIRouter(
    prefix="/workflows/trigger-sources", tags=["workflow-trigger-sources"]
)


def _refresh_status_monitor(
    request: Request, workflow_runtime_id: str | None = None
) -> None:
    """触发入口生命周期变更后局部刷新关联运行实例状态，避免反复触发全量扫描。"""
    monitor = getattr(request.app.state, "service_status_monitor", None)
    if monitor is None:
        return
    if workflow_runtime_id is not None and hasattr(monitor, "notify_runtime_changed"):
        monitor.notify_runtime_changed(workflow_runtime_id)
    elif hasattr(monitor, "refresh_coalesced"):
        monitor.refresh_coalesced()
    else:
        monitor.refresh()


@workflow_trigger_sources_router.get(
    "/configuration/capabilities", response_model=WorkflowTriggerCapabilitiesResponse
)
def get_workflow_trigger_capabilities(
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))
    ],
    project_id: Annotated[str, Query(description="所属 Project id")],
) -> WorkflowTriggerCapabilitiesResponse:
    """读取服务实际注册的触发协议。"""

    ensure_project_visible(principal=principal, project_id=project_id)
    service = build_trigger_source_service(request)
    broker = getattr(request.app.state, "local_buffer_broker_supervisor", None)
    return WorkflowTriggerCapabilitiesResponse(
        trigger_kinds=service.list_available_trigger_kinds(),
        zeromq_image_ref=broker is not None and broker.is_running,
    )


@workflow_trigger_sources_router.post(
    "/configuration/creation-result",
    response_model=TriggerCreationResultResponse,
)
def resolve_workflow_trigger_creation(
    body: TriggerCreationResultBody,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> TriggerCreationResultResponse:
    """核对本次创建或安全结束迟到的原请求。"""

    ensure_project_visible(principal=principal, project_id=body.project_id)
    outcome, checked_at, source = build_trigger_source_service(
        request
    ).resolve_creation_attempt(
        project_id=body.project_id,
        source_id=body.trigger_source_id,
        attempt_id=body.creation_request_id,
        principal_id=principal.principal_id,
    )
    return TriggerCreationResultResponse(
        state=outcome,
        checked_at=checked_at,
        source=build_trigger_source_contract(source, request=request)
        if source is not None
        else None,
    )


@workflow_trigger_sources_router.post(
    "/configuration/directory-check",
    response_model=TriggerDirectoryCheckResponse,
)
def check_workflow_trigger_directory(
    body: TriggerDirectoryCheckBody,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> TriggerDirectoryCheckResponse:
    """检查服务进程能否读取选定目录，响应不包含文件内容。"""

    ensure_project_visible(principal=principal, project_id=body.project_id)
    state, directory_path = check_trigger_directory(body.directory_path.strip())
    return TriggerDirectoryCheckResponse(state=state, directory_path=directory_path)


@workflow_trigger_sources_router.post(
    "",
    response_model=WorkflowTriggerSourceContract,
    status_code=status.HTTP_201_CREATED,
)
def create_workflow_trigger_source(
    body: WorkflowTriggerSourceCreateRequestBody,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> WorkflowTriggerSourceContract:
    """创建一条 WorkflowTriggerSource。"""

    ensure_project_visible(principal=principal, project_id=body.project_id)
    trigger_source = build_trigger_source_service(request).create_trigger_source(
        WorkflowTriggerSourceCreateRequest(
            trigger_source_id=body.trigger_source_id,
            project_id=body.project_id,
            display_name=body.display_name,
            entry_id=body.entry_id,
            trigger_kind=body.trigger_kind,
            workflow_runtime_id=body.workflow_runtime_id,
            expected_runtime_revision_id=body.expected_runtime_revision_id,
            submit_mode=body.submit_mode,
            enabled=body.enabled,
            transport_config=dict(body.transport_config),
            match_rule=dict(body.match_rule),
            input_binding_mapping=dict(body.input_binding_mapping),
            result_mapping=dict(body.result_mapping),
            default_execution_metadata=dict(body.default_execution_metadata),
            ack_policy=body.ack_policy,
            result_mode=body.result_mode,
            reply_timeout_seconds=body.reply_timeout_seconds,
            debounce_window_ms=body.debounce_window_ms,
            idempotency_key_path=body.idempotency_key_path,
            metadata=dict(body.metadata),
        ),
        created_by=principal.principal_id,
    )
    _refresh_status_monitor(request, trigger_source.workflow_runtime_id)
    return build_trigger_source_contract(trigger_source, request=request)


@workflow_trigger_sources_router.get(
    "", response_model=list[WorkflowTriggerSourceContract]
)
def list_workflow_trigger_sources(
    project_id: Annotated[str, Query(description="所属 Project id")],
    request: Request,
    response: Response,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))
    ],
    offset: Annotated[int, Query(ge=0, description="结果偏移量")] = 0,
    limit: Annotated[
        int, Query(ge=1, le=MAX_LIST_LIMIT, description="最大返回数量")
    ] = DEFAULT_LIST_LIMIT,
    workflow_runtime_id: Annotated[
        str | None,
        Query(description="可选 WorkflowAppRuntime id 精确过滤"),
    ] = None,
    search: Annotated[
        str | None, Query(max_length=200, description="按名称搜索，忽略大小写")
    ] = None,
    trigger_kind: Annotated[
        WorkflowTriggerKind | None, Query(description="按入口类型过滤")
    ] = None,
    observed_state: Annotated[
        WorkflowTriggerRuntimeState | None, Query(description="按已记录运行状态过滤")
    ] = None,
    include_references: Annotated[
        bool, Query(description="是否附带应用与运行实例摘要")
    ] = True,
    live_trigger_times: Annotated[
        bool, Query(description="是否读取当前页入口的实时触发时间")
    ] = False,
) -> list[WorkflowTriggerSourceContract]:
    """按项目和筛选条件列出 WorkflowTriggerSource，筛选先于分页。"""

    ensure_project_visible(principal=principal, project_id=project_id)
    service = build_trigger_source_service(request)
    trigger_sources = service.list_trigger_sources(
        project_id=project_id,
        workflow_runtime_id=workflow_runtime_id,
    )
    query = (search or "").strip().casefold()
    filtered_sources = tuple(
        source
        for source in trigger_sources
        if (
            not query
            or query in (source.display_name or source.trigger_source_id).casefold()
        )
        and (trigger_kind is None or source.trigger_kind == trigger_kind)
        and (observed_state is None or source.observed_state == observed_state)
    )
    paged_items = paginate_sequence(
        filtered_sources, response=response, offset=offset, limit=limit
    )
    response_items = []
    for item in paged_items:
        contract = build_trigger_source_contract(
            item, request=request, include_references=include_references
        )
        if live_trigger_times:
            health = build_trigger_source_health_response(
                service.build_trigger_source_health(item)
            )
            contract = contract.model_copy(
                update={"last_triggered_at": health.last_triggered_at}
            )
        response_items.append(contract)
    return response_items


@workflow_trigger_sources_router.get(
    "/{trigger_source_id}", response_model=WorkflowTriggerSourceContract
)
def get_workflow_trigger_source(
    trigger_source_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))
    ],
) -> WorkflowTriggerSourceContract:
    """读取一条 WorkflowTriggerSource。"""

    trigger_source = build_trigger_source_service(request).get_visible_trigger_source(
        trigger_source_id,
        visible_project_ids=principal.project_ids,
    )
    return build_trigger_source_contract(trigger_source, request=request)


@workflow_trigger_sources_router.patch(
    "/{trigger_source_id}/configuration", response_model=WorkflowTriggerSourceContract
)
def update_workflow_trigger_configuration(
    trigger_source_id: str,
    body: WorkflowTriggerConfigurationUpdateBody,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> WorkflowTriggerSourceContract:
    """编辑已确认停用的入口。"""

    service = build_trigger_source_service(request)
    service.get_visible_trigger_source(
        trigger_source_id, visible_project_ids=principal.project_ids
    )
    source = service.update_trigger_configuration(
        trigger_source_id, **body.model_dump(), updated_by=principal.principal_id
    )
    _refresh_status_monitor(request, source.workflow_runtime_id)
    return build_trigger_source_contract(source, request=request)


@workflow_trigger_sources_router.get(
    "/{trigger_source_id}/scan-progress", response_model=DirectoryPollProgressResponse
)
def get_directory_poll_progress(
    trigger_source_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))
    ],
) -> DirectoryPollProgressResponse:
    """读取目录轮询的扫描统计和进度。"""

    service = build_trigger_source_service(request)
    source = service.get_visible_trigger_source(
        trigger_source_id, visible_project_ids=principal.project_ids
    )
    return DirectoryPollProgressResponse.model_validate(
        service.get_directory_poll_progress(source)
    )


@workflow_trigger_sources_router.post(
    "/{trigger_source_id}/scan-progress", response_model=DirectoryPollProgressResponse
)
def change_directory_poll_progress(
    trigger_source_id: str,
    body: DirectoryPollProgressChangeBody,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> DirectoryPollProgressResponse:
    """恢复或重置已确认停用的目录轮询入口进度。"""

    service = build_trigger_source_service(request)
    service.get_visible_trigger_source(
        trigger_source_id, visible_project_ids=principal.project_ids
    )
    progress = service.change_directory_poll_progress(
        trigger_source_id, **body.model_dump(), updated_by=principal.principal_id
    )
    return DirectoryPollProgressResponse.model_validate(progress)


@workflow_trigger_sources_router.post(
    "/{trigger_source_id}/enable", response_model=WorkflowTriggerSourceContract
)
def enable_workflow_trigger_source(
    trigger_source_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> WorkflowTriggerSourceContract:
    """启用一条 WorkflowTriggerSource。"""

    trigger_source_service = build_trigger_source_service(request)
    trigger_source_service.get_visible_trigger_source(
        trigger_source_id,
        visible_project_ids=principal.project_ids,
    )
    trigger_source = trigger_source_service.enable_trigger_source(
        trigger_source_id,
        updated_by=principal.principal_id,
    )
    _refresh_status_monitor(request, trigger_source.workflow_runtime_id)
    return build_trigger_source_contract(trigger_source, request=request)


@workflow_trigger_sources_router.post(
    "/{trigger_source_id}/disable", response_model=WorkflowTriggerSourceContract
)
def disable_workflow_trigger_source(
    trigger_source_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> WorkflowTriggerSourceContract:
    """停用一条 WorkflowTriggerSource。"""

    trigger_source_service = build_trigger_source_service(request)
    trigger_source_service.get_visible_trigger_source(
        trigger_source_id,
        visible_project_ids=principal.project_ids,
    )
    trigger_source = trigger_source_service.disable_trigger_source(
        trigger_source_id,
        updated_by=principal.principal_id,
    )
    _refresh_status_monitor(request, trigger_source.workflow_runtime_id)
    return build_trigger_source_contract(trigger_source, request=request)


@workflow_trigger_sources_router.delete(
    "/{trigger_source_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_workflow_trigger_source(
    trigger_source_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> Response:
    """删除一条 WorkflowTriggerSource。"""

    return _delete_visible_trigger_source(
        trigger_source_id, request, principal, require_stopped=False
    )


@workflow_trigger_sources_router.delete(
    "/{trigger_source_id}/stopped", status_code=status.HTTP_204_NO_CONTENT
)
def delete_stopped_workflow_trigger_source(
    trigger_source_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))
    ],
) -> Response:
    """仅删除已停用且确认停止的 WorkflowTriggerSource。"""

    return _delete_visible_trigger_source(
        trigger_source_id, request, principal, require_stopped=True
    )


def _delete_visible_trigger_source(
    trigger_source_id: str,
    request: Request,
    principal: AuthenticatedPrincipal,
    *,
    require_stopped: bool,
) -> Response:
    """校验项目可见性，再按入口的删除方式交给服务处理。"""

    trigger_source_service = build_trigger_source_service(request)
    existing = trigger_source_service.get_visible_trigger_source(
        trigger_source_id,
        visible_project_ids=principal.project_ids,
    )
    trigger_source_service.delete_trigger_source(
        trigger_source_id, require_stopped=require_stopped
    )
    _refresh_status_monitor(request, existing.workflow_runtime_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@workflow_trigger_sources_router.get(
    "/{trigger_source_id}/health",
    response_model=WorkflowTriggerSourceHealthResponse,
)
def get_workflow_trigger_source_health(
    trigger_source_id: str,
    request: Request,
    principal: Annotated[
        AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))
    ],
) -> WorkflowTriggerSourceHealthResponse:
    """读取一条 WorkflowTriggerSource 的健康摘要。"""

    trigger_source_service = build_trigger_source_service(request)
    trigger_source_service.get_visible_trigger_source(
        trigger_source_id,
        visible_project_ids=principal.project_ids,
    )
    return build_trigger_source_health_response(
        trigger_source_service.get_trigger_source_health(trigger_source_id)
    )
