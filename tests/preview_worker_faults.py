"""仅依赖标准库的独立 Preview 故障进程，隔离测试模块导入开销。"""
from time import monotonic, sleep


def _broken_memory_worker(*, settings_payload, requests, responses, replies, cancellation, core_type="auto"):
    """故障注入：本次业务失败且 RPC 已失步，旧进程不能进入下一次执行。"""
    responses.put(("ready", {}))
    requests.get()
    responses.put(("finished", {"status": "failed", "worker_reusable": False,
        "error": {"type": "RuntimeError", "message": "preview_memory_channel_failed"}}))
    sleep(60)

def _uncooperative_worker(*, settings_payload, requests, responses, replies, cancellation, core_type="auto"):
    """故障注入：持有未发布写映射并忽略取消，验证父进程强制回收。"""
    from multiprocessing.shared_memory import SharedMemory
    responses.put(("ready", {}))
    requests.get()
    responses.put(("memory", {"action": "allocate", "request_id": "write", "byte_length": 1024, "media_type": "image/png"}))
    memory = SharedMemory(name=replies.get()["result"]["name"])
    memory.buf[:4] = b"test"
    responses.put(("lifecycle", {"message_type": "node-started", "node_invocation_id": "blocked",
        "deadline_monotonic": monotonic(), "kill_grace_seconds": .1}))
    sleep(60)
def _resource_close_failure_worker(*args, **kwargs):
    """在真实 Snapshot 收尾阶段注入失败，不替换 Preview worker 协议。"""
    from backend.service.application.runtime.resource_scope import get_or_create_workflow_resource_scope
    from backend.service.application.workflows.snapshot_execution import SnapshotExecutionService
    from backend.service.application.workflows.preview.worker import run_preview_worker

    original = SnapshotExecutionService._execute_snapshot_graph

    def fail_close(_):
        raise BufferError("controlled borrowed resource")

    def execute(self, *, request, model_session_scope_id):
        result = original(self, request=request, model_session_scope_id=model_session_scope_id)
        scope = get_or_create_workflow_resource_scope(request.execution_metadata)
        scope.register("fault-resource", object(), fail_close, before_external_cleanup=True)
        return result

    SnapshotExecutionService._execute_snapshot_graph = execute
    run_preview_worker(*args, **kwargs)
