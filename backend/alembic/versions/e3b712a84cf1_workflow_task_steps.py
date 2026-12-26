"""任务与续接凭据同事务提交。开发旧文件从不导入。"""

import sqlalchemy as sa
from alembic import context, op

revision = "e3b712a84cf1"
down_revision = "d2b1f57e3a60"
branch_labels = None
depends_on = None
TABLE = "workflow_task_steps"


def upgrade() -> None:
    """新建空表。全新安装可能已经由基线元数据创建。"""
    if not context.is_offline_mode() and sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("runtime_id", sa.String(128), primary_key=True),
        sa.Column("step_id", sa.String(64), primary_key=True),
        sa.Column("submission_key", sa.String(64), unique=True),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_index("ix_workflow_steps_state", TABLE, ["runtime_id", "state"])


def downgrade() -> None:
    """有防重凭据时拒绝丢弃。"""
    if not context.is_offline_mode() and op.get_bind().scalar(sa.select(sa.func.count()).select_from(sa.table(TABLE))):
        raise RuntimeError("存在任务续接凭据，不能直接降级")
    op.drop_table(TABLE)
