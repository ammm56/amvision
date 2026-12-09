"""简化标注样本为三态并清理历史审核字段、支持批次整批撤销。"""

import sqlalchemy as sa
from alembic import context, op

revision = "e9b4d1c2a701"
down_revision = "d72f9a4b8103"
branch_labels = None
depends_on = None


def upgrade():
    """清空开发期历史标注表并重构样本与自动写入快照列。"""
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    if inspector is not None:
        # 开发期彻底清理旧标注/自动标注历史记录，不保留迁移包袱。
        for table in (
            "auto_annotation_applications",
            "auto_annotation_samples",
            "auto_annotation_runs",
            "annotation_events",
            "annotation_versions",
            "annotation_samples",
            "annotation_jobs",
        ):
            if inspector.has_table(table):
                op.execute(sa.text(f"DELETE FROM {table}"))

        sample_cols = {
            col["name"] for col in inspector.get_columns("annotation_samples")
        }
        with op.batch_alter_table("annotation_samples") as batch_op:
            if "review" in sample_cols:
                batch_op.drop_column("review")
            if "annotation_source" not in sample_cols:
                batch_op.add_column(
                    sa.Column(
                        "annotation_source",
                        sa.String(16),
                        nullable=False,
                        server_default="none",
                    )
                )

        app_cols = {
            col["name"] for col in inspector.get_columns("auto_annotation_applications")
        }
        with op.batch_alter_table("auto_annotation_applications") as batch_op:
            if "before_draft" not in app_cols:
                batch_op.add_column(sa.Column("before_draft", sa.JSON(), nullable=True))
            if "before_status" not in app_cols:
                batch_op.add_column(
                    sa.Column(
                        "before_status",
                        sa.String(32),
                        nullable=False,
                        server_default="unannotated",
                    )
                )
    else:
        with op.batch_alter_table("annotation_samples") as batch_op:
            batch_op.drop_column("review")
            batch_op.add_column(
                sa.Column(
                    "annotation_source",
                    sa.String(16),
                    nullable=False,
                    server_default="none",
                )
            )
        with op.batch_alter_table("auto_annotation_applications") as batch_op:
            batch_op.add_column(sa.Column("before_draft", sa.JSON(), nullable=True))
            batch_op.add_column(
                sa.Column(
                    "before_status",
                    sa.String(32),
                    nullable=False,
                    server_default="unannotated",
                )
            )


def downgrade():
    """恢复旧样本 review 列及移除批次撤销快照列。"""
    with op.batch_alter_table("auto_annotation_applications") as batch_op:
        batch_op.drop_column("before_status")
        batch_op.drop_column("before_draft")
    with op.batch_alter_table("annotation_samples") as batch_op:
        batch_op.drop_column("annotation_source")
        batch_op.add_column(
            sa.Column(
                "review",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
