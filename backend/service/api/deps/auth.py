"""鉴权与权限依赖定义。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request, WebSocket
from starlette.concurrency import run_in_threadpool

from backend.service.application.auth.local_auth_service import LocalAuthService
from backend.service.application.auth.permissions import scope_granted
from backend.service.application.errors import (
    AuthenticationRequiredError,
    PermissionDeniedError,
    ServiceConfigurationError,
)
from backend.service.infrastructure.db.session import SessionFactory
from backend.service.settings import BackendServiceSettings


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    """描述通过鉴权后的调用主体。

    字段：
    - principal_id：主体 id。
    - principal_type：主体类型，例如 user、service-account、integration-endpoint。
    - project_ids：可访问的 Project id 列表。
    - scopes：当前主体持有的 scope 列表。
    - metadata：附加元数据。
    """

    principal_id: str
    principal_type: str
    project_ids: tuple[str, ...] = ()
    scopes: tuple[str, ...] = ()
    metadata: dict[str, object] = field(default_factory=dict)
    allowed_pages: tuple[str, ...] | None = None
    # 长连接可据此在凭据到期时停止订阅，无需逐帧查询账号。
    credential_expires_at: str | None = None


def get_optional_principal(request: Request) -> AuthenticatedPrincipal | None:
    """从请求头中解析当前请求的可选主体。

    参数：
    - request：当前 HTTP 请求。

    返回：
    - 当前请求对应的调用主体；当请求头中没有主体信息时返回 None。
    """

    principal = resolve_request_principal(request)
    if principal is None:
        return None
    request.state.principal = principal
    return principal


def resolve_request_principal(request: Request) -> AuthenticatedPrincipal | None:
    """解析一个 HTTP 请求对应的调用主体。

    参数：
    - request：当前 HTTP 请求。

    返回：
    - AuthenticatedPrincipal | None：解析得到的主体；没有任何认证材料时返回 None。

    异常：
    - AuthenticationRequiredError：当显式提供的 Bearer token 非法时抛出。
    """

    settings = _require_backend_service_settings(request.app)
    if settings.auth.bearer_auth_enabled():
        authorization_header = request.headers.get("authorization")
        if authorization_header is not None and authorization_header.strip():
            bearer_token = _parse_authorization_bearer_token(authorization_header)
            return _resolve_principal_from_bearer_token(
                application=request.app,
                bearer_token=bearer_token,
                auth_source="bearer-token",
            )
    return None


async def require_polling_principal(request: Request) -> AuthenticatedPrincipal:
    """合并同一轮已到达的只读状态查询。开始查库之前移除登记，不缓存鉴权结果。

    后到的请求始终重新查库，退出登录、撤权和令牌过期没有额外生效窗口。
    仅用于按同一 HTTP Bearer 凭据解析的只读查询，项目和 scope 仍逐次检查。
    """
    bearer = request.headers.get("authorization")
    if not bearer:
        raise AuthenticationRequiredError()
    state = request.app.state
    if not hasattr(state, "pending_status_readers"):
        state.pending_status_readers = {}
    pending = state.pending_status_readers
    key = (asyncio.get_running_loop(), bearer)

    async def read():
        # 包括启用 eager_task_factory 的事件循环，先确保请求已完成登记。
        await asyncio.sleep(0)
        pending.pop(key, None)
        return await run_in_threadpool(resolve_request_principal, request)

    task = pending.get(key)
    if task is None or task.done():
        task = asyncio.create_task(read())
        pending[key] = task
    principal = await asyncio.shield(task)
    if principal is None:
        raise AuthenticationRequiredError()
    request.state.principal = principal
    return principal


def resolve_socket_principal(socket: WebSocket) -> AuthenticatedPrincipal | None:
    """解析一个 WebSocket 连接对应的调用主体。

    参数：
    - socket：当前 WebSocket 连接。

    返回：
    - AuthenticatedPrincipal | None：解析得到的主体；没有任何认证材料时返回 None。

    异常：
    - AuthenticationRequiredError：当 Bearer token 或 access_token 非法时抛出。
    """

    settings = _require_backend_service_settings(socket.app)
    if settings.auth.bearer_auth_enabled() and settings.auth.websocket_query_token_enabled:
        access_token = socket.query_params.get("access_token")
        if access_token is not None and access_token.strip():
            return _resolve_principal_from_bearer_token(
                application=socket.app,
                bearer_token=access_token.strip(),
                auth_source="websocket-query-token",
            )

    if settings.auth.bearer_auth_enabled():
        authorization_header = socket.headers.get("authorization")
        if authorization_header is not None and authorization_header.strip():
            bearer_token = _parse_authorization_bearer_token(authorization_header)
            return _resolve_principal_from_bearer_token(
                application=socket.app,
                bearer_token=bearer_token,
                auth_source="bearer-token",
            )
    return None


async def require_principal(
    principal: Annotated[AuthenticatedPrincipal | None, Depends(get_optional_principal)],
) -> AuthenticatedPrincipal:
    """要求当前请求必须具备已鉴权主体。

    凭据解析和数据库访问仍由同步依赖 get_optional_principal 在线程池完成。
    此处仅判断已解析结果，直接在请求协程执行，避免再分配线程池任务。

    参数：
    - principal：当前请求解析得到的可选主体。

    返回：
    - 已鉴权主体。

    异常：
    - 当主体不存在时抛出 401。
    """

    if principal is None:
        raise AuthenticationRequiredError()

    return principal


def require_scopes(*required_scopes: str):
    """创建要求主体具备指定 scope 的依赖函数。

    参数：
    - required_scopes：当前接口要求的 scope 列表。

    返回：
    - 可直接挂到 Depends 上的依赖函数。
    """

    def dependency(
        principal: Annotated[AuthenticatedPrincipal, Depends(require_principal)],
    ) -> AuthenticatedPrincipal:
        """校验当前主体是否具备所需 scope。

        参数：
        - principal：当前请求对应的已鉴权主体。

        返回：
        - 通过校验的主体对象。

        异常：
        - 当缺少任一要求 scope 时抛出 403。
        """

        missing_scopes = tuple(
            scope for scope in required_scopes if not _scope_granted(principal.scopes, scope)
        )
        if missing_scopes:
            raise PermissionDeniedError(
                "当前主体缺少访问所需的 scope",
                details={"required_scopes": missing_scopes},
            )

        return principal

    return dependency


def require_any_scope_group(*groups: tuple[str, ...]):
    """允许满足任一完整 scope 组合，复用本请求主体，不重复查账号。"""

    async def dependency(
        principal: Annotated[AuthenticatedPrincipal, Depends(require_principal)],
    ) -> AuthenticatedPrincipal:
        """仅在请求协程内检查已解析主体的组合权限，不涉及 I/O。"""
        if not any(
            all(scope_granted(principal.scopes, scope) for scope in group)
            for group in groups
        ):
            raise PermissionDeniedError(
                "当前主体缺少操作权限", details={"scope_alternatives": groups}
            )
        return principal

    return dependency


require_workflow_invoke = require_any_scope_group(
    ("workflows:write",),
    ("workflows:read", "workflows:invoke"),
)
require_project_file_read = require_any_scope_group(
    ("projects:files:read",),
    ("workflows:read", "models:read"),
)


def _require_backend_service_settings(application: object) -> BackendServiceSettings:
    """从 application.state 读取 BackendServiceSettings。

    参数：
    - application：FastAPI 或 Starlette 应用对象。

    返回：
    - BackendServiceSettings：当前应用绑定的统一配置。
    """

    state = getattr(application, "state", None)
    settings = getattr(state, "backend_service_settings", None)
    if isinstance(settings, BackendServiceSettings):
        return settings
    raise ServiceConfigurationError("当前服务尚未完成 backend_service_settings 装配")


def _parse_authorization_bearer_token(authorization_header: str) -> str:
    """解析 Authorization 请求头中的 Bearer token。

    参数：
    - authorization_header：原始 Authorization 请求头值。

    返回：
    - str：提取出的 Bearer token。

    异常：
    - AuthenticationRequiredError：当头部格式不是 Bearer token 时抛出。
    """

    scheme, _, token = authorization_header.partition(" ")
    if scheme.casefold() != "bearer" or not token.strip():
        raise AuthenticationRequiredError("Authorization 请求头必须使用 Bearer token")
    return token.strip()


def get_request_bearer_token(request: Request) -> str | None:
    """读取当前 HTTP 请求头中的 Bearer token。"""

    authorization_header = request.headers.get("authorization")
    if authorization_header is None or not authorization_header.strip():
        return None
    return _parse_authorization_bearer_token(authorization_header)


def _resolve_principal_from_bearer_token(
    *,
    application: object,
    bearer_token: str,
    auth_source: str,
) -> AuthenticatedPrincipal:
    """按统一 Bearer token 入口解析调用主体。"""

    settings = _require_backend_service_settings(application)
    principal = _resolve_principal_from_local_credential(
        application=application,
        settings=settings,
        bearer_token=bearer_token,
        auth_source=auth_source,
    )
    if principal is not None:
        return principal

    principal = _resolve_principal_from_static_token(
        settings=settings,
        bearer_token=bearer_token,
        auth_source=auth_source,
    )
    if principal is not None:
        return principal

    raise AuthenticationRequiredError("当前 Bearer token 无效")


def _resolve_principal_from_static_token(
    *,
    settings: BackendServiceSettings,
    bearer_token: str,
    auth_source: str,
) -> AuthenticatedPrincipal | None:
    """按静态 token 配置解析调用主体。

    参数：
    - settings：当前 backend-service 配置。
    - bearer_token：待匹配的 token。
    - auth_source：当前鉴权来源标识。

    返回：
    - AuthenticatedPrincipal | None：解析得到的主体；未命中时返回 None。
    """

    for token_config in settings.auth.static_tokens:
        if token_config.token != bearer_token:
            continue
        metadata = dict(token_config.metadata)
        metadata["auth_source"] = auth_source
        metadata.setdefault("auth_provider_id", metadata.get("auth_provider_kind", "static-token"))
        return AuthenticatedPrincipal(
            principal_id=token_config.principal_id,
            principal_type=token_config.principal_type,
            project_ids=tuple(token_config.project_ids),
            scopes=tuple(token_config.scopes),
            metadata=metadata,
        )
    return None


def _resolve_principal_from_local_credential(
    *,
    application: object,
    settings: BackendServiceSettings,
    bearer_token: str,
    auth_source: str,
) -> AuthenticatedPrincipal | None:
    """按本地登录会话或长期调用 token 解析调用主体。"""

    if not settings.auth.local_session_auth_enabled():
        return None
    local_auth_service = _build_local_auth_service(application, settings=settings)
    resolved_credential = local_auth_service.resolve_bearer_token(bearer_token)
    if resolved_credential is None:
        return None
    metadata = dict(resolved_credential.user.metadata)
    metadata.update(
        {
            "username": resolved_credential.user.username,
            "display_name": resolved_credential.user.display_name,
            "auth_source": auth_source,
            "auth_provider_id": resolved_credential.user.metadata.get(
                "provider_id", resolved_credential.user.provider_kind
            ),
            "auth_provider_kind": resolved_credential.user.provider_kind,
            "auth_credential_kind": resolved_credential.credential_kind,
            "auth_credential_id": resolved_credential.credential_id,
        }
    )
    if resolved_credential.credential_kind == "session":
        metadata["auth_session_id"] = resolved_credential.credential_id
    if resolved_credential.credential_kind == "user-token":
        metadata["auth_token_id"] = resolved_credential.credential_id
        metadata["auth_token_name"] = resolved_credential.credential_name
    return AuthenticatedPrincipal(
        principal_id=resolved_credential.user.user_id,
        principal_type=resolved_credential.user.principal_type,
        project_ids=resolved_credential.user.project_ids,
        scopes=resolved_credential.user.scopes,
        allowed_pages=resolved_credential.user.allowed_pages,
        credential_expires_at=resolved_credential.expires_at,
        metadata=metadata,
    )


def _build_local_auth_service(
    application: object,
    *,
    settings: BackendServiceSettings,
) -> LocalAuthService:
    """基于 application.state 构建本地鉴权服务。"""

    return LocalAuthService(
        settings=settings,
        session_factory=_require_session_factory(application),
    )


def _require_session_factory(application: object) -> SessionFactory:
    """从 application.state 读取 SessionFactory。"""

    state = getattr(application, "state", None)
    session_factory = getattr(state, "session_factory", None)
    if isinstance(session_factory, SessionFactory):
        return session_factory
    raise ServiceConfigurationError("当前服务尚未完成本地鉴权所需数据库装配")


def _scope_granted(granted_scopes: tuple[str, ...], required_scope: str) -> bool:
    """判断某个 scope 是否已被授权。

    参数：
    - granted_scopes：当前主体已拥有的 scope 列表。
    - required_scope：当前接口要求的 scope。

    返回：
    - 当 scope 已被授权时返回 True，否则返回 False。
    """

    return scope_granted(granted_scopes, required_scope)
