"""核对核心图闭环调用、包管理并发实测及进程退出证据。"""

import asyncio

from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from backend.service.api.app import _prepare_route_matches
from tests.node_pack_core_load import V2, UploadProbe, measure


def test_route_warmup_does_not_call_handlers():
    """探测只做匹配，不能绕过授权调用依赖或提交变更。"""
    calls = []
    app = FastAPI()
    router = APIRouter()

    def dependency():
        """模拟依赖的可观测副作用。"""
        calls.append("dependency")

    @router.get("/__amvar_route_warmup__", dependencies=[Depends(dependency)])
    def handler():
        """即使探测路径实际存在也不得执行。"""
        calls.append("handler")
        return True

    app.include_router(router)
    _prepare_route_matches(app)
    assert not calls
    with TestClient(app) as client:
        assert client.get("/__amvar_route_warmup__").json() is True
    assert calls == ["dependency", "handler"]


def test_upload_probe_preserves_boundaries():
    """模拟底层分段再拆块，最后一个请求消息才允许标记结束。"""
    source = iter((b"abcdefg", b"12345"))
    records = []
    received = []

    async def receive():
        """返回两个长度不同的底层消息。"""
        data = next(source)
        return {"type": "http.request", "body": data, "more_body": data == b"abcdefg"}

    async def consume(scope, read, send):
        """模拟表单解析器按需读取。"""
        while True:
            message = await read()
            received.append(message["body"])
            if not message["more_body"]:
                return

    scope = {"type": "http", "path": V2 + "/node-packs/changes/preview"}
    asyncio.run(UploadProbe(consume, records, 3)(scope, receive, None))
    assert received == [b"abc", b"def", b"g", b"123", b"45"]
    row, = records
    assert row["blocks"] == 5 and row["bytes"] == 12
    assert 0 <= row["before_receive_ms"] <= row["first_ms"] <= row["last_ms"] <= row["total_ms"]


def test_core_load_during_management(tmp_path):
    """真实 16 MiB 单包与核心图并行，不使用计时阈值判定工位性能。"""
    report = measure(tmp_path, count=2)
    assert report["archive_bytes"] >= 16 * 1024 * 1024
    assert report["shutdown_confirmed"]
    phases = report["phases"]
    assert [row["phase"] for row in phases] == [
        "empty", "install_disabled", "disabled", "download", "enable", "enabled",
        "load_ui", "with_ui", "upgrade_ui", "remove_ui", "uninstall", "removed",
    ]
    assert len({(row["worker_id"], row["pid"]) for row in phases}) == 1
    installed = phases[1]["storage_bytes"]["installed"]
    assert installed >= report["archive_bytes"]
    assert phases[-1]["storage_bytes"]["installed"] == 0
    assert phases[-1]["storage_bytes"]["retained"] > installed
    assert all(not row["storage_bytes"]["pending_staging"] for row in phases)
    assert all(not row["storage_bytes"]["unreferenced"] for row in phases)
    ids = {report["first_run"]}
    for row in phases:
        assert row["calls"] == len(row["runs"]) >= 2
        assert row["calls_per_s"] > 0 and row["max_ms"] >= row["p99_ms"] >= row["p50_ms"] > 0
        assert row["resources"]["worker"]["rss"] > 0 and row["resources"]["host"]["rss"] > 0
        if row["phase"] not in {"empty", "disabled", "enabled", "with_ui", "removed"}:
            assert row["management_ms"] > 0 and row["overlap"] > 0
        for run in row["runs"]:
            assert run["id"] not in ids
            ids.add(run["id"])
