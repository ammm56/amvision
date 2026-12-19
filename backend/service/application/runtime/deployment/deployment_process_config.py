"""父进程与部署子进程共享的运行快照，反序列化时不导入监督器。"""

from __future__ import annotations

from dataclasses import dataclass, field

from backend.service.application.runtime.targets.runtime_target import RuntimeTargetSnapshot
from backend.service.domain.deployments.deployment_runtime_configuration import DeploymentRuntimeConfiguration


@dataclass(frozen=True)
class DeploymentProcessConfig:
    """描述一个 deployment 进程的稳定配置。

    字段：
    - deployment_instance_id：DeploymentInstance id。
    - runtime_target：当前 deployment 绑定的运行时快照。
    - project_id：所属 Project id；为空时表示当前调用方不关心项目级聚合事件。
    - runtime_configuration：完整 deployment 运行时配置。
    - effective_runtime_configuration：仅供 supervisor 传入 worker 的资源调度后配置。
    """

    deployment_instance_id: str
    runtime_target: RuntimeTargetSnapshot
    project_id: str = ""
    runtime_configuration: DeploymentRuntimeConfiguration = field(
        default_factory=DeploymentRuntimeConfiguration
    )
    effective_runtime_configuration: DeploymentRuntimeConfiguration | None = None

    @property
    def instance_count(self) -> int:
        """返回平台实例数。"""

        return self.runtime_configuration.instance_count
