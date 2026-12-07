"""登记自动标注运行和样本结果，保留已有标注作业。"""

from alembic import context, op
import sqlalchemy as sa

revision = "104e9bc37ad2"
down_revision = "aa43f9271b0e"
branch_labels = None
depends_on = None


def upgrade():
    """登记自动标注运行、固定输入与候选。"""
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    if inspector is None or not inspector.has_table("auto_annotation_runs"):
        op.create_table(
            "auto_annotation_runs",
            sa.Column("id", sa.String(128), primary_key=True),
            sa.Column(
                "job_id",
                sa.String(128),
                sa.ForeignKey("annotation_jobs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("task_id", sa.String(128), nullable=False, unique=True),
            sa.Column("mode", sa.String(16), nullable=False),
            sa.Column("parent_id", sa.String(128)),
            sa.Column("request_digest", sa.String(64), nullable=False),
            sa.Column("config_digest", sa.String(64), nullable=False),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("created_by", sa.String(128), nullable=False),
            sa.Column("created_at", sa.String(64), nullable=False),
        )
        op.create_index(
            "ix_auto_annotation_runs_job_id", "auto_annotation_runs", ["job_id"]
        )
    if inspector is None or not inspector.has_table("auto_annotation_samples"):
        op.create_table(
            "auto_annotation_samples",
            sa.Column(
                "run_id",
                sa.String(128),
                sa.ForeignKey("auto_annotation_runs.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("sample_id", sa.String(128), primary_key=True),
            sa.Column("ordinal", sa.Integer(), nullable=False),
            sa.Column("image_digest", sa.String(64), nullable=False),
            sa.Column("draft_revision", sa.Integer(), nullable=False),
            sa.Column("applied_revision", sa.Integer()),
            sa.Column("state", sa.String(16), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("elapsed_ms", sa.Integer()),
            sa.Column("error_code", sa.String(64)),
            sa.Column("error", sa.String(1024)),
            sa.Column("result_run_id", sa.String(128)),
            sa.Column("candidates", sa.JSON(), nullable=False),
        )
        op.create_index(
            "ix_auto_annotation_sample_run_state",
            "auto_annotation_samples",
            ["run_id", "state"],
        )
    elif "applied_revision" not in {
        column["name"] for column in inspector.get_columns("auto_annotation_samples")
    }:
        op.add_column(
            "auto_annotation_samples", sa.Column("applied_revision", sa.Integer())
        )


def downgrade():
    """移除自动标注数据。"""
    op.drop_table("auto_annotation_samples")
    op.drop_table("auto_annotation_runs")
