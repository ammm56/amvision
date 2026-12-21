"""节点接入现有显式 Runtime、Scope 和取消控制，不创建进程或全局点云缓存。"""

from hashlib import sha256
from pydantic import TypeAdapter
from amvar_node_sdk.cloud.contracts.metrology import Identifier
from amvar_node_sdk.cloud.contracts.point_cloud_runtime import (
    CloudReference,
)
from amvar_node_sdk.cloud.contracts.point_cloud import canonical_cloud_json
from amvar_node_sdk.errors import (
    InvalidRequestError,
    ServiceConfigurationError,
)
def require_node_runtime(request):
    """点云运行能力仅由宿主在调用期间提供。"""
    if request.cloud is None:
        raise ServiceConfigurationError("未授权三维量测能力")
    return request.cloud


def cloud_input(request, runtime):
    """解析闭合引用并核对当前 run；ready 引用的完整身份由运行 registry 核对。"""
    try:
        cloud = CloudReference.model_validate(request.cloud.inputs.get("cloud"))
    except ValueError as error:
        raise InvalidRequestError("cloud 输入不是合法点云引用") from error
    if cloud.run_id != runtime.run_id:
        raise InvalidRequestError("cloud 输入不属于当前运行")
    return cloud


def write_identity(request, project_id):
    """平台已有 run/node/invocation 形成提交身份，用户参数不能指定它。"""
    values = (
        project_id,
        request.run_id,
        request.node_id,
        request.invocation_id,
    )
    try:
        for value in values:
            TypeAdapter(Identifier).validate_python(value)
    except ValueError as error:
        raise InvalidRequestError("保存节点缺少完整调用身份") from error
    return sha256(canonical_cloud_json(values)).hexdigest()
