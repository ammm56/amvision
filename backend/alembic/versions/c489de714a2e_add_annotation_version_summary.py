"""回填不可变标注版本统计，保留原始快照和摘要。"""

from alembic import context, op
from alembic.util import CommandError
import sqlalchemy as sa

from backend.service.domain.annotation_version_statistics import version_statistics

revision = "c489de714a2e"
down_revision = "104e9bc37ad2"
branch_labels = None
depends_on = None


def upgrade():
    """一次只处理一个历史快照，重试时略过此前成功写入的统计。"""
    if context.is_offline_mode():
        raise CommandError("标注版本统计迁移需要连接数据库以回填现有快照")

    versions = sa.table(
        "annotation_versions",
        sa.column("id", sa.String(128)),
        sa.column("snapshot", sa.JSON()),
        sa.column("summary", sa.JSON(none_as_null=True)),
    )
    with op.get_context().autocommit_block():
        conn = op.get_bind()
        if "summary" not in {
            col["name"] for col in sa.inspect(conn).get_columns(versions.name)
        }:
            op.add_column(versions.name, sa.Column("summary", sa.JSON(), nullable=True))
        missing = versions.c.summary.is_(None)
        pending = (
            sa.select(versions.c.id, versions.c.snapshot)
            .where(missing, versions.c.id > sa.bindparam("last_id"))
            .order_by(versions.c.id)
            .limit(1)
        )
        last_id = ""
        while row := conn.execute(pending, {"last_id": last_id}).first():
            last_id, snapshot = row
            conn.execute(
                versions.update()
                .where(versions.c.id == last_id, missing)
                .values(summary=version_statistics(snapshot["samples"]))
            )
            del row, snapshot


def downgrade():
    """删除派生统计，保留快照与发布记录。"""
    op.drop_column("annotation_versions", "summary")
