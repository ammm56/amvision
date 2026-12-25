"""统一节点目录注册表。"""

from __future__ import annotations

from threading import RLock
from uuid import uuid4

from backend.contracts.nodes.node_pack_manifest import NodePackManifest
from backend.contracts.workflows.workflow_graph import (
    NodeDefinition,
    WorkflowPayloadContract,
)
from backend.nodes.concurrency_policy import apply_inferred_concurrency_policy
from backend.nodes.core_catalog import (
    get_core_workflow_node_definitions,
    get_core_workflow_payload_contracts,
)
from backend.nodes.definition_metadata import enrich_node_definition_metadata
from backend.nodes.node_pack_loader import NodeCatalogSnapshot, NodePackLoader


class NodeCatalogRegistry:
    """把内建 core nodes 与自定义节点包合并为统一目录。"""

    def __init__(
        self,
        *,
        node_pack_loader: NodePackLoader | None = None,
        include_core_nodes: bool = True,
    ) -> None:
        """初始化统一节点目录注册表。

        参数：
        - node_pack_loader：可选的节点包加载器；提供时合并自定义节点目录。
        - include_core_nodes：是否合并内建核心流程节点定义；设备宿主进程设为 False 可避免导入全部核心视觉节点，同时保留核心 payload 契约。
        """

        self.node_pack_loader = node_pack_loader
        self.include_core_nodes = bool(include_core_nodes)
        self._catalog_snapshot: NodeCatalogSnapshot | None = None
        self._source_snapshot: NodeCatalogSnapshot | None = None
        self._catalog_revision = uuid4().hex
        self._validated_catalog_revisions: set[str] = set()
        self._catalog_snapshot_lock = RLock()
        # 仅服务进程在取目录时核对跨进程指针。Worker 在安全任务边界自行刷新。
        self.sync_on_read = False

    def get_catalog_snapshot(self) -> NodeCatalogSnapshot:
        """返回合并内建 core nodes 与自定义节点后的目录快照。"""

        with self._catalog_snapshot_lock:
            if self.sync_on_read and self.node_pack_loader is not None:
                self.node_pack_loader.sync()
            source = self.node_pack_loader.get_catalog_snapshot() if self.node_pack_loader else None
            # 生命周期管理器也可直接刷新 loader。只比较内存快照，无需重复扫描磁盘。
            if self._catalog_snapshot is None or source is not self._source_snapshot:
                self._catalog_snapshot = self._build_catalog_snapshot(source or NodeCatalogSnapshot())
                self._source_snapshot = source
                self._catalog_revision = uuid4().hex
            return self._catalog_snapshot

    def execution_snapshot(self) -> tuple[NodeCatalogSnapshot, dict[str, str] | None]:
        """同一代目录及其有效后端内容摘要。开发源码目录没有安装身份。"""
        with self._catalog_snapshot_lock:
            snapshot = self.get_catalog_snapshot()
            loader = self.node_pack_loader
            if getattr(loader, "generation", None) is None:
                # 开发期允许独立的节点定义提供者覆盖默认目录。
                definitions = self.get_workflow_node_definitions()
                if definitions is not snapshot.node_definitions:
                    snapshot = NodeCatalogSnapshot(
                        node_definitions=definitions,
                        payload_contracts=snapshot.payload_contracts,
                        node_pack_manifests=snapshot.node_pack_manifests,
                    )
                return snapshot, None
            return snapshot, dict(loader.runtime_digests)

    def get_versioned_catalog_snapshot(self) -> tuple[str, NodeCatalogSnapshot]:
        """在同一锁内读取版本与快照，避免失效期间把旧内容标成新版本。"""

        with self._catalog_snapshot_lock:
            snapshot = self.get_catalog_snapshot()
            return self._catalog_revision, snapshot

    def is_catalog_revision_validated(self, revision: str) -> bool:
        """检查指定目录版本是否已完成节点定义契约校验。"""

        with self._catalog_snapshot_lock:
            return revision in self._validated_catalog_revisions

    def mark_catalog_revision_validated(self, revision: str) -> None:
        """登记已完成节点定义契约校验的当前目录版本。"""

        with self._catalog_snapshot_lock:
            if revision == self._catalog_revision:
                self._validated_catalog_revisions.add(revision)

    def invalidate_cache(self) -> None:
        """清空已合并的节点目录快照缓存。

        说明：
        - node pack reload、enable、disable 后必须调用该方法。
        - 业务请求只读取稳定快照，不重复扫描和合并节点目录。
        """

        with self._catalog_snapshot_lock:
            self._catalog_snapshot = None
            self._source_snapshot = None
            self._validated_catalog_revisions.clear()

    def refresh(self) -> None:
        """刷新下层 node pack loader 并清空合并目录快照。"""

        if self.node_pack_loader is not None:
            self.node_pack_loader.refresh()
        self.invalidate_cache()

    def _build_catalog_snapshot(self, custom_node_catalog: NodeCatalogSnapshot) -> NodeCatalogSnapshot:
        """构建一次合并后的节点目录快照。"""

        core_node_definitions = (
            get_core_workflow_node_definitions() if self.include_core_nodes else ()
        )
        return NodeCatalogSnapshot(
            node_pack_manifests=custom_node_catalog.node_pack_manifests,
            payload_contracts=_merge_payload_contracts(
                get_core_workflow_payload_contracts(),
                custom_node_catalog.payload_contracts,
            ),
            node_definitions=_merge_node_definitions(
                core_node_definitions,
                custom_node_catalog.node_definitions,
            ),
        )

    def get_node_pack_manifests(self) -> tuple[NodePackManifest, ...]:
        """返回已发现的节点包 manifest 列表。"""

        return self.get_catalog_snapshot().node_pack_manifests

    def get_workflow_payload_contracts(self) -> tuple[WorkflowPayloadContract, ...]:
        """返回统一目录中的 workflow payload 规则 列表。"""

        return self.get_catalog_snapshot().payload_contracts

    def get_workflow_node_definitions(self) -> tuple[NodeDefinition, ...]:
        """返回统一目录中的 workflow 节点定义列表。"""

        return self.get_catalog_snapshot().node_definitions


def _merge_payload_contracts(
    *payload_contract_groups: tuple[WorkflowPayloadContract, ...],
) -> tuple[WorkflowPayloadContract, ...]:
    """按 payload_type_id 合并 core 与节点包 payload 规则。

    参数：
    - payload_contract_groups：按优先级传入的 payload 规则分组，core 规则应放在前面。

    返回：
    - tuple[WorkflowPayloadContract, ...]：去重后的 payload 规则。

    说明：
    - 相同 payload_type_id 且定义一致时只保留第一份，避免统一目录出现重复名称。
    - 相同 payload_type_id 但定义不一致时直接报错，防止节点包静默覆盖 core 规则。
    """

    merged_contracts: list[WorkflowPayloadContract] = []
    contract_index: dict[str, WorkflowPayloadContract] = {}
    for payload_contract_group in payload_contract_groups:
        for contract in payload_contract_group:
            existing_contract = contract_index.get(contract.payload_type_id)
            if existing_contract is None:
                contract_index[contract.payload_type_id] = contract
                merged_contracts.append(contract)
                continue
            if existing_contract.model_dump(mode="json") != contract.model_dump(mode="json"):
                raise ValueError(f"payload 规则 存在重复且定义不一致: {contract.payload_type_id}")
    return tuple(merged_contracts)


def _merge_node_definitions(
    *node_definition_groups: tuple[NodeDefinition, ...],
) -> tuple[NodeDefinition, ...]:
    """按 node_type_id 合并节点定义，并拒绝静默覆盖。"""

    merged_definitions: list[NodeDefinition] = []
    definition_index: dict[str, NodeDefinition] = {}
    for node_definition_group in node_definition_groups:
        for definition in node_definition_group:
            definition = apply_inferred_concurrency_policy(definition)
            definition = enrich_node_definition_metadata(definition)
            existing_definition = definition_index.get(definition.node_type_id)
            if existing_definition is None:
                definition_index[definition.node_type_id] = definition
                merged_definitions.append(definition)
                continue
            if existing_definition.model_dump(mode="json") != definition.model_dump(
                mode="json"
            ):
                raise ValueError(
                    f"节点定义存在重复且定义不一致: {definition.node_type_id}"
                )
    return tuple(merged_definitions)
