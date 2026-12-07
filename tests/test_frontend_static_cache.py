"""验证生产静态资源复用与构建更新边界，不启动实际后端服务。"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.service.api.app import FrontendStaticFiles


@pytest.fixture
def static_client(tmp_path):
    """为每个测试提供独立的最小生产目录。"""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text('<script src="/assets/app-Abc123_x.js"></script>')
    app = FastAPI()
    app.mount("/", FrontendStaticFiles(directory=tmp_path, html=True))
    with TestClient(app) as client:
        yield client, tmp_path


@pytest.mark.parametrize("filename", ["app-Abc123_x.js", "app-Abc123_x.css", "font-Abc123_x.woff2", "image-Abc123_x.svg"])
def test_versioned_assets_reused_including_conditional_response(static_client, filename):
    """带内容版本资源及其条件响应采用同一缓存策略。"""
    client, root = static_client
    (root / "assets" / filename).write_bytes(b"versioned asset")
    response = client.get(f"/assets/{filename}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    checked = client.get(f"/assets/{filename}", headers={"If-None-Match": response.headers["etag"]})
    assert checked.status_code == 304
    assert checked.headers["cache-control"] == response.headers["cache-control"]


@pytest.mark.parametrize("path", ["/", "/index.html", "/models", "/datasets/example/versions"])
def test_entry_revalidated_and_new_build_observed(static_client, path):
    """SPA 入口始终校验，更新后不能继续引用旧构建。"""
    client, root = static_client
    previous = client.get(path)
    assert previous.headers["cache-control"] == "no-cache"
    (root / "index.html").write_text('<script src="/assets/updated-12345678.js"></script>')
    updated = client.get(path, headers={"If-None-Match": previous.headers["etag"]})
    assert updated.status_code == 200
    assert "updated-12345678.js" in updated.text


@pytest.mark.parametrize("path,policy", [
    ("assets/app.js", "no-cache"),
    ("assets/app-1234567.js", "no-cache"),
    ("assets/config-12345678.json", "no-cache"),
    ("favicon.svg", "no-cache"),
    ("runtime-config.json", "no-store"),
    ("runtime-config.local.json", "no-store"),
    ("runtime-config.template.json", "no-store"),
])
def test_mutable_files_not_cached_as_versioned(static_client, path, policy):
    """可变文件、运行配置和无哈希文件不使用不可变缓存。"""
    client, root = static_client
    (root / path).write_text("{}")
    assert client.get(f"/{path}").headers["cache-control"] == policy


@pytest.mark.parametrize("path", ["/assets/missing-12345678.js", "/api/missing", "/ws/missing"])
def test_missing_assets_and_api_do_not_fallback_or_get_immutable_cache(static_client, path):
    """缺失资源和 API 路径不能伪装成已缓存的成功页面。"""
    client, _ = static_client
    response = client.get(path)
    assert response.status_code == 404
    assert "immutable" not in response.headers.get("cache-control", "")
