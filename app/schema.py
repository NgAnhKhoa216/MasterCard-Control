"""Quản lý phiên bản cấu trúc database (Alembic).

Quy tắc an toàn dữ liệu:
- Database trống: tự tạo bảng (ensure_schema).
- Database cũ hơn ứng dụng (OUTDATED): KHÔNG tự nâng cấp. Phải backup và người dùng xác nhận,
  rồi mới gọi upgrade_to_head().
- Database mới hơn ứng dụng (NEWER) hoặc có bảng lạ không do ứng dụng quản lý (UNMANAGED):
  không đụng vào, báo lỗi.
- Migration không bao giờ xóa bảng (downgrade bị chặn).
"""
from dataclasses import dataclass
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import inspect, text

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
# Chờ khóa bảng tối đa bao lâu khi tạo/nâng cấp bảng: chương trình khác (pgAdmin...) đang giữ khóa thì
# báo lỗi (transaction rollback, database không đổi) thay vì treo mãi.
UPGRADE_LOCK_TIMEOUT = "10s"
APP_TABLES = {"staff", "transfers", "mastercard_days", "daily_close", "cash_counts", "advances"}

EMPTY = "empty"            # chưa có bảng nào của ứng dụng
CURRENT = "current"        # đúng phiên bản
OUTDATED = "outdated"      # cần nâng cấp (backup + xác nhận trước)
NEWER = "newer"            # database do bản ứng dụng mới hơn tạo
UNMANAGED = "unmanaged"    # có bảng nhưng không có thông tin phiên bản

MESSAGES = {
    EMPTY: "Database chưa có dữ liệu. Ứng dụng sẽ tạo các bảng.",
    CURRENT: "Cấu trúc database đúng phiên bản.",
    OUTDATED: "Cấu trúc database cũ hơn ứng dụng. Cần sao lưu dữ liệu rồi xác nhận nâng cấp.",
    NEWER: "Database được tạo bởi phiên bản ứng dụng mới hơn. Hãy dùng bản ứng dụng mới nhất.",
    UNMANAGED: "Database đã có bảng nhưng không rõ phiên bản. Ứng dụng không thay đổi database này.",
}


@dataclass(frozen=True)
class SchemaState:
    code: str
    current: str | None
    head: str

    @property
    def message(self):
        return MESSAGES[self.code]


def _config(connection=None):
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    if connection is not None:
        cfg.attributes["connection"] = connection
    return cfg


def _script():
    return ScriptDirectory.from_config(_config())


def head_revision():
    return _script().get_current_head()


def schema_state(engine):
    script = _script()
    head = script.get_current_head()
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
        tables = set(inspect(conn).get_table_names())
    if current is None:
        code = UNMANAGED if tables & APP_TABLES else EMPTY
    elif current == head:
        code = CURRENT
    else:
        try:
            script.get_revision(current)
            code = OUTDATED
        except CommandError:
            code = NEWER
    return SchemaState(code, current, head)


def upgrade_to_head(engine):
    """Chạy các migration còn thiếu, tất cả trong MỘT transaction (lỗi thì rollback hết)."""
    with engine.begin() as conn:
        conn.execute(text(f"SET LOCAL lock_timeout = '{UPGRADE_LOCK_TIMEOUT}'"))
        command.upgrade(_config(conn), "head")


def ensure_schema(engine):
    """Gọi khi khởi động: chỉ tự tạo bảng khi database trống. Trả về trạng thái sau cùng."""
    state = schema_state(engine)
    if state.code == EMPTY:
        upgrade_to_head(engine)
        state = schema_state(engine)
    return state
