"""正式工作流按实际执行的服务节点复核项目和权限。"""

from backend.service.application.auth.permissions import scope_granted

from backend.contracts.workflows.node_roles import system_action
from backend.service.application.errors import PermissionDeniedError, ResourceNotFoundError

# 与工作台相同的业务权限。新增系统节点必须明确声明权限。
SERVICE_SCOPES = {
    "dataset-version.get": ("datasets:read",),
    "dataset-import.submit": ("datasets:write",),
    "dataset-export.submit": ("datasets:write",),
    "dataset-export.package": ("datasets:write",),
    "annotation.get": ("annotations:read",),
    "annotation-publish.submit": ("annotations:read", "annotations:publish", "datasets:write"),
    "workflow.invoke": ("workflows:read", "workflows:invoke"),
    "task.result": ("tasks:read",),
    "task.get": ("tasks:read",),
    "task.wait": ("tasks:read",),
    "model-training.submit": ("models:read", "tasks:write"),
    "model-recalibration.submit": ("models:read", "datasets:read", "tasks:write"),
    "model-evaluation.submit": ("datasets:read", "models:read", "tasks:write"),
    "model-evaluation.package": ("tasks:read",),
    "model-conversion.submit": ("models:read", "tasks:write"),
    "model-inference.submit": ("models:read", "tasks:write"),
    "model-validation-session.create": ("models:read",),
    "model-deployment.create": ("models:read", "models:write"),
    "model-deployment.start": ("models:read", "models:write"),
    "model-deployment.stop": ("models:read", "models:write"),
    "model-deployment.reset": ("models:read", "models:write"),
    "model-deployment.warmup": ("models:read", "models:write"),
    "model-deployment.status": ("models:read",),
    "model-deployment.health": ("models:read",),
}


def authorize_service(settings, session_factory, request, *, operation=None):
    """只在执行系统节点时检查当前用户，普通处理节点不查询数据库。"""
    if not settings.auth.bearer_auth_enabled():
        return
    metadata = request.execution_metadata
    actor, project = metadata.get("created_by"), metadata.get("project_id")
    definition = request.node_definition
    kind = operation or system_action(definition.node_type_id)
    required = SERVICE_SCOPES.get(kind)
    # 核心模型节点按注册的同步通道检查权限。异步提交仍要求任务写权限。
    if operation is None and definition.node_type_id.startswith("core.model.") and definition.runtime_requirements.get("deployment_process") == "sync":
        required = ("models:read",)
    # 目标检测训练与其他类型的训练路由使用不同的读取权限。
    if kind == "model-training.submit" and str(request.parameters.get("task_type")).strip().lower() == "detection":
        required = ("datasets:read", "tasks:write")
    if not required or not actor or not project:
        raise PermissionDeniedError("系统节点缺少有效的调用身份、项目或权限配置")
    principals = [item for item in settings.auth.static_tokens if item.principal_id == actor]
    if not principals and settings.auth.local_session_auth_enabled():
        from backend.service.application.auth.local_auth_service import LocalAuthService

        try:
            user = LocalAuthService(settings=settings, session_factory=session_factory).get_user(actor)
        except ResourceNotFoundError:
            user = None
        if user and user.is_active:
            principals.append(user)
    def allowed(principal):
        """与工作台调用入口相同，工作流编辑者也可执行。"""
        if kind == "workflow.invoke" and scope_granted(principal.scopes, "workflows:write"):
            return True
        return all(scope_granted(principal.scopes, scope) for scope in required)

    if not principals or any(
        (p.project_ids and project not in p.project_ids)
        or not allowed(p)
        for p in principals
    ):
        raise PermissionDeniedError("当前身份无权在此项目执行该系统节点", details={"node_id": request.node_id})
