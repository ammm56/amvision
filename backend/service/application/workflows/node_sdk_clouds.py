"""以运行作用域、行数和工作内存预算约束 SDK 点云读取。"""

from contextlib import ExitStack
from types import MappingProxyType

from amvar_node_sdk import CloudInput
from amvar_node_sdk.cloud.contracts.point_cloud_runtime import CloudReference
from backend.service.application.runtime.resource_scope import (
    get_or_create_workflow_resource_scope,
)
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime


def borrow_cloud(request, payload, control, leases):
    """解析当前运行的点云引用，作者只取得只读分块，不能获取路径或全局仓库。"""
    reference = CloudReference.model_validate(payload)
    run_id = request.execution_metadata.get("workflow_run_id")
    if reference.run_id != run_id or reference.state != "ready":
        raise ValueError("点云不可用或不属于当前运行")
    policy = request.runtime_context.point_cloud_policy.io
    scope = get_or_create_workflow_resource_scope(request.execution_metadata)
    runtime = get_cloud_runtime(scope, run_id=run_id, policy=policy)
    view = leases.enter_context(runtime.borrow(reference))

    def read(start, stop, callback):
        """每次借用都经过现有点云运行时的行、索引和内存预算检查。"""
        control.checkpoint()
        with ExitStack() as stack:
            fields = {
                name: stack.enter_context(memoryview(array).toreadonly())
                for name, array in view.chunk(start, stop).items()
            }
            result = callback(MappingProxyType(fields))
            control.checkpoint()
            return result

    return CloudInput(reference.point_count, policy.chunk_rows, read)
