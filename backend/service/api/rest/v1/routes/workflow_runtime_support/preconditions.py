"""Workflow 调用前置条件头；保留顶层 JSON 公开输入兼容性。"""

from typing import Annotated

from fastapi import Depends, Header

from backend.service.application.workflows.runtime.invokes import (
    WorkflowRuntimeInvokeRequest,
    normalize_runtime_invoke_request,
)


async def runtime_preconditions(
    app_version: Annotated[str | None, Header(alias="X-Amvision-Expected-App-Version", min_length=1, max_length=128)] = None,
    generation: Annotated[int | None, Header(alias="X-Amvision-Expected-Runtime-Generation", ge=0)] = None,
) -> dict:
    """在请求协程内校验已解析的版本和代次头，先于 multipart 文件读取，无需线程池。"""
    request = normalize_runtime_invoke_request(WorkflowRuntimeInvokeRequest(
        expected_app_version_id=app_version, expected_runtime_generation=generation,
    ))
    return {"expected_app_version_id": request.expected_app_version_id,
            "expected_runtime_generation": request.expected_runtime_generation}


async def sync_runtime_preconditions(
    conditions: Annotated[dict, Depends(runtime_preconditions)],
    worker: Annotated[str | None, Header(alias="X-Amvision-Expected-Group-Worker", min_length=1, max_length=256)] = None,
) -> dict:
    """同步操作可绑定当前组的 Worker，防止同版重启后执行旧界面的请求。"""
    return {**conditions, "expected_group_worker_id": worker}
