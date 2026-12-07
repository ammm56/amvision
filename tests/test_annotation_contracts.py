"""标注几何、迁移与权限边界的最小验证。"""

import importlib.util
from pathlib import Path
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from alembic.migration import MigrationContext
from alembic.operations import Operations
from backend.contracts.annotations import Draft, Rules, CreateJob
from backend.service.domain.annotations import validate_draft
from backend.service.application.errors import InvalidRequestError
from backend.service.application.auth.permissions import validate_page_access

RULES = Rules(categories=[{"id": 0, "name": "bolt"}])


@pytest.mark.parametrize(
    "draft,kind",
    [
        (
            {"objects": [{"id": "o", "category_id": 0, "bbox": [0, 0, 101, 5]}]},
            "detection",
        ),
        ({"disposition": "negative"}, "classification"),
        (
            {"objects": [{"id": "o", "category_id": 9, "bbox": [0, 0, 5, 5]}]},
            "detection",
        ),
        (
            {
                "objects": [
                    {
                        "id": "o",
                        "category_id": 0,
                        "rle": {"size": [80, 100], "counts": [1, 7]},
                    }
                ]
            },
            "segmentation",
        ),
        ({"disposition": "skipped"}, "detection"),
    ],
)
def test_invalid_geometry_and_disposition(draft, kind):
    """非法几何、未知类别、错误像素数和无原因跳过不能持久化。"""
    with pytest.raises(InvalidRequestError):
        validate_draft(Draft.model_validate(draft), kind, RULES, 100, 80)


def test_annotation_only_account_can_open_project():
    """标注账号可发现所属项目，不要求其他资源权限。"""
    validate_page_access(["projects", "annotations"], ["annotations:read"])


def test_image_batch_identity_cannot_be_path():
    """上传身份不得成为任意受管路径。"""
    with pytest.raises(ValidationError):
        CreateJob(
            request_id="r",
            project_id="p",
            name="job",
            task_type="detection",
            source_kind="image_batch",
            image_batch_id="../../other",
            rules=RULES,
        )


def test_annotation_migration_and_existing_schema(tmp_path):
    """增量迁移和初始化已创建同表的路径均可运行，降级按引用顺序删除。"""
    path = Path("backend/alembic/versions/f3a8c2e7b901_add_annotation_workspace.py")
    spec = importlib.util.spec_from_file_location("annotation_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    batch_path = path.with_name("aa43f9271b0e_add_annotation_image_batches.py")
    batch_spec = importlib.util.spec_from_file_location("annotation_batch_migration", batch_path)
    batch_module = importlib.util.module_from_spec(batch_spec)
    batch_spec.loader.exec_module(batch_module)
    engine = create_engine("sqlite:///" + (tmp_path / "migration.db").as_posix())
    try:
        with engine.begin() as connection:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                # context proxy 仅供是否离线判断，使用实际迁移环境。
                from unittest.mock import patch

                with patch("alembic.context.is_offline_mode", return_value=False):
                    module.upgrade()
                    module.upgrade()
                    batch_module.upgrade()
                    batch_module.upgrade()
                assert {
                    "annotation_jobs",
                    "annotation_samples",
                    "annotation_versions",
                    "annotation_events",
                    "annotation_image_batches",
                } <= set(inspect(connection).get_table_names())
                batch_module.downgrade()
                module.downgrade()
                assert not inspect(connection).has_table("annotation_jobs")
    finally:
        engine.dispose()
