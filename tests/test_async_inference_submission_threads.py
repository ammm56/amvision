"""异步任务提交的阻塞 I/O 不得阻塞事件循环，鉴权仍先于任何提交。"""

import asyncio
from contextvars import ContextVar
from importlib import import_module
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

from backend.service.application.errors import InvalidRequestError, PermissionDeniedError


KINDS = ("detection", "classification", "segmentation", "pose", "obb")


def arrange(monkeypatch, kind, payload):
    """使用真实请求 schema 与入口，替换请求读取和运行配置，不访问现场服务。"""
    module = import_module(f"backend.service.api.rest.v1.routes.{kind}_inference_tasks.services")

    async def read(request):
        """模拟已经完整读取并关闭的上传内容。"""
        return payload, {} if kind != "detection" else object()

    if kind == "detection":
        monkeypatch.setattr(module, "read_detection_inference_request_payload", read)
        monkeypatch.setattr(module, "read_detection_async_inference_service_id", lambda request: "test-owner")
    else:
        monkeypatch.setattr(module, "read_inference_http_payload", read)
        monkeypatch.setattr(module, "read_async_inference_service_id", lambda request, task_type: "test-owner")
    args = dict(request=SimpleNamespace(state=SimpleNamespace(request_id="test-request")), principal=SimpleNamespace(project_ids=("allowed",), principal_id="actor"), session_factory=object(), dataset_storage=object(), deployment_process_supervisor=object(), gateway_dispatcher_registry=object())
    return module, getattr(module, f"submit_{kind}_inference_task_from_request"), args


@pytest.mark.parametrize("kind", KINDS)
def test_blocked_submission_leaves_loop_responsive_and_propagates_failure(monkeypatch, kind):
    """数据库等待期间循环仍推进，异常原样返回，线程继承请求上下文。"""
    module, submit, args = arrange(monkeypatch, kind, {"project_id": "allowed", "deployment_instance_id": "deployment-test"})
    context = ContextVar("submission-test")
    release = Event()

    async def scenario():
        """通过握手验证进度，不以运行耗时作为性能断言。"""
        loop = asyncio.get_running_loop()
        loop_thread = get_ident()
        entered = asyncio.Event()
        context.set("request-context")

        def blocking_database(**kwargs):
            """模拟数据库停顿，只有事件循环继续执行才能释放。"""
            assert get_ident() != loop_thread
            assert context.get() == "request-context"
            assert kwargs["session_factory"] is args["session_factory"]
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5), "事件循环未能释放数据库等待"
            raise RuntimeError("submission-failed")

        monkeypatch.setattr(module, f"build_{kind}_deployment_service", blocking_database)
        operation = asyncio.create_task(submit(**args))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            await asyncio.sleep(0)
            assert not operation.done()
        finally:
            release.set()
            with pytest.raises(RuntimeError, match="submission-failed"):
                await operation

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("invalid", (False, True), ids=("forbidden-project", "invalid-request"))
def test_validation_and_authorization_precede_thread_dispatch(monkeypatch, kind, invalid):
    """非法请求和无权限项目不访问部署、存储或线程池。"""
    payload = {} if invalid else {"project_id": "forbidden", "deployment_instance_id": "deployment-test"}
    module, submit, args = arrange(monkeypatch, kind, payload)

    async def unexpected_dispatch(*args, **kwargs):
        """提交前置检查失败不得分派阻塞操作。"""
        pytest.fail("invalid request reached thread dispatch")

    monkeypatch.setattr(module, "run_in_threadpool", unexpected_dispatch)
    with pytest.raises(InvalidRequestError if invalid else PermissionDeniedError):
        asyncio.run(submit(**args))
