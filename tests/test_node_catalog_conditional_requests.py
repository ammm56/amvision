"""只读节点目录条件请求及权限、更新边界测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.nodes.node_catalog_registry import NodeCatalogRegistry
from backend.service.api.deps.auth import AuthenticatedPrincipal, require_principal
from tests.test_workflows_api import (
    _build_workflow_read_headers,
    _build_workflow_write_headers,
    _create_test_client,
)


PATH = "/api/v1/workflows/node-catalog"
PARAMS = {"resolve_parameter_ui": "false", "include_palette_definitions": "false"}


def test_catalog_revision_changes_on_invalidation_and_registry_replacement() -> None:
    """同一快照版本稳定，失效或新服务实例不能复用旧版本。"""
    registry = NodeCatalogRegistry()
    revision, snapshot = registry.get_versioned_catalog_snapshot()
    assert registry.get_versioned_catalog_snapshot() == (revision, snapshot)
    registry.invalidate_cache()
    next_revision, next_snapshot = registry.get_versioned_catalog_snapshot()
    assert next_revision != revision
    assert next_snapshot == snapshot
    assert next_snapshot is not snapshot
    assert NodeCatalogRegistry().get_versioned_catalog_snapshot()[0] not in {revision, next_revision}


def test_conditional_catalog_skips_body_work_but_checks_access(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """未修改时不组装响应，仍拒绝无凭据或缺少读取权限的请求。"""
    client, factory, _ = _create_test_client(tmp_path)
    headers = _build_workflow_read_headers()
    try:
        with client:
            initial = client.get(PATH, params=PARAMS, headers=headers)
            assert initial.status_code == 200
            assert initial.json()["node_definitions"]
            etag = initial.headers["etag"]
            assert initial.headers["cache-control"] == "private, no-cache"
            # Vary 是字段列表。跨域中间件可追加 Origin，目录始终须按凭据区分缓存。
            vary = {field.strip().lower() for field in initial.headers["vary"].split(",")}
            assert "authorization" in vary

            def forbidden_body_work(*args, **kwargs):
                """304 不能重新筛选、装配和序列化完整目录。"""
                pytest.fail("未修改目录仍执行响应体装配")

            monkeypatch.setattr(
                "backend.service.api.rest.v1.routes.workflows.node_catalog._filter_workflow_node_definitions",
                forbidden_body_work,
            )
            for validator in (etag, etag[2:], f'"another,tag", {etag}', "*"):
                response = client.get(PATH, params=PARAMS, headers={**headers, "If-None-Match": validator})
                assert response.status_code == 304
                assert response.content == b""
                assert response.headers["etag"] == etag
                assert response.headers["cache-control"] == initial.headers["cache-control"]
                assert {field.strip().lower() for field in response.headers["vary"].split(",")} == vary
            assert client.get(PATH, params=PARAMS, headers={"Authorization": "Bearer invalid", "If-None-Match": etag}).status_code == 401

            def without_scope() -> AuthenticatedPrincipal:
                """返回已认证但无工作流读取权限的主体。"""
                return AuthenticatedPrincipal("viewer", "user", scopes=("projects:read",))

            client.app.dependency_overrides[require_principal] = without_scope
            assert client.get(PATH, params=PARAMS, headers={**headers, "If-None-Match": etag}).status_code == 403
    finally:
        factory.engine.dispose()


def test_catalog_etag_covers_filters_and_excludes_dynamic_ui(tmp_path: Path) -> None:
    """筛选、表示、参数 UI 不同不能错误命中旧目录。"""
    client, factory, _ = _create_test_client(tmp_path)
    headers = _build_workflow_read_headers()
    try:
        with client:
            initial = client.get(PATH, params=PARAMS, headers=headers)
            etag = initial.headers["etag"]
            for changes in (
                {"category": "core"}, {"node_pack_id": "opencv.nodes"},
                {"payload_type_id": "value"}, {"q": "no-such-node"},
                {"include_palette_definitions": "true"},
            ):
                params = {**PARAMS, **changes}
                response = client.get(PATH, params=params, headers={**headers, "If-None-Match": etag})
                ordinary = client.get(PATH, params=params, headers=headers)
                assert response.status_code == ordinary.status_code == 200
                assert response.json() == ordinary.json()
                assert response.headers["etag"] != etag
            unmatched = client.get(PATH, params=PARAMS, headers={**headers, "If-None-Match": 'W/"old"'})
            assert unmatched.status_code == 200
            assert unmatched.json() == initial.json()
            for validator in (etag, "*"):
                dynamic = client.get(PATH, headers={**headers, "If-None-Match": validator})
                assert dynamic.status_code == 200
                assert "etag" not in dynamic.headers
                assert dynamic.headers["cache-control"] == "no-store"
    finally:
        factory.engine.dispose()


def test_node_pack_lifecycle_invalidates_conditional_catalog(tmp_path: Path) -> None:
    """真实节点包禁用、启用和重载后旧校验值失效，返回更新后的节点。"""
    client, factory, _ = _create_test_client(tmp_path)
    headers = _build_workflow_read_headers()
    params = {**PARAMS, "node_pack_id": "opencv.nodes"}
    try:
        with client:
            previous = client.get(PATH, params=params, headers=headers)
            assert len(previous.json()["node_definitions"]) == 1
            for action, count in (("opencv.nodes/disable", 0), ("opencv.nodes/enable", 1), ("reload", 1)):
                changed = client.post("/api/v1/workflows/node-packs/" + action, headers=_build_workflow_write_headers())
                assert changed.status_code == 200, changed.text
                response = client.get(PATH, params=params, headers={**headers, "If-None-Match": previous.headers["etag"]})
                assert response.status_code == 200
                assert len(response.json()["node_definitions"]) == count
                assert response.headers["etag"] != previous.headers["etag"]
                previous = response
    finally:
        factory.engine.dispose()
