"""DeploymentInstance 仓储接口定义。"""

from __future__ import annotations

from typing import Protocol

from backend.service.domain.deployments.deployment_instance import DeploymentInstance


class DeploymentInstanceRepository(Protocol):
    """定义 DeploymentInstance 的最小读写接口。"""

    def list_version_references(
        self, *, project_id: str, model_version_id: str, query: str | None,
        offset: int, limit: int,
        model_build_id: str | None = None,
    ) -> tuple[tuple[DeploymentInstance, ...], int]:
        """分页读取项目内直接绑定版本的部署和筛选总数。"""

        ...

    def save_deployment_instance(self, deployment_instance: DeploymentInstance) -> None:
        """保存一个 DeploymentInstance。

        参数：
        - deployment_instance：要保存的 DeploymentInstance。
        """

        ...

    def get_deployment_instance(self, deployment_instance_id: str) -> DeploymentInstance | None:
        """按 id 读取一个 DeploymentInstance。

        参数：
        - deployment_instance_id：DeploymentInstance id。

        返回：
        - 读取到的 DeploymentInstance；不存在时返回 None。
        """

        ...

    def get_deployment_instance_counts(
        self, deployment_instance_ids: tuple[str, ...]
    ) -> dict[str, int]:
        """批量读取指定部署的配置实例数；不存在的 id 不出现在结果中。"""

        ...

    def list_deployment_instances(self, project_id: str) -> tuple[DeploymentInstance, ...]:
        """按 Project id 列出 DeploymentInstance。

        参数：
        - project_id：所属 Project id。

        返回：
        - 当前 Project 下的 DeploymentInstance 列表。
        """

        ...

    def delete_deployment_instance(self, deployment_instance_id: str) -> bool:
        """按 id 删除一个 DeploymentInstance。

        参数：
        - deployment_instance_id：DeploymentInstance id。

        返回：
        - bool：存在并已删除时返回 True，不存在时返回 False。
        """

        ...

    def get_visible_deployment_instance(
        self,
        deployment_instance_id: str,
        visible_project_ids: tuple[str, ...],
    ) -> DeploymentInstance | None:
        """按 id 和 Project 可见范围读取 DeploymentInstance。"""

        ...
