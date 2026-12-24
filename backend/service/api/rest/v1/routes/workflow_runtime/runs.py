"""workflow runtime run 和 invoke 路由。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue
from pydantic_core import to_json
from starlette.concurrency import run_in_threadpool

from backend.contracts.workflows import WorkflowRunContract, WorkflowRunEventContract
from backend.service.api.deps.auth import (
    AuthenticatedPrincipal,
    require_scopes,
    require_workflow_invoke,
)
from backend.service.api.rest.v1.pagination import (
    DEFAULT_LIST_LIMIT,
    MAX_LIST_LIMIT,
    set_pagination_headers,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.preconditions import (
    runtime_preconditions,
    sync_runtime_preconditions,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.responses import (
    build_workflow_app_invoke_result_payload as _build_workflow_app_invoke_result_payload,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.responses import (
    build_workflow_run_contract as _build_workflow_run_contract,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.responses import (
    build_workflow_run_event_contract as _build_workflow_run_event_contract,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.schemas import (
    WorkflowRuntimeInvokeRequestBody,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    build_workflow_runtime_service as _build_workflow_runtime_service,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    ensure_project_visible as _ensure_project_visible,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.services import (
    with_created_by as _with_created_by,
)
from backend.service.api.rest.v1.routes.workflow_runtime_support.uploads import (
    build_multipart_runtime_invoke_request as _build_multipart_runtime_invoke_request,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
    WorkflowRuntimeSyncInvokeResult,
)
from backend.service.domain.workflows.workflow_runtime_records import WorkflowRun

workflow_runtime_runs_router = APIRouter()


@workflow_runtime_runs_router.get("/app-runtimes/{workflow_runtime_id}/continuations")
def list_continuations(
    workflow_runtime_id: str, request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read", "tasks:read"))],
) -> dict:
    """查看需要等待、确认或核对的批次。"""
    service = _build_workflow_runtime_service(request)
    service.get_visible_workflow_app_runtime(workflow_runtime_id, visible_project_ids=principal.project_ids)
    return {"steps": service.worker_manager.continuations.list_steps(workflow_runtime_id)}


@workflow_runtime_runs_router.post("/app-runtimes/{workflow_runtime_id}/continuations/{step_id}/confirm")
def confirm_continuation(
    workflow_runtime_id: str, step_id: str, request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write", "tasks:read"))],
) -> dict:
    """人工确认只执行原任务后续分支，不重新提交原任务。"""
    service = _build_workflow_runtime_service(request)
    service.get_visible_workflow_app_runtime(workflow_runtime_id, visible_project_ids=principal.project_ids)
    return service.worker_manager.continuations.advance(workflow_runtime_id, step_id, actor=principal.principal_id)


@workflow_runtime_runs_router.post("/app-runtimes/{workflow_runtime_id}/continuations/{step_id}/reconcile")
def reconcile_continuation(
    workflow_runtime_id: str, step_id: str, request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read", "workflows:write", "tasks:read"))],
) -> dict:
    """人工核对已派发任务的终态，不执行任务或触发入口。"""
    service = _build_workflow_runtime_service(request)
    service.get_visible_workflow_app_runtime(workflow_runtime_id, visible_project_ids=principal.project_ids)
    return service.worker_manager.continuations.reconcile(workflow_runtime_id, step_id, actor=principal.principal_id)


class SdkEventBody(BaseModel):
    """每个图入口独立递增的正整数序号，事件值为 JSON。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    sequence: int = Field(ge=1, le=9223372036854775807)
    value: JsonValue


@workflow_runtime_runs_router.post("/app-runtimes/{workflow_runtime_id}/entries/{entry_id}/events")
def send_sdk_event(
    workflow_runtime_id: str,
    entry_id: str,
    body: SdkEventBody,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_workflow_invoke)],
    preconditions: Annotated[dict, Depends(sync_runtime_preconditions)],
) -> object:
    """仅允许向发布图中的 SDK 事件入口发送自定义值。"""
    from backend.service.application.workflows.sdk_events import dispatch_event

    service = _build_workflow_runtime_service(request)
    service.get_visible_workflow_app_runtime(workflow_runtime_id, visible_project_ids=principal.project_ids)
    if len(to_json(body.value)) > 65536:
        raise InvalidRequestError("SDK 事件内容超过 64 KiB")
    result = dispatch_event(service, workflow_runtime_id, entry_id, body.sequence, body.value,
                            principal.principal_id, preconditions)
    return _build_sync_invoke_response(result, response_mode="run")


def _resolve_input_bindings(body: WorkflowRuntimeInvokeRequestBody) -> dict[str, object]:
    """解析 runtime invoke 输入绑定。"""

    try:
        return body.resolve_input_bindings()
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc


def _normalize_response_mode(response_mode: str) -> str:
    """统一解析 workflow run 响应模式。"""

    normalized_mode = response_mode.strip().lower().replace("_", "-")
    if normalized_mode in {"app-result", "result", "run", "debug"}:
        return normalized_mode
    raise InvalidRequestError("response_mode 只能是 app-result、run 或 debug")


def _build_sync_invoke_response(invoke_result: WorkflowRuntimeSyncInvokeResult, *, response_mode: str) -> object:
    """按调用场景构建同步 invoke 响应。"""

    normalized_mode = _normalize_response_mode(response_mode)
    if normalized_mode in {"app-result", "result"}:
        payload = _build_workflow_app_invoke_result_payload(
            invoke_result.workflow_run,
            outputs=invoke_result.raw_outputs,
        )
        # 直接将校验后的公开契约写为 UTF-8，避免 FastAPI 再遍历整张图的
        # Base64 字段并分配中间 JSON 字符串。Response 仍由原有中间件发送。
        return Response(content=to_json(payload, by_alias=True), media_type="application/json")
    if normalized_mode == "run":
        return _build_workflow_run_contract(
            invoke_result.workflow_run,
            outputs=invoke_result.raw_outputs,
            template_outputs={},
            node_records=(),
        )
    if normalized_mode == "debug":
        return _build_workflow_run_contract(
            invoke_result.workflow_run,
            outputs=invoke_result.raw_outputs,
            template_outputs=invoke_result.raw_template_outputs,
            node_records=invoke_result.raw_node_records,
        )
    raise InvalidRequestError("response_mode 只能是 app-result、run 或 debug")


def _build_persisted_workflow_run_response(
    workflow_run: WorkflowRun,
    *,
    response_mode: str,
    raw_outputs: dict[str, object] | None = None,
) -> object:
    """按调用场景构建持久化 WorkflowRun 查询响应。"""

    normalized_mode = _normalize_response_mode(response_mode)
    if normalized_mode in {"app-result", "result"}:
        effective_outputs = dict(raw_outputs) if raw_outputs is not None else dict(workflow_run.outputs)
        return _build_workflow_app_invoke_result_payload(
            workflow_run,
            outputs=effective_outputs,
        )
    if normalized_mode == "run":
        return _build_workflow_run_contract(
            workflow_run,
            template_outputs={},
            node_records=(),
        )
    if normalized_mode == "debug":
        return _build_workflow_run_contract(workflow_run)
    raise InvalidRequestError("response_mode 只能是 app-result、run 或 debug")


@workflow_runtime_runs_router.post(
    "/app-runtimes/{workflow_runtime_id}/runs",
    response_model=WorkflowRunContract,
    status_code=status.HTTP_201_CREATED,
)
def create_workflow_run(
    workflow_runtime_id: str,
    body: WorkflowRuntimeInvokeRequestBody,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_workflow_invoke)],
    preconditions: Annotated[dict, Depends(runtime_preconditions)],
) -> WorkflowRunContract:
    """为已启动的 runtime 创建一条异步 WorkflowRun。"""

    _build_workflow_runtime_service(request).get_visible_workflow_app_runtime(
        workflow_runtime_id,
        visible_project_ids=principal.project_ids,
    )
    workflow_run = _build_workflow_runtime_service(request).create_workflow_run(
        workflow_runtime_id,
        WorkflowRuntimeInvokeRequest(
            input_bindings=_resolve_input_bindings(body),
            execution_metadata=_with_created_by(
                body.execution_metadata, principal.principal_id
            ),
            timeout_seconds=body.timeout_seconds,
            **preconditions,
        ),
        created_by=principal.principal_id,
    )
    return _build_workflow_run_contract(workflow_run)


@workflow_runtime_runs_router.post(
    "/app-runtimes/{workflow_runtime_id}/runs/upload",
    response_model=WorkflowRunContract,
    status_code=status.HTTP_201_CREATED,
)
async def create_workflow_run_upload(
    workflow_runtime_id: str,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_workflow_invoke)],
    preconditions: Annotated[dict, Depends(runtime_preconditions)],
) -> WorkflowRunContract:
    """为已启动的 runtime 创建一条支持 multipart 上传的异步 WorkflowRun。"""

    service = _build_workflow_runtime_service(request)
    workflow_app_runtime = await run_in_threadpool(
        service.get_visible_workflow_app_runtime,
        workflow_runtime_id,
        visible_project_ids=principal.project_ids,
    )
    invoke_request = await _build_multipart_runtime_invoke_request(
        request=request,
        workflow_app_runtime=workflow_app_runtime,
        created_by=principal.principal_id,
    )
    workflow_run = await run_in_threadpool(
        service.create_workflow_run,
        workflow_runtime_id,
        replace(invoke_request, **preconditions),
        created_by=principal.principal_id,
    )
    return _build_workflow_run_contract(workflow_run)


@workflow_runtime_runs_router.post(
    "/app-runtimes/{workflow_runtime_id}/invoke",
    response_model=None,
)
def invoke_workflow_app_runtime(
    workflow_runtime_id: str,
    body: WorkflowRuntimeInvokeRequestBody,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_workflow_invoke)],
    preconditions: Annotated[dict, Depends(sync_runtime_preconditions)],
    response_mode: Annotated[
        str,
        Query(
            description="同步调用响应模式：app-result 返回公开 App Result，run 返回运行回执，debug 返回完整调试 trace"
        ),
    ] = "app-result",
) -> object:
    """通过已启动的 runtime 发起一次同步调用。"""

    response_mode = _normalize_response_mode(response_mode)
    service = _build_workflow_runtime_service(request)
    service.get_visible_workflow_app_runtime(
        workflow_runtime_id,
        visible_project_ids=principal.project_ids,
    )
    invoke_result = service.invoke_workflow_app_runtime_with_response(
        workflow_runtime_id,
        WorkflowRuntimeInvokeRequest(
            public_response_only=response_mode != "debug",
            input_bindings=_resolve_input_bindings(body),
            execution_metadata=_with_created_by(
                body.execution_metadata, principal.principal_id
            ),
            timeout_seconds=body.timeout_seconds,
            **preconditions,
        ),
        created_by=principal.principal_id,
    )
    return _build_sync_invoke_response(invoke_result, response_mode=response_mode)


@workflow_runtime_runs_router.post(
    "/app-runtimes/{workflow_runtime_id}/invoke/upload",
    response_model=None,
)
async def invoke_workflow_app_runtime_upload(
    workflow_runtime_id: str,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_workflow_invoke)],
    preconditions: Annotated[dict, Depends(sync_runtime_preconditions)],
    response_mode: Annotated[
        str,
        Query(
            description="同步调用响应模式：app-result 返回公开 App Result，run 返回运行回执，debug 返回完整调试 trace"
        ),
    ] = "app-result",
) -> object:
    """通过 multipart 上传方式发起一次同步 workflow 调用。"""

    response_mode = _normalize_response_mode(response_mode)
    service = _build_workflow_runtime_service(request)
    workflow_app_runtime = await run_in_threadpool(
        service.get_visible_workflow_app_runtime,
        workflow_runtime_id,
        visible_project_ids=principal.project_ids,
    )
    invoke_request = await _build_multipart_runtime_invoke_request(
        request=request,
        workflow_app_runtime=workflow_app_runtime,
        created_by=principal.principal_id,
    )
    # 保持同步调用契约，但同步 IPC 等待不能占用 HTTP 事件循环。
    invoke_result = await run_in_threadpool(
        service.invoke_workflow_app_runtime_with_response,
        workflow_runtime_id,
        replace(invoke_request, public_response_only=response_mode != "debug", **preconditions),
        created_by=principal.principal_id,
    )
    return _build_sync_invoke_response(invoke_result, response_mode=response_mode)


@workflow_runtime_runs_router.get(
    "/runs",
    response_model=list[WorkflowRunContract],
)
def list_workflow_runs(
    project_id: Annotated[str, Query(description="所属 Project id")],
    request: Request,
    response: Response,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    workflow_runtime_id: Annotated[str | None, Query(description="可选运行实例 id 过滤")] = None,
    application_id: Annotated[str | None, Query(description="可选应用 id 过滤")] = None,
    state: Annotated[str | None, Query(description="可选运行状态过滤")] = None,
    workflow_app_version_id: Annotated[str | None, Query(description="执行版本 ID 精确过滤")] = None,
    q: Annotated[str | None, Query(max_length=200, description="执行编号包含的文字")] = None,
    started_from: Annotated[AwareDatetime | None, Query(description="开始时间下限，含时区和边界值")] = None,
    offset: Annotated[int, Query(ge=0, description="结果偏移量")] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_LIST_LIMIT, description="最大返回数量")] = DEFAULT_LIST_LIMIT,
) -> list[WorkflowRunContract]:
    """分页列出可见 Project 下的持久化 WorkflowRun 记录。"""

    _ensure_project_visible(principal=principal, project_id=project_id)
    runs, total_count = _build_workflow_runtime_service(request).list_workflow_runs(
        project_id=project_id,
        workflow_runtime_id=workflow_runtime_id,
        application_id=application_id,
        state=state,
        workflow_app_version_id=workflow_app_version_id,
        run_id_query=q,
        started_from=(
            started_from.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
            if started_from is not None else None
        ),
        offset=offset,
        limit=limit,
    )
    set_pagination_headers(
        response=response, offset=offset, limit=limit,
        page_count=len(runs), total_count=total_count,
    )
    return [_build_workflow_run_contract(item) for item in runs]


@workflow_runtime_runs_router.get(
    "/runs/{workflow_run_id}",
    response_model=None,
)
def get_workflow_run(
    workflow_run_id: str,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    response_mode: Annotated[
        str,
        Query(description="异步运行结果响应模式：app-result 返回公开 App Result，run 返回运行回执，debug 返回完整调试 trace"),
    ] = "app-result",
) -> object:
    """读取一条 WorkflowRun 或其公开 App Result。"""

    runtime_service = _build_workflow_runtime_service(request)
    workflow_run = runtime_service.get_visible_workflow_run(
        workflow_run_id,
        visible_project_ids=principal.project_ids,
    )
    normalized_mode = _normalize_response_mode(response_mode)
    raw_outputs = None
    if normalized_mode in {"app-result", "result"}:
        raw_outputs = runtime_service.get_raw_workflow_run_outputs(workflow_run_id)
    return _build_persisted_workflow_run_response(
        workflow_run,
        response_mode=normalized_mode,
        raw_outputs=raw_outputs,
    )


@workflow_runtime_runs_router.get(
    "/runs/{workflow_run_id}/events",
    response_model=list[WorkflowRunEventContract],
)
def get_workflow_run_events(
    workflow_run_id: str,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    after_sequence: Annotated[int | None, Query(description="只返回 sequence 大于该值的事件", ge=0)] = None,
    limit: Annotated[int | None, Query(description="最多返回多少条事件", ge=1, le=500)] = None,
) -> list[WorkflowRunEventContract]:
    """读取一条 WorkflowRun 的事件列表。"""

    runtime_service = _build_workflow_runtime_service(request)
    runtime_service.get_visible_workflow_run(
        workflow_run_id,
        visible_project_ids=principal.project_ids,
    )
    events = runtime_service.get_workflow_run_events(
        workflow_run_id,
        after_sequence=after_sequence,
        limit=limit,
    )
    return [_build_workflow_run_event_contract(item) for item in events]


@workflow_runtime_runs_router.post(
    "/runs/{workflow_run_id}/cancel",
    response_model=WorkflowRunContract,
)
def cancel_workflow_run(
    workflow_run_id: str,
    request: Request,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:write"))],
) -> WorkflowRunContract:
    """取消一条异步 WorkflowRun。"""

    _build_workflow_runtime_service(request).get_visible_workflow_run(
        workflow_run_id,
        visible_project_ids=principal.project_ids,
    )
    updated_run = _build_workflow_runtime_service(request).cancel_workflow_run(
        workflow_run_id,
        cancelled_by=principal.principal_id,
    )
    return _build_workflow_run_contract(updated_run)
