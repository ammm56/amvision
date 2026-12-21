"""验证临时图像身份边界及真实 mmap 单图发布的所有权和故障路径。"""

from dataclasses import replace
from time import monotonic_ns

import numpy as np
import pytest

from backend.nodes.runtime_support import ExecutionImageRegistry, register_image_matrix
from backend.service.application.errors import InvalidRequestError
from backend.service.application.local_buffers import direct_mmap_reader
from backend.service.application.workflows.snapshot_execution import (
    _transient_image_outputs,
)
from backend.service.application.workflows.trigger_sources.output_delivery import (
    WORKFLOW_OUTPUT_DELIVERY_PLAN_METADATA_KEY,
    WorkflowOutputDeliveryPlan,
    list_prepared_result_ownership_receipts,
    prepare_trigger_result_before_cleanup,
)
from tests.node_pack_camera_mmap import _documents
from tests.test_node_pack_display_isolation import _request
from tests.test_workflow_trigger_output_delivery import _broker, _storage


def _metadata(bindings=("single_image",)):
    """构造本机直返、无历史的正式响应计划。"""
    plan = WorkflowOutputDeliveryPlan(
        result_mode="sync-reply", result_bindings=bindings, attachment_delivery_kind="local-buffer",
        response_owner_kind="workflow-trigger-response", response_owner_id="reply-1",
        deadline_ns=monotonic_ns() + 10_000_000_000,
    )
    return {
        "workflow_run_id": "fresh-run",
        "trigger_kind": "local-shared-memory",
        "workflow_run_record_mode": "none",
        "retain_outputs_enabled": False,
        "retain_trace_enabled": False,
        "retain_node_records_enabled": False,
        WORKFLOW_OUTPUT_DELIVERY_PLAN_METADATA_KEY: plan.model_dump(mode="json"),
    }


def test_digest_is_omitted_only_for_declared_terminal_mmap_image():
    """工作台连线、需要记录或普通注册均保留原有内容身份。"""
    template, app = _documents("00123", "gige")
    meta = _metadata()
    nodes = _transient_image_outputs(app, template, meta)
    assert nodes == frozenset({"shot_single"})
    downstream, _ = _documents("00123", "gige", preview=True)
    assert not _transient_image_outputs(app, downstream, meta)
    assert not _transient_image_outputs(app, template, _metadata(("single_summary",)))
    for key, value in (
        ("trigger_kind", "http"), ("workflow_run_record_mode", "full"),
        ("retain_trace_enabled", True), ("retain_outputs_enabled", True),
        ("retain_node_records_enabled", True),
    ):
        assert not _transient_image_outputs(app, template, {**meta, key: value})
    registry = ExecutionImageRegistry(transient_output_nodes=nodes)
    request = replace(_request(None), node_id="shot_single", execution_metadata={"execution_image_registry": registry})
    matrix = np.arange(40, dtype=np.uint8).reshape(5, 8)
    transient = register_image_matrix(request, image_matrix=matrix, final_output=True)
    assert "content_sha256" not in transient
    assert registry.read_bytes(transient["image_handle"]) == matrix.tobytes()
    normal = register_image_matrix(request, image_matrix=matrix)
    downstream = register_image_matrix(replace(request, node_id="next"), image_matrix=matrix, final_output=True)
    assert normal["content_sha256"] == downstream["content_sha256"]
    assert normal["image_handle"] != transient["image_handle"]


def test_checked_write_failure_and_batch_handoff(tmp_path, monkeypatch):
    """目标 CRC 错误时不发布、不重写；多图仍由 Broker 整批交接，旧 owner 失效。"""
    with _broker(tmp_path, capacity_units=4) as supervisor:
        client = supervisor.create_client()
        matrix = np.arange(240, dtype=np.uint8).reshape(12, 20)

        def deliver(bindings, timings):
            """每个绑定有独立内容、句柄和原图 lease。"""
            request = replace(_request(None), execution_metadata=_metadata(bindings))
            outputs = {
                name: register_image_matrix(request, image_matrix=matrix + index)
                for index, name in enumerate(bindings)
            }
            return prepare_trigger_result_before_cleanup(
                outputs=outputs, output_payload_types=dict.fromkeys(bindings, "image-ref.v1"),
                execution_metadata=request.execution_metadata,
                dataset_storage=_storage(tmp_path), local_buffer_client=client, timings=timings,
            )

        try:
            with monkeypatch.context() as failed:
                calls = []

                def corrupt(view):
                    """仅替换目标回读值，模拟内存内容不符。"""
                    calls.append(len(view))
                    return 0

                failed.setattr(direct_mmap_reader, "crc32_ieee", corrupt)
                with pytest.raises(InvalidRequestError, match="CRC"):
                    deliver(("single_image",), {})
                assert calls == [matrix.nbytes]
                assert supervisor.get_status()["active_lease_count"] == 0
            for bindings in (("single_image",), ("left", "right")):
                timings = {}
                prepared = deliver(bindings, timings)
                receipts = list_prepared_result_ownership_receipts(prepared)
                assert len(receipts) == len(bindings)
                assert ("output_publish_transfer_ms" in timings) == (len(bindings) == 1)
                assert ("output_mmap_verify_ms" in timings) == (len(bindings) == 1)
                if len(bindings) == 1:
                    verify_ms = timings["output_mmap_verify_ms"]
                    assert 0 <= verify_ms <= timings["output_mmap_write_verify_ms"]
                assert ("output_transfer_ms" in timings) == (len(bindings) == 2)
                for receipt in receipts:
                    assert receipt.owner_id == "reply-1"
                    assert client.conditional_release(receipt=receipt) == "released"
                assert supervisor.get_status()["active_lease_count"] == 0
        finally:
            client.close()
