"""工作流应用迁移。沿用项目权限，与三维配方包和编辑器文档分开。"""

from typing import Annotated

from fastapi import APIRouter, File, Form, Header, Request, Response, UploadFile
from pydantic import ValidationError

from backend.contracts.workflows.app_package import (
    ExportSelection,
    ImportOptions,
    PackageModel,
)
from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.app_package_archive import MAX_BYTES, unpack
from backend.service.application.workflows.app_package_import import AppPackageService
from backend.service.application.workflows.app_package_operations import (
    commit,
    receipt,
    target_application_id,
)

from ..workflow_runtime_support.services import build_workflow_runtime_service
from ..workflow_trigger_sources.services import build_trigger_source_service
from .applications import _build_app_version_service
from .documents import _ensure_project_visible
from .measurement_resources import Reader, Writer

app_packages_router = APIRouter(prefix="/projects/{project_id}/app-packages")


class PreviewRequest(PackageModel):
    """已保存应用的项目内标识。"""

    application_id: str


def _service(request, project_id, principal):
    """检查项目可见性后才构建服务。"""
    _ensure_project_visible(principal=principal, project_id=project_id)
    broker = getattr(request.app.state, "local_buffer_broker_supervisor", None)
    return AppPackageService(
        project_id,
        _build_app_version_service(request),
        build_workflow_runtime_service(request),
        build_trigger_source_service(request),
        zeromq_image_ref=broker is not None and broker.is_running,
    )


@app_packages_router.post("/export/preview")
def export_preview(
    request: Request, project_id: str, body: PreviewRequest, principal: Reader
):
    """读取导出范围、依赖和并发校验指纹。"""
    return _service(request, project_id, principal).preview(body.application_id)


@app_packages_router.post(
    "/export",
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}}},
)
def export_app(
    request: Request, project_id: str, body: ExportSelection, principal: Reader
):
    """只在完整校验通过后发送 ZIP。"""
    return Response(
        _service(request, project_id, principal).download(body),
        media_type="application/zip",
        headers={
            "Content-Disposition": "attachment; filename=application.workflow-app.zip",
            "Cache-Control": "no-store",
        },
    )


Archive = Annotated[UploadFile, File()]
Options = Annotated[str, Form(max_length=1024 * 1024)]
_operation = Header(alias="Idempotency-Key", pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
OptionalOperation = Annotated[str | None, _operation]


def _options(value):
    """错误响应不得回显上传的配置和路径。"""
    try:
        return ImportOptions.model_validate_json(value)
    except ValidationError as error:
        raise InvalidRequestError("导入选项无效") from error


def _preview(service, principal, package, operation, options=None):
    """只预计算应用标识，不申请设备、不登记应用。"""
    content = package.file.read(MAX_BYTES + 1)
    app_id = target_application_id(service.project, principal.principal_id, operation, content) if operation else None
    return service.prepare(unpack(content), options, app_id=app_id or "import-preview")[0]


@app_packages_router.post("/import/preview")
def import_preview(
    request: Request, project_id: str, package: Archive, principal: Writer, operation: OptionalOperation = None
):
    """预检文件，不产生持久化操作。"""
    service = _service(request, project_id, principal)
    return _preview(service, principal, package, operation)


@app_packages_router.post("/import/validate")
def import_validate(
    request: Request,
    project_id: str,
    package: Archive,
    options: Options,
    principal: Writer,
    operation: OptionalOperation = None,
):
    """检查修改后的映射和协议参数。"""
    service = _service(request, project_id, principal)
    return _preview(service, principal, package, operation, _options(options))


@app_packages_router.post("/import", status_code=201)
def import_app(
    request: Request,
    project_id: str,
    package: Archive,
    options: Options,
    principal: Writer,
    operation: Annotated[str, _operation],
):
    """提交选中的配置，使用客户端生成的操作号核对中断结果。"""
    service = _service(request, project_id, principal)
    content = package.file.read(MAX_BYTES + 1)
    return commit(
        service,
        unpack(content),
        _options(options),
        principal.principal_id,
        operation,
        content,
    )


@app_packages_router.get("/imports/{operation_id}")
def import_result(
    request: Request, project_id: str, operation_id: str, principal: Writer
):
    """读取本次导入的持久化回执。"""
    return receipt(
        _service(request, project_id, principal), principal.principal_id, operation_id
    )
