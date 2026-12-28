"""用本机已登记的异常检测权重和原验证集检查新版本，不修改开发项目。"""

import json
import os
from contextlib import closing
from dataclasses import replace
from hashlib import file_digest

import pytest

from backend.service.application.datasets.content import content_access
from backend.service.application.datasets.workspace_analysis import image_path
from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
    SqlAlchemyAnomalyModelService,
)
from backend.service.application.models.registry.model_service import (
    TrainingOutputRegistration,
)
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend
from backend.workers.training.anomaly_training_queue_worker import (
    AnomalyTrainingQueueWorker,
)
from tests.api_test_support import (
    build_bearer_headers,
    build_test_headers,
    create_api_test_context,
    dispatch_queue_outbox,
    issue_test_user_token,
)


def _sha(path):
    """流式核对版本权重。"""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _prepare(ctx, vid, *, include_test=False):
    """默认只提供 val 文件，独立评估另带 test，始终不复制训练图片。"""
    from backend.service.application.datasets.exports.formats.common import (
        _build_version_image_relative_path,
    )
    from backend.service.application.datasets.imports.formats.sample_media import (
        copy_assets,
    )
    from tests.integration.test_project_runtime_parity import _project_store

    factory, source = _project_store()
    storage = ctx.dataset_storage
    try:
        with closing(SqlAlchemyUnitOfWork(factory.create_session())) as unit:
            version = unit.models.get_model_version(vid)
            model = unit.models.get_model(version.model_id)
            files = {
                f.file_type: f.storage_uri
                for f in unit.model_files.list_model_files(model_version_id=vid)
            }
        with content_access(source, version.dataset_version_id):
            with closing(SqlAlchemyUnitOfWork(factory.create_session())) as unit:
                original = unit.datasets.get_dataset_version(version.dataset_version_id)
            dataset = replace(original, project_id="project-1")
            selected = [s for s in dataset.samples if s.split == "val"]
            assert selected
            test = [s for s in dataset.samples if include_test and s.split == "test"]
            for sample in [*selected, *test]:
                key = _build_version_image_relative_path(
                    dataset_version=dataset, sample=sample
                )
                path = image_path(source, original, sample)
                storage.copy_file(path, key)
                copy_assets(storage, sample.metadata, path, key)
        for kind in ("anomaly-checkpoint", "anomaly-metadata"):
            storage.copy_file(source.resolve(files[kind]), files[kind])
    finally:
        factory.engine.dispose()

    with closing(SqlAlchemyUnitOfWork(ctx.session_factory.create_session())) as unit:
        unit.datasets.save_dataset_version(dataset)
        unit.commit()
    service = SqlAlchemyAnomalyModelService(
        ctx.session_factory, model_type=model.model_type
    )
    parent = service.register_training_output(
        TrainingOutputRegistration(
            project_id="project-1",
            task_type="anomaly",
            training_task_id="source",
            model_name="candidate",
            model_scale=model.model_scale,
            dataset_version_id=dataset.dataset_version_id,
            checkpoint_file_id="source-checkpoint",
            checkpoint_file_uri=files["anomaly-checkpoint"],
            metadata_file_id="source-metadata",
            metadata_file_uri=files["anomaly-metadata"],
            metadata=version.metadata,
        )
    )
    return service, parent, dataset, files, selected


def test_recalibrate_real_version(tmp_path):
    """真实 API、任务队列和 Worker 验证来源、权限与版本隔离。"""
    vid = os.getenv("AMVAR_RECALIBRATION_SOURCE")
    if not vid:
        pytest.skip("未指定含显式 val 的本地异常检测版本")
    ctx = create_api_test_context(
        tmp_path,
        database_name="recalibration.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    factory, storage = ctx.session_factory, ctx.dataset_storage
    try:
        service, parent, dataset, files, selected = _prepare(ctx, vid)
        before = {
            k: _sha(storage.resolve(v))
            for k, v in files.items()
            if k in ("anomaly-checkpoint", "anomaly-metadata")
        }
        headers = build_test_headers(
            scopes="models:read,datasets:read,tasks:read,tasks:write"
        )
        url = "/api/v1/models/anomaly/recalibration-tasks"
        body = {
            "project_id": "project-1",
            "model_version_id": parent,
            "dataset_version_id": dataset.dataset_version_id,
        }
        from backend.service.application.errors import InvalidRequestError
        from backend.service.application.workflows import (
            app_package_resources as packages,
        )
        from backend.service.application.workflows.host_operations.service.model_tasks.model_recalibration_submit import (
            CORE_NODE_SPEC,
        )
        from backend.service.application.workflows.host_operations.service.tasks.task_result import (
            CORE_NODE_SPEC as result_node,
        )
        from backend.service.application.workflows.service_runtime.context import (
            WorkflowServiceNodeRuntimeContext,
        )
        from tests.test_workflow_dataset_bindings import _service
        from tests.test_workflow_project_scope import submission

        svc = _service(factory, storage, "project-1")
        svc.versions.session_factory = factory
        node = {
            "node_id": "cal",
            "node_type_id": CORE_NODE_SPEC.node_definition.node_type_id,
            "parameters": body.copy(),
        }
        graph = {
            "application": {"template": {"nodes": [node]}},
            "versions": [],
            "runtimes": [],
            "triggers": [],
        }
        deps = packages.portable_resources(svc, graph)
        _, issues = packages.resolve_resources(svc, graph, deps, {})
        assert not issues, issues
        with ctx.client as client:
            token = issue_test_user_token(
                factory,
                username="no-dataset",
                scopes=("models:read", "tasks:read", "tasks:write"),
            )
            denied = client.post(url, json=body, headers=build_bearer_headers(token))
            assert denied.status_code == 403, denied.text
            response = client.post(url, json=body, headers=headers)
            assert response.status_code == 202, response.text
            task_id = response.json()["task_id"]
            dispatch_queue_outbox(
                session_factory=factory, queue_backend=ctx.queue_backend
            )
            queue = TaskAttemptClaimingQueueBackend(
                queue_backend=ctx.queue_backend, session_factory=factory
            )
            assert AnomalyTrainingQueueWorker(
                session_factory=factory, dataset_storage=storage, queue_backend=queue
            ).run_once()
            detail = client.get(
                f"/api/v1/models/anomaly/training-tasks/{task_id}", headers=headers
            )
            assert detail.status_code == 200, detail.text
            task = detail.json()
            assert task["state"] == "succeeded", task
            result = task["result"]
            candidate = service.get_model_version(result["model_version_id"])
            assert (
                candidate.parent_version_id == parent
                and candidate.model_version_id != parent
            )
            assert candidate.model_id == service.get_model_version(parent).model_id
            assert result["source_model_version_id"] == parent
            assert result["validation_split_used"] == "val"
            report = json.loads(
                storage.resolve(result["metrics_object_key"]).read_text("utf8")
            )
            assert sorted(report["calibration_sample_ids"]) == sorted(
                s.sample_id for s in selected
            )
            assert (
                _sha(storage.resolve(result["checkpoint_object_key"]))
                == before["anomaly-checkpoint"]
            )
            for k, v in before.items():
                assert _sha(storage.resolve(files[k])) == v
            print(
                "calibration",
                len(selected),
                result["raw_calibration"],
                result["calibration_summary"],
            )
            runtime = WorkflowServiceNodeRuntimeContext(factory, storage)
            try:
                source = replace(
                    submission(
                        {"dataset_version_id": dataset.dataset_version_id},
                        {
                            "model_version_id": parent,
                            "dataset_version_id": "upstream-train",
                        },
                    ),
                    node_definition=CORE_NODE_SPEC.node_definition,
                    runtime_context=runtime,
                    execution_metadata={
                        "project_id": "project-1",
                        "created_by": "test",
                    },
                )
                with pytest.raises(InvalidRequestError, match="模型版本"):
                    CORE_NODE_SPEC.handler(
                        replace(source, parameters={"model_version_id": "other"})
                    )
                receipt = CORE_NODE_SPEC.handler(source)["body"]
                dispatch_queue_outbox(
                    session_factory=factory, queue_backend=ctx.queue_backend
                )
                assert AnomalyTrainingQueueWorker(
                    session_factory=factory,
                    dataset_storage=storage,
                    queue_backend=queue,
                ).run_once()
                outcome = result_node.handler(
                    replace(
                        source,
                        node_definition=result_node.node_definition,
                        parameters={"require_calibration": True},
                        input_values={"request": {"value": receipt}},
                    )
                )
                assert outcome["body"]["raw_calibration"] == result["raw_calibration"]
                assert outcome["value"]["value"]["model_version_id"] not in (
                    parent,
                    candidate.model_version_id,
                )
            finally:
                runtime.close()
    finally:
        factory.engine.dispose()
