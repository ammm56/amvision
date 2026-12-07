"""登记新上传的标注图片批次，已有作业继续读取独立来源快照。"""

from alembic import context, op
import sqlalchemy as sa

revision = "aa43f9271b0e"
down_revision = "f3a8c2e7b901"
branch_labels = None
depends_on = None


def upgrade():
    """建立批次目录，兼容通过当前 ORM 初始化的安装。"""
    table = "annotation_image_batches"
    columns = [
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("project_id", sa.String(128), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("sample_count", sa.Integer()),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.String(64), nullable=False),
    ]
    inspector = None if context.is_offline_mode() else sa.inspect(op.get_bind())
    if inspector is None or not inspector.has_table(table):
        op.create_table(table, *columns)
    elif not {col.name for col in columns}.issubset(
        col["name"] for col in inspector.get_columns(table)
    ):
        raise RuntimeError("标注图片批次表结构不完整")
    name = "ix_annotation_image_batches_project_id"
    if inspector is None or name not in {
        index["name"] for index in inspector.get_indexes(table)
    }:
        op.create_index(name, table, ["project_id"])


def downgrade():
    """移除批次登记，保留来源文件与作业。"""
    op.drop_table("annotation_image_batches")
