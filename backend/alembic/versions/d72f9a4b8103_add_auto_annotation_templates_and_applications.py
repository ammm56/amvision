"""新增自动标注配置模板与草稿应用撤销补偿记录表。"""

from alembic import context, op
import sqlalchemy as sa

revision = "d72f9a4b8103"
down_revision = "c489de714a2e"
branch_labels = None
depends_on = None


def upgrade():
    """创建 auto_annotation_templates 与 auto_annotation_applications 表。"""
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    if inspector is None or not inspector.has_table("auto_annotation_templates"):
        op.create_table(
            "auto_annotation_templates",
            sa.Column("id", sa.String(128), primary_key=True),
            sa.Column("project_id", sa.String(128), nullable=False),
            sa.Column("task_type", sa.String(32), nullable=False),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("source_kind", sa.String(32), nullable=False),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("created_by", sa.String(128), nullable=False),
            sa.Column("created_at", sa.String(64), nullable=False),
            sa.Column("updated_at", sa.String(64), nullable=False),
        )
        op.create_index(
            "ix_auto_annotation_templates_project_id",
            "auto_annotation_templates",
            ["project_id"],
        )
        op.create_index(
            "ix_auto_annotation_template_project_task",
            "auto_annotation_templates",
            ["project_id", "task_type"],
        )
    if inspector is None or not inspector.has_table("auto_annotation_applications"):
        op.create_table(
            "auto_annotation_applications",
            sa.Column("id", sa.String(128), primary_key=True),
            sa.Column(
                "job_id",
                sa.String(128),
                sa.ForeignKey("annotation_jobs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "run_id",
                sa.String(128),
                sa.ForeignKey("auto_annotation_runs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("sample_id", sa.String(128), nullable=False),
            sa.Column("mode", sa.String(32), nullable=False),
            sa.Column("candidate_ids", sa.JSON(), nullable=False),
            sa.Column("object_ids", sa.JSON(), nullable=False),
            sa.Column("before_revision", sa.Integer(), nullable=False),
            sa.Column("after_revision", sa.Integer(), nullable=False),
            sa.Column("reverted_by_application_id", sa.String(128)),
            sa.Column("actor", sa.String(128), nullable=False),
            sa.Column("created_at", sa.String(64), nullable=False),
        )
        op.create_index(
            "ix_auto_annotation_applications_job_id",
            "auto_annotation_applications",
            ["job_id"],
        )
        op.create_index(
            "ix_auto_annotation_applications_run_id",
            "auto_annotation_applications",
            ["run_id"],
        )
        op.create_index(
            "ix_auto_annotation_app_job_run",
            "auto_annotation_applications",
            ["job_id", "run_id"],
        )


def downgrade():
    """移除模板与草稿应用记录表。"""
    op.drop_table("auto_annotation_applications")
    op.drop_table("auto_annotation_templates")
