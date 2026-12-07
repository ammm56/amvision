"""workflow node catalog 路由。"""

from __future__ import annotations

from hashlib import sha256
import json
import re
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response

from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_scopes
from backend.service.api.deps.nodes import get_node_catalog_registry

from .node_catalog_helpers import (
    _build_effective_node_definitions,
    _build_workflow_node_palette_groups,
    _filter_node_pack_manifests,
    _filter_workflow_node_definitions,
    _filter_workflow_payload_contracts,
)
from .schemas import WorkflowNodeCatalogResponse


workflow_node_catalog_router = APIRouter()


@workflow_node_catalog_router.get(
    "/node-catalog", response_model=WorkflowNodeCatalogResponse,
    responses={304: {"description": "只读目录与 If-None-Match 指定的版本相同，无响应体"}},
)
def get_workflow_node_catalog(
    response: Response,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_scopes("workflows:read"))],
    node_catalog_registry: Annotated[NodeCatalogRegistry, Depends(get_node_catalog_registry)],
    category: Annotated[str | None, Query(description="按节点分类前缀过滤")] = None,
    node_pack_id: Annotated[str | None, Query(description="按节点包 id 过滤")] = None,
    payload_type_id: Annotated[str | None, Query(description="按端口 payload 类型过滤")] = None,
    q: Annotated[str | None, Query(description="按节点类型 id、显示名称或说明搜索")] = None,
    resolve_parameter_ui: Annotated[
        bool,
        Query(description="是否补齐编辑器参数 UI 和动态枚举选项"),
    ] = True,
    include_palette_definitions: Annotated[
        bool,
        Query(description="是否在分类分组中重复包含节点定义；false 只保留分组信息"),
    ] = True,
    if_none_match: Annotated[str | None, Header()] = None,
) -> WorkflowNodeCatalogResponse | Response:
    """按查询条件读取当前 workflow 节点目录快照。

    参数：
    - category：可选节点分类前缀过滤条件。
    - node_pack_id：可选节点包 id 过滤条件。
    - payload_type_id：可选端口 payload 类型过滤条件。
    - q：可选关键词搜索条件。
    - resolve_parameter_ui：是否补齐编辑器参数 UI；只读显示页面不需要补齐。
    - include_palette_definitions：是否在分组中包含节点定义，默认保留兼容响应。
    - principal：当前认证主体。
    - node_catalog_registry：统一节点目录注册表。
    - response：写入只读目录的私有缓存校验头。
    - if_none_match：客户端持有的目录版本，仅用于不补齐动态 UI 的请求。

    返回：
    - WorkflowNodeCatalogResponse：按条件过滤后的节点目录快照。
    """

    _ = principal
    revision, catalog_snapshot = node_catalog_registry.get_versioned_catalog_snapshot()
    if not resolve_parameter_ui:
        # 版本与所有表示参数共同确定校验值，不遍历或再次序列化整份目录。
        representation = json.dumps(
            [revision, category, node_pack_id, payload_type_id, q, include_palette_definitions],
            ensure_ascii=True, separators=(",", ":"),
        )
        etag = f'W/"{sha256(representation.encode("ascii")).hexdigest()}"'
        headers = {"ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Authorization"}
        response.headers.update(headers)
        if if_none_match and (
            if_none_match.strip() == "*"
            or any(tag.removeprefix("W/") == etag[2:]
                   for tag in re.findall(r'(?:W/)?"[^"\r\n]*"', if_none_match))
        ):
            return Response(status_code=304, headers=headers)
    else:
        # 动态枚举选项还取决于运行时能力，不能只用目录版本判断未修改。
        response.headers["Cache-Control"] = "no-store"
    filtered_node_definitions = _filter_workflow_node_definitions(
        node_definitions=catalog_snapshot.node_definitions,
        category=category,
        node_pack_id=node_pack_id,
        payload_type_id=payload_type_id,
        keyword=q,
    )
    filtered_payload_contracts = _filter_workflow_payload_contracts(
        payload_contracts=catalog_snapshot.payload_contracts,
        node_definitions=filtered_node_definitions,
        payload_type_id=payload_type_id,
        filters_active=any(item is not None and item.strip() for item in (category, node_pack_id, payload_type_id, q)),
    )
    filtered_node_pack_manifests = _filter_node_pack_manifests(
        node_pack_manifests=catalog_snapshot.node_pack_manifests,
        node_definitions=filtered_node_definitions,
        node_pack_id=node_pack_id,
        filters_active=any(item is not None and item.strip() for item in (category, node_pack_id, payload_type_id, q)),
    )
    effective_node_definitions = (
        _build_effective_node_definitions(filtered_node_definitions)
        if resolve_parameter_ui
        else filtered_node_definitions
    )
    return WorkflowNodeCatalogResponse(
        node_pack_manifests=filtered_node_pack_manifests,
        payload_contracts=filtered_payload_contracts,
        node_definitions=effective_node_definitions,
        palette_groups=_build_workflow_node_palette_groups(
            effective_node_definitions, include_definitions=include_palette_definitions
        ),
    )

