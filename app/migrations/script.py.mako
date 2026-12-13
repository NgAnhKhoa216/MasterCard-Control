"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""
from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade():
    ${upgrades if upgrades else "pass"}


def downgrade():
    # Dữ liệu tiền: không viết downgrade xóa bảng/cột. Khôi phục bằng backup (pg_restore).
    raise NotImplementedError("Không hỗ trợ hạ phiên bản schema. Hãy khôi phục từ file backup.")
