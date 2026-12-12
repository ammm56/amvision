"""保存自动标注写入前的样本来源，供整批撤回恢复。"""

import sqlalchemy as sa
from alembic import context, op

revision = "a6c3b9f0e214"
down_revision = "e9b4d1c2a701"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加可空来源列，历史撤回记录保留原数据。"""
    if not context.is_offline_mode():
        columns = sa.inspect(op.get_bind()).get_columns("auto_annotation_applications")
        if any(column["name"] == "before_annotation_source" for column in columns):
            return
    op.add_column(
        "auto_annotation_applications",
        sa.Column("before_annotation_source", sa.String(16), nullable=True),
    )


def downgrade() -> None:
    """移除来源快照列，保留标注与其他撤回记录。"""
    with op.batch_alter_table("auto_annotation_applications") as batch_op:
        batch_op.drop_column("before_annotation_source")
