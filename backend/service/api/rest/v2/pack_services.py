"""项目服务管理与宿主业务适配。后台执行不保存或转发账号令牌。"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, Request

from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.rest.v1.routes.projects.services import (
    ensure_project_known_and_visible,
)
from backend.service.application.auth.local_auth_service import LocalAuthService
from backend.service.application.errors import (
    InvalidRequestError,
    PermissionDeniedError,
    ResourceConflictError,
)
from backend.service.application.node_pack_services.controller import Controller
from backend.service.application.node_pack_services.records import (
    Change,
    Create,
    Instance,
    Status,
)

router = APIRouter(prefix="/node-pack-services", tags=["node-pack-services"])
_MANAGE = ("node-packs:manage", "workflows:write")
Manager = Annotated[AuthenticatedPrincipal, Depends(require_scopes(*_MANAGE))]
Reader = Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))]
_SCOPES = {
    "training.anomaly.submit": ("models:read", "tasks:write"),
    "training.anomaly.get": ("tasks:read",),
    "deployment.detection.status": ("models:read",),
    "deployment.detection.start": ("models:read", "models:write"),
    "deployment.detection.stop": ("models:read", "models:write"),
    "inference.detection.run": ("models:read",),
}


def _controller(request: Request, principal: AuthenticatedPrincipal, project_id: str) -> Controller:
    """入口检查项目归属，非受管模式拒绝服务请求。"""
    ensure_project_known_and_visible(request=request, principal=principal, project_id=project_id)
    value = getattr(request.app.state, "node_pack_services", None)
    if value is None:
        raise ResourceConflictError("受管节点包服务未启用")
    return value


@router.get("")
def list_instances(project_id: str, request: Request, principal: Reader) -> list[Status]:
    """按项目列出脱敏状态。"""
    return _controller(request, principal, project_id).list(project_id)


@router.post("", status_code=201)
def create_instance(body: Create, request: Request, principal: Manager) -> Status:
    """创建默认停止的服务，不导入扩展。"""
    return _controller(request, principal, body.project_id).operate(body, principal.principal_id, "")


@router.post("/{instance_id}/operations")
def operate(instance_id: str, body: Change, request: Request, principal: Manager) -> Status:
    """显式配置、启动或停止，启动权限限定为批准的能力集合。"""
    controller = _controller(request, principal, body.project_id)
    kind = principal.metadata.get("auth_credential_kind")
    if body.action == "start":
        if kind not in (None, "session"):
            raise PermissionDeniedError("后台服务需要本地登录会话或静态账号授权")
        _require_capabilities(principal, body.capabilities)
    return controller.operate(body, principal.principal_id, "local" if kind else "static", instance_id)


def _require_capabilities(principal: AuthenticatedPrincipal, capabilities: list[str]) -> None:
    """只接受有明确平台业务路径的能力。"""
    for capability in capabilities:
        if capability not in _SCOPES:
            raise InvalidRequestError("平台不支持所请求的服务能力")
        require_scopes(*_SCOPES[capability])(principal)


class HostPlatform:
    """从现有本地账号和项目目录重新解析权限，业务始终限定到一个项目。"""

    def __init__(self, app):
        """记录宿主和事件循环，以复用原同步推理并发限制。"""
        self.app = app
        self.loop = asyncio.get_running_loop()

    def _principal(self, item: Instance) -> AuthenticatedPrincipal:
        """账号不存在、失效、静态身份歧义或授权缩减均拒绝。"""
        state = self.app.state
        settings = state.backend_service_settings
        if not settings.auth.bearer_auth_enabled():
            raise PermissionDeniedError()
        if item.provider == "local" and settings.auth.local_session_auth_enabled():
            account = LocalAuthService(settings=settings, session_factory=state.session_factory).get_user(item.actor)
            if not account.is_active:
                raise PermissionDeniedError()
        elif item.provider == "static":
            matches = [token for token in settings.auth.static_tokens if token.principal_id == item.actor]
            if len(matches) != 1:
                raise PermissionDeniedError()
            account = matches[0]
        else:
            raise PermissionDeniedError()
        principal = AuthenticatedPrincipal(
            item.actor, account.principal_type, tuple(account.project_ids), tuple(account.scopes)
        )
        require_scopes(*_MANAGE)(principal)
        _require_capabilities(principal, item.capabilities)
        project_id = item.status.project_id
        ensure_project_known_and_visible(
            request=Request({"type": "http", "app": self.app}), principal=principal, project_id=project_id,
        )
        return AuthenticatedPrincipal(item.actor, account.principal_type, (project_id,), principal.scopes)

    def authorize(self, instance: Instance) -> None:
        """恢复、定期监督和业务发送前复核授权。"""
        self._principal(instance)

    def invoke(self, instance: Instance, capability: str, request_id: str, payload: dict) -> dict:
        """按能力分派至现有请求模型和业务服务，不接收任意路径或任意方法。"""
        principal = self._principal(instance)
        project = instance.status.project_id
        if capability not in instance.capabilities or payload.get("project_id", project) != project:
            raise PermissionDeniedError()
        _require_capabilities(principal, [capability])
        state = self.app.state
        submission = str(uuid5(NAMESPACE_URL, instance.status.instance_id + "/" + request_id))
        if capability == "training.anomaly.submit":
            from backend.service.api.rest.v1.routes.anomaly_training_tasks.router import (
                AnomalyTrainingTaskCreateRequestBody,
                create_anomaly_training_task,
            )
            from backend.service.application.tasks.model_submission import (
                ModelSubmissionIdentity,
                model_submission_identity,
            )

            body = AnomalyTrainingTaskCreateRequestBody.model_validate({**payload, "project_id": project})
            if body.dataset_export_manifest_key:
                raise InvalidRequestError("训练仅支持数据集版本或导出编号")
            token = model_submission_identity.set(ModelSubmissionIdentity(submission, instance.actor))
            try:
                response = create_anomaly_training_task(body, principal, state.session_factory, state.dataset_storage)
                return response.model_dump(mode="json")
            finally:
                model_submission_identity.reset(token)
        if capability == "training.anomaly.get":
            from backend.service.api.rest.v1.routes.anomaly_training_tasks.router import (
                get_anomaly_training_task_detail,
            )

            response = get_anomaly_training_task_detail(payload["task_id"], principal, state.session_factory)
            return response.model_dump(mode="json", include={"task_id", "status", "state", "progress", "project_id"})

        deployment = payload.get("deployment_instance_id")
        if not isinstance(deployment, str) or not deployment:
            raise InvalidRequestError("需要目标部署实例")
        supervisor = state.detection_sync_deployment_process_supervisor
        if capability == "inference.detection.run":
            from backend.service.api.rest.v1.routes.detection_inference_tasks.router import (
                infer_detection_deployment_instance,
            )

            if set(payload) - {"project_id", "deployment_instance_id", "input_file_id", "image_base64",
                               "score_threshold", "model_type"}:
                raise InvalidRequestError("推理仅支持项目文件或内联图像")

            async def receive() -> dict:
                """为原推理输入校验器提供限定字段，不携带浏览器凭据。"""
                data = json.dumps({**payload, "save_result_image": False}).encode()
                return {"type": "http.request", "body": data, "more_body": False}

            request = Request({"type": "http", "app": self.app, "headers": []}, receive)
            request.state.request_id = submission
            future = asyncio.run_coroutine_threadsafe(infer_detection_deployment_instance(
                deployment, request, principal, state.session_factory, state.dataset_storage, supervisor,
            ), self.loop)
            response = future.result()
            return response.model_dump(mode="json", include={
                "request_id", "deployment_instance_id", "instance_id", "model_version_id", "model_build_id",
                "image_width", "image_height", "detection_count", "labels", "detections", "latency_ms",
            })

        from backend.service.api.rest.v1.routes.detection_deployments.sync import (
            get_detection_sync_deployment_status,
            start_detection_sync_deployment,
            stop_detection_sync_deployment,
        )

        action = {
            "deployment.detection.status": get_detection_sync_deployment_status,
            "deployment.detection.start": start_detection_sync_deployment,
            "deployment.detection.stop": stop_detection_sync_deployment,
        }[capability]
        response = action(deployment, principal, state.session_factory, state.dataset_storage, supervisor)
        return response.model_dump(mode="json", include={
            "deployment_instance_id", "desired_state", "observed_state", "generation", "process_state",
        })
