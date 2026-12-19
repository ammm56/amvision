"""项目中部署、工作流实例、触发入口的下次启动策略。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from backend.service.api.deps.auth import (
    AuthenticatedPrincipal,
    require_principal,
    require_scopes,
)
from backend.service.api.rest.v1.routes.system.services import require_session_factory
from backend.service.application.errors import PermissionDeniedError
from backend.service.infrastructure.persistence.startup_policy import (
    ResourceKind,
    StartupPolicy,
    resource_policy,
)

router = APIRouter(prefix="/projects/{project_id}/startup-policy")


class StartupPolicyBody(BaseModel):
    """只允许更新启动策略，不能修改运行状态。"""

    model_config = ConfigDict(extra="forbid")
    policy: StartupPolicy


def _access(request: Request, principal: AuthenticatedPrincipal, project_id: str,
            kind: ResourceKind, resource_id: str, policy: StartupPolicy | None = None) -> StartupPolicyBody:
    """沿用对应资源的读写权限，并隔离不同项目。"""
    if principal.project_ids and project_id not in principal.project_ids:
        raise PermissionDeniedError("当前主体无权访问该项目")
    scope = "models" if kind == "deployments" else "workflows"
    require_scopes(f"{scope}:read")(principal)
    if policy is not None:
        require_scopes(f"{scope}:write")(principal)
    with require_session_factory(request).create_session() as session:
        result = resource_policy(session, kind, resource_id, project_id, policy)
        if policy is not None:
            session.commit()
    return StartupPolicyBody(policy=result)


@router.get("/{kind}/{resource_id}")
def read_policy(request: Request, project_id: str, kind: ResourceKind, resource_id: str,
                principal: Annotated[AuthenticatedPrincipal, Depends(require_principal)]) -> StartupPolicyBody:
    """旧记录默认随系统启动。"""
    return _access(request, principal, project_id, kind, resource_id)


@router.put("/{kind}/{resource_id}")
def update_policy(request: Request, project_id: str, kind: ResourceKind, resource_id: str,
                  body: StartupPolicyBody,
                  principal: Annotated[AuthenticatedPrincipal, Depends(require_principal)]) -> StartupPolicyBody:
    """保存策略，不启停当前实例或入口。"""
    return _access(request, principal, project_id, kind, resource_id, body.policy)
