"""SQLAlchemy persistence 最小行为测试。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy.pool import StaticPool

from backend.service.application.auth.default_local_auth_seeder import DEFAULT_LOCAL_AUTH_USERNAME
from backend.service.application.errors import PersistenceOperationError
from backend.service.domain.datasets.dataset_import import DatasetImport
from backend.service.domain.datasets.dataset_version import (
    ClassificationAnnotation,
    DatasetCategory,
    DatasetSample,
    DatasetVersion,
    DetectionAnnotation,
    ObbAnnotation,
)
from backend.service.domain.models.model_records import Model, ModelBuild, ModelVersion, PROJECT_MODEL_SCOPE
from backend.service.domain.tasks.task_records import ResourceProfile, TaskAttempt, TaskEvent, TaskRecord
from backend.service.domain.workflows.workflow_runtime_records import WorkflowRun
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.persistence.base import Base


def test_session_factory_configures_driver_qualified_sqlite_url() -> None:
    """验证 sqlite+pysqlite 同样启用内存池、外键和锁等待设置。"""

    session_factory = SessionFactory(
        DatabaseSettings(url="sqlite+pysqlite:///:memory:")
    )
    try:
        assert isinstance(session_factory.engine.pool, StaticPool)
        with session_factory.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 30000
    finally:
        session_factory.engine.dispose()


def test_dataset_repository_round_trip_persists_nested_aggregate() -> None:
    """验证 DatasetVersion 聚合可以完整落库并读回。"""

    session_factory = _create_session_factory()
    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-1",
        dataset_id="dataset-1",
        project_id="project-1",
        task_type="detection",
        metadata={"source_format": "coco"},
        categories=(
            DatasetCategory(category_id=0, name="bolt"),
            DatasetCategory(category_id=1, name="nut"),
        ),
        samples=(
            DatasetSample(
                sample_id="sample-1",
                image_id=1,
                file_name="train-1.jpg",
                width=1280,
                height=720,
                split="train",
                metadata={"camera": "line-1"},
                annotations=(
                    DetectionAnnotation(
                        annotation_id="annotation-1",
                        category_id=0,
                        bbox_xywh=(10.0, 20.0, 30.0, 40.0),
                        iscrowd=0,
                        area=1200.0,
                        metadata={"confidence": 0.99},
                    ),
                ),
            ),
        ),
    )

    with _create_unit_of_work(session_factory) as unit_of_work:
        unit_of_work.datasets.save_dataset_version(dataset_version)
        unit_of_work.commit()

    with _create_unit_of_work(session_factory) as unit_of_work:
        loaded_dataset_version = unit_of_work.datasets.get_dataset_version("dataset-version-1")
        listed_dataset_versions = unit_of_work.datasets.list_dataset_versions("dataset-1")

    assert loaded_dataset_version == dataset_version
    assert listed_dataset_versions == (dataset_version,)


def test_dataset_import_repository_round_trip_persists_import_record() -> None:
    """验证 DatasetImport 记录可以完整落库并读回。"""

    session_factory = _create_session_factory()
    dataset_import = DatasetImport(
        dataset_import_id="dataset-import-1",
        dataset_id="dataset-1",
        project_id="project-1",
        format_type="coco",
        task_type="detection",
        status="completed",
        created_at=datetime.now(timezone.utc).isoformat(),
        dataset_version_id="dataset-version-1",
        package_path="projects/project-1/datasets/dataset-1/imports/dataset-import-1/package.zip",
        staging_path="projects/project-1/datasets/dataset-1/imports/dataset-import-1/staging/extracted",
        version_path="projects/project-1/datasets/dataset-1/versions/dataset-version-1",
        image_root="train2017",
        annotation_root="annotations",
        manifest_file="annotations/instances_train2017.json",
        split_strategy="manifest-name",
        class_map={"0": "bolt", "1": "nut"},
        validation_report={"status": "ok", "warning_count": 0},
        metadata={"source_file_name": "dataset.zip"},
    )

    with _create_unit_of_work(session_factory) as unit_of_work:
        unit_of_work.dataset_imports.save_dataset_import(dataset_import)
        unit_of_work.commit()

    with _create_unit_of_work(session_factory) as unit_of_work:
        loaded_dataset_import = unit_of_work.dataset_imports.get_dataset_import("dataset-import-1")
        listed_dataset_imports = unit_of_work.dataset_imports.list_dataset_imports("dataset-1")

    assert loaded_dataset_import == dataset_import
    assert listed_dataset_imports == (dataset_import,)


def test_dataset_repository_round_trip_supports_classification_and_obb_annotations() -> None:
    """验证 DatasetVersion 仓储支持 classification 与 obb 标注。"""

    session_factory = _create_session_factory()
    classification_version = DatasetVersion(
        dataset_version_id="dataset-version-classification-1",
        dataset_id="dataset-classification-1",
        project_id="project-1",
        task_type="classification",
        categories=(
            DatasetCategory(category_id=0, name="ok"),
            DatasetCategory(category_id=1, name="ng"),
        ),
        samples=(
            DatasetSample(
                sample_id="sample-classification-1",
                image_id=1,
                file_name="part-1.jpg",
                width=320,
                height=240,
                split="train",
                annotations=(
                    ClassificationAnnotation(
                        annotation_id="annotation-classification-1",
                        category_id=1,
                        metadata={"source_class_name": "ng"},
                    ),
                ),
            ),
        ),
    )
    obb_version = DatasetVersion(
        dataset_version_id="dataset-version-obb-1",
        dataset_id="dataset-obb-1",
        project_id="project-1",
        task_type="obb",
        categories=(DatasetCategory(category_id=0, name="ship"),),
        samples=(
            DatasetSample(
                sample_id="sample-obb-1",
                image_id=1,
                file_name="ship-1.png",
                width=640,
                height=640,
                split="train",
                annotations=(
                    ObbAnnotation(
                        annotation_id="annotation-obb-1",
                        category_id=0,
                        bbox_xywh=(10.0, 20.0, 90.0, 110.0),
                        polygon_xy=(10.0, 20.0, 100.0, 20.0, 100.0, 130.0, 10.0, 130.0),
                        area=9900.0,
                        metadata={"difficult": 0},
                    ),
                ),
            ),
        ),
    )

    with _create_unit_of_work(session_factory) as unit_of_work:
        unit_of_work.datasets.save_dataset_version(classification_version)
        unit_of_work.datasets.save_dataset_version(obb_version)
        unit_of_work.commit()

    with _create_unit_of_work(session_factory) as unit_of_work:
        loaded_classification = unit_of_work.datasets.get_dataset_version(
            "dataset-version-classification-1"
        )
        loaded_obb = unit_of_work.datasets.get_dataset_version("dataset-version-obb-1")

    assert loaded_classification == classification_version
    assert loaded_obb == obb_version


def test_model_repository_round_trip_persists_model_lineage() -> None:
    """验证 Model、ModelVersion 和 ModelBuild 可以完整落库并读回。"""

    session_factory = _create_session_factory()
    model = Model(
        model_id="model-1",
        project_id="project-1",
        model_name="yolox",
        model_type="yolox",
        task_type="detection",
        model_scale="s",
        scope_kind=PROJECT_MODEL_SCOPE,
        labels_file_id="labels-1",
        metadata={"source": "pretrained"},
    )
    model_version = ModelVersion(
        model_version_id="model-version-1",
        model_id="model-1",
        source_kind="pretrained-reference",
        file_ids=("file-1",),
        metadata={"storage_uri": "weights/yolox_s.pth"},
    )
    model_build = ModelBuild(
        model_build_id="model-build-1",
        model_id="model-1",
        source_model_version_id="model-version-1",
        build_format="onnx",
        runtime_backend="onnxruntime",
        runtime_precision="fp32",
        runtime_profile_id="runtime-1",
        conversion_task_id="conversion-1",
        file_ids=("file-2",),
        metadata={"target": "onnx"},
    )

    with _create_unit_of_work(session_factory) as unit_of_work:
        unit_of_work.models.save_model(model)
        unit_of_work.models.save_model_version(model_version)
        unit_of_work.models.save_model_build(model_build)
        unit_of_work.commit()

    with _create_unit_of_work(session_factory) as unit_of_work:
        loaded_model = unit_of_work.models.get_model("model-1")
        loaded_model_version = unit_of_work.models.get_model_version("model-version-1")
        loaded_model_build = unit_of_work.models.get_model_build("model-build-1")
        listed_model_versions = unit_of_work.models.list_model_versions("model-1")
        listed_model_builds = unit_of_work.models.list_model_builds("model-1")

    assert loaded_model == model
    # 首次保存时由仓储分配模型内序号，确认单条和列表读回的是同一个持久化版本。
    expected_version = replace(model_version, version_number=1)
    assert loaded_model_version == expected_version
    assert loaded_model_build == model_build
    assert listed_model_versions == (expected_version,)
    assert listed_model_builds == (model_build,)


def test_task_repository_round_trip_persists_task_runtime_records() -> None:
    """验证 TaskRecord、TaskAttempt、TaskEvent 与 ResourceProfile 可以完整落库并读回。"""

    session_factory = _create_session_factory()
    resource_profile = ResourceProfile(
        resource_profile_id="profile-training-default",
        profile_name="training-default",
        worker_pool="training",
        executor_mode="process",
        max_concurrency=2,
        metadata={"lane": "gpu"},
    )
    task_record = TaskRecord(
        task_id="task-1",
        task_kind="training",
        project_id="project-1",
        display_name="train yolox-s",
        created_by=DEFAULT_LOCAL_AUTH_USERNAME,
        created_at=datetime.now(timezone.utc).isoformat(),
        task_spec={"gpu_count": 1, "model_type": "yolox"},
        resource_profile_id="profile-training-default",
        worker_pool="training",
        metadata={"source": "manual"},
        state="running",
        current_attempt_no=1,
        started_at=datetime.now(timezone.utc).isoformat(),
        progress={"percent": 32},
    )
    task_attempt = TaskAttempt(
        attempt_id="attempt-1",
        task_id="task-1",
        attempt_no=1,
        worker_id="worker-training-1",
        host_id="host-a",
        process_id=1234,
        state="running",
        started_at=datetime.now(timezone.utc).isoformat(),
        heartbeat_at=datetime.now(timezone.utc).isoformat(),
        result={"epoch": 3},
        metadata={"launcher": "local"},
    )
    task_event = TaskEvent(
        event_id="event-1",
        task_id="task-1",
        attempt_id="attempt-1",
        event_type="progress",
        created_at=datetime.now(timezone.utc).isoformat(),
        message="epoch 3 finished",
        payload={"epoch": 3, "mAP": 0.72},
    )

    with _create_unit_of_work(session_factory) as unit_of_work:
        unit_of_work.resource_profiles.save_resource_profile(resource_profile)
        unit_of_work.tasks.save_task(task_record)
        unit_of_work.tasks.save_task_attempt(task_attempt)
        unit_of_work.tasks.save_task_event(task_event)
        unit_of_work.commit()

    with _create_unit_of_work(session_factory) as unit_of_work:
        loaded_resource_profile = unit_of_work.resource_profiles.get_resource_profile(
            "profile-training-default"
        )
        listed_resource_profiles = unit_of_work.resource_profiles.list_resource_profiles("training")
        loaded_task = unit_of_work.tasks.get_task("task-1")
        listed_tasks = unit_of_work.tasks.list_tasks("project-1")
        loaded_task_attempt = unit_of_work.tasks.get_task_attempt("attempt-1")
        listed_task_attempts = unit_of_work.tasks.list_task_attempts("task-1")
        loaded_task_event = unit_of_work.tasks.get_task_event("event-1")
        listed_task_events = unit_of_work.tasks.list_task_events("task-1")

    assert loaded_resource_profile == resource_profile
    assert listed_resource_profiles == (resource_profile,)
    assert loaded_task == task_record
    assert listed_tasks == (task_record,)
    assert loaded_task_attempt == task_attempt
    assert listed_task_attempts == (task_attempt,)
    assert loaded_task_event == task_event
    assert listed_task_events == (task_event,)


def test_unit_of_work_rollback_discards_uncommitted_aggregate() -> None:
    """验证 Unit of Work 回滚后不会留下未提交聚合。"""

    session_factory = _create_session_factory()
    dataset_version = DatasetVersion(
        dataset_version_id="dataset-version-rollback",
        dataset_id="dataset-1",
        project_id="project-1",
        task_type="detection",
        categories=(DatasetCategory(category_id=0, name="bolt"),),
        samples=(),
    )

    with _create_unit_of_work(session_factory) as unit_of_work:
        unit_of_work.datasets.save_dataset_version(dataset_version)
        unit_of_work.rollback()

    with _create_unit_of_work(session_factory) as unit_of_work:
        loaded_dataset_version = unit_of_work.datasets.get_dataset_version("dataset-version-rollback")

    assert loaded_dataset_version is None


def test_workflow_run_worker_epoch_is_immutable_after_create() -> None:
    """Run 创建后不能被 Runtime 后继 worker epoch 覆盖来源。"""

    session_factory = _create_session_factory()
    workflow_run = WorkflowRun(
        workflow_run_id="workflow-run-worker-provenance",
        workflow_runtime_id="workflow-runtime-stable",
        project_id="project-1",
        application_id="application-1",
        worker_instance_id="worker-epoch-original",
        state="running",
        created_at="2026-08-19T00:00:00Z",
    )
    with _create_unit_of_work(session_factory) as unit_of_work:
        unit_of_work.workflow_runtime.save_workflow_run(workflow_run)
        unit_of_work.commit()

    with pytest.raises(PersistenceOperationError, match="worker epoch 来源不可变"):
        with _create_unit_of_work(session_factory) as unit_of_work:
            unit_of_work.workflow_runtime.save_workflow_run(
                replace(
                    workflow_run,
                    worker_instance_id="worker-epoch-replacement",
                    state="succeeded",
                )
            )
            unit_of_work.commit()

    with _create_unit_of_work(session_factory) as unit_of_work:
        persisted_run = unit_of_work.workflow_runtime.get_workflow_run(
            workflow_run.workflow_run_id
        )

    assert persisted_run is not None
    assert persisted_run.worker_instance_id == "worker-epoch-original"
    assert persisted_run.state == "running"


def _create_session_factory() -> SessionFactory:
    """创建用于持久化测试的 SessionFactory。

    返回：
    - 已创建好测试 schema 的 SessionFactory。
    """

    session_factory = SessionFactory(DatabaseSettings(url="sqlite+pysqlite:///:memory:"))
    Base.metadata.create_all(session_factory.engine)

    return session_factory


class _create_unit_of_work:
    """为测试提供简易 Unit of Work 上下文包装。"""

    def __init__(self, session_factory: SessionFactory) -> None:
        """初始化测试用上下文包装。

        参数：
        - session_factory：当前测试使用的 SessionFactory。
        """

        self.session_factory = session_factory
        self.unit_of_work: SqlAlchemyUnitOfWork | None = None

    def __enter__(self) -> SqlAlchemyUnitOfWork:
        """创建并返回一个新的 Unit of Work。

        返回：
        - 当前测试上下文使用的 Unit of Work。
        """

        self.unit_of_work = SqlAlchemyUnitOfWork(self.session_factory.create_session())
        return self.unit_of_work

    def __exit__(self, exc_type: object, exc: object, exc_tb: object) -> None:
        """关闭测试上下文中的 Unit of Work。

        参数：
        - exc_type：异常类型。
        - exc：异常对象。
        - exc_tb：异常栈。
        """

        if self.unit_of_work is not None:
            if exc is not None:
                self.unit_of_work.rollback()
            self.unit_of_work.close()
