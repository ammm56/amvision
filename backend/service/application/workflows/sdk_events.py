"""外部 SDK 事件。按运行实例与入口持久化最高已受理序号。"""

from hashlib import sha256

from backend.contracts.workflows.resource_semantics import (
    build_workflow_app_runtime_snapshot_object_key,
)
from backend.service.application.errors import ResourceConflictError

from .runtime.invokes import WorkflowRuntimeInvokeRequest


def dispatch_event(service, runtime_id, entry_id, sequence, payload, actor, preconditions):
    """取得目标组执行权后登记序号。响应丢失、重启和时钟回拨均不得再次派发。"""
    request = WorkflowRuntimeInvokeRequest(
        entry_key=f"sdk:{entry_id}",
        execution_metadata={"trigger_event_id": str(sequence), "sdk_event_value": payload},
        public_response_only=True,
        **preconditions,
    )
    admission = service.admit_sync_workflow_run(runtime_id, request, created_by=actor)
    try:
        storage = service.dataset_storage
        digest = sha256(entry_id.encode()).hexdigest()
        path = build_workflow_app_runtime_snapshot_object_key(runtime_id, f"sdk-event-{digest}.json")
        if storage.resolve(path).is_file():
            last = storage.read_json(path)
            if (not isinstance(last, dict) or last.get("entry_id") != entry_id
                    or type(last.get("sequence")) is not int or last["sequence"] < 1):
                raise ResourceConflictError("SDK 事件记录损坏，请核对后再操作")
            if sequence <= last["sequence"]:
                raise ResourceConflictError("事件已受理或序号早于当前进度", details={
                    "reason": "event_sequence_consumed", "last_sequence": last["sequence"],
                    "last_run_id": last.get("run_id"),
                })
        storage.write_json(path, {
            "entry_id": entry_id, "sequence": sequence, "run_id": admission.workflow_run.workflow_run_id,
        })
    except Exception as exc:
        service.fail_admitted_sync_workflow_run(admission, error=exc)
        raise
    return service.invoke_admitted_sync_workflow_run(admission)
