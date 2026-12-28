"""用本机项目样本逐个检查异常模型的权重重载和重标定，不向开发库写入。"""

import os
from contextlib import closing
from dataclasses import replace

import pytest

from backend.service.application.datasets.content import content_access
from backend.service.application.datasets.exports.formats.common import (
    _build_version_image_relative_path,
)
from backend.service.application.datasets.imports.formats.sample_media import (
    copy_assets,
)
from backend.service.application.datasets.workspace_analysis import image_path
from backend.service.application.models.anomaly.training_task_service import (
    AnomalyTrainingTaskRequest,
    SqlAlchemyAnomalyTrainingService,
)
from backend.service.domain.models.anomaly_model_spec import ANOMALY_MODEL_TYPES
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.workers.task_execution_claim import TaskAttemptClaimingQueueBackend
from backend.workers.training.anomaly_training_queue_worker import (
    AnomalyTrainingQueueWorker,
)
from tests.api_test_support import create_api_test_context, dispatch_queue_outbox
from tests.integration.test_anomaly_recalibration import _sha

# 每个模型取一个规格，降低单轮验收所需的显存与离线辅助数据量。
CASES = {
    "mh-patchcore": (
        "default",
        512,
        {"memory_bank_size": 64, "local_coreset_size": 32},
    ),
    "efficient-ad": ("small", 512, {"use_penalty_dataset": False}),
    "supersimplenet": ("default", 512, {}),
    "dinomaly": ("small", 518, {"decoder_depth": 2}),
    "inp-former": ("small", 518, {"inp_num": 4}),
    "fre": ("default", 512, {"pooling_kernel_size": 4, "latent_dim": 32}),
    "foundad": ("dinov2-small", 518, {"pred_emb_dim": 192}),
    "glass": ("default", 512, {"use_dtd_dataset": False}),
    "anomalyvfm": ("default", 512, {}),
}


def test_recalibration_coverage():
    """完整链路单测 PatchCore，其余模型逐一经过本矩阵。"""
    assert set(CASES) | {"patchcore"} == set(ANOMALY_MODEL_TYPES)


def _compare_calibration(train, result):
    """相同权重和验证图重算，允许 CPU/GPU 数值舍入，不允许改变标定方式。"""
    before, after = train["raw_calibration"], result["raw_calibration"]
    assert before["threshold_source"] == after["threshold_source"]
    assert before.get("localization", "absolute") == after.get("localization", "absolute")
    for name in ("raw_image_threshold", "raw_pixel_threshold"):
        assert after[name] == pytest.approx(before[name], rel=0.001, abs=0.001), name
    for name in ("false_positives", "false_negatives"):
        assert train["calibration_summary"][name] == result["calibration_summary"][name]


def _copy_samples(target, version_id):
    """只取固定顺序的正常训练图和验证集正负样本。"""
    from tests.integration.test_project_runtime_parity import _project_store

    factory, source = _project_store()
    try:
        with content_access(source, version_id):
            with closing(SqlAlchemyUnitOfWork(factory.create_session())) as unit:
                original = unit.datasets.get_dataset_version(version_id)
            assert original.task_type == "anomaly"
            selected = []
            for split, label, count in (
                ("train", "normal", 6),
                ("val", "normal", 2),
                ("val", "anomaly", 2),
            ):
                rows = [
                    s
                    for s in original.samples
                    if s.split == split and s.metadata["sample_media"]["label"] == label
                ]
                assert len(rows) >= count, (split, label)
                selected.extend(rows[:count])
            dataset = replace(original, project_id="project-1", samples=tuple(selected))
            for sample in selected:
                key = _build_version_image_relative_path(
                    dataset_version=dataset, sample=sample
                )
                path = image_path(source, original, sample)
                target.copy_file(path, key)
                copy_assets(target, sample.metadata, path, key)
            return dataset
    finally:
        factory.engine.dispose()


@pytest.fixture(scope="module")
def calibration_workspace(tmp_path_factory):
    """所有算法使用同一份数据；任务、产物和模型名独立。"""
    version_id = os.environ.get("AMVAR_CALIBRATION_DATASET")
    if not version_id:
        pytest.skip("需提供本机含正常与异常验证图的数据集版本")
    ctx = create_api_test_context(
        tmp_path_factory.mktemp("cal"),
        database_name="matrix.db",
        enable_local_buffer_broker=False,
        enable_queue_outbox_dispatcher=False,
    )
    try:
        dataset = _copy_samples(ctx.dataset_storage, version_id)
        with closing(
            SqlAlchemyUnitOfWork(ctx.session_factory.create_session())
        ) as unit:
            unit.datasets.save_dataset_version(dataset)
            unit.commit()
        with ctx.client:
            yield ctx, dataset
    finally:
        ctx.session_factory.engine.dispose()


@pytest.mark.parametrize("algorithm", CASES)
def test_real_calibration_matrix(calibration_workspace, algorithm):
    """正式训练和独立重标定使用同一验证集，核对来源、样本、阈值和权重。"""
    import torch

    ctx, dataset = calibration_workspace
    factory, storage = ctx.session_factory, ctx.dataset_storage
    scale, size, options = CASES[algorithm]
    service = SqlAlchemyAnomalyTrainingService(
        session_factory=factory, dataset_storage=storage
    )
    queue = TaskAttemptClaimingQueueBackend(
        queue_backend=ctx.queue_backend, session_factory=factory
    )
    worker = AnomalyTrainingQueueWorker(
        session_factory=factory, dataset_storage=storage, queue_backend=queue
    )

    def execute(submission):
        task, _ = submission
        dispatch_queue_outbox(session_factory=factory, queue_backend=ctx.queue_backend)
        assert worker.run_once()
        done = service.task_service.get_task(task.task_id).task
        assert done.state == "succeeded", done.error_message
        return done.result

    device = (
        "cuda:0"
        if torch.cuda.is_available() and algorithm not in ("fre", "anomalyvfm")
        else "cpu"
    )
    print("fit", algorithm, size, device, flush=True)
    train = execute(
        service.submit_training_task(
            AnomalyTrainingTaskRequest(
                project_id="project-1",
                model_type=algorithm,
                model_scale=scale,
                dataset_version_id=dataset.dataset_version_id,
                output_model_name="check-" + algorithm,
                input_size=(size, size),
                max_epochs=1,
                batch_size=1 if algorithm == "efficient-ad" else 2,
                extra_options={"device": device, "num_workers": 0, **options},
            ),
            created_by="test",
        )
    )
    print("recalibrate", algorithm, train["model_version_id"], flush=True)
    result = execute(
        service.submit_recalibration(
            project_id="project-1",
            model_version_id=train["model_version_id"],
            dataset_version_id=dataset.dataset_version_id,
            created_by="test",
        )
    )
    assert (
        result["source_model_version_id"]
        == train["model_version_id"]
        != result["model_version_id"]
    )
    assert result["validation_split_used"] == "val"
    _compare_calibration(train, result)
    assert (
        result["calibration_summary"]["normal_count"]
        == result["calibration_summary"]["anomaly_count"]
        == 2
    )
    assert _sha(storage.resolve(train["checkpoint_object_key"])) == _sha(
        storage.resolve(result["checkpoint_object_key"])
    )
    print(
        "result",
        algorithm,
        [
            (
                v["raw_calibration"]["raw_image_threshold"],
                v["raw_calibration"]["raw_pixel_threshold"],
            )
            for v in (train, result)
        ],
        flush=True,
    )
