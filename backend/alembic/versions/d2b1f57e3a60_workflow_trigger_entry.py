"""外部触发绑定稳定的入口节点标识。旧数据由离线迁移工具按确切发布版本转换。"""

import sqlalchemy as sa
from alembic import context, op

revision = "d2b1f57e3a60"
down_revision = "a6c3b9f0e214"
branch_labels = None
depends_on = None

TABLE = "workflow_trigger_sources"


def upgrade() -> None:
    """普通图整图调用使用空值。禁止按当前草稿或显示名自动推断。"""
    if not context.is_offline_mode():
        if any(c["name"] == "entry_id" for c in sa.inspect(op.get_bind()).get_columns(TABLE)):
            return
    op.add_column(TABLE, sa.Column("entry_id", sa.String(256), nullable=True))


def downgrade() -> None:
    """必须先还原匹配的旧图和绑定，避免破坏新发布的稳定入口。"""
    if not context.is_offline_mode():
        table = sa.table(TABLE, sa.column("entry_id"))
        if op.get_bind().scalar(sa.select(sa.func.count()).where(table.c.entry_id.is_not(None))):
            raise RuntimeError("仍存在按入口标识绑定的触发，请先从备份还原原版本和绑定")
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("entry_id")
