"""Chuẩn bị database PostgreSQL khi ứng dụng khởi động, và nâng cấp cấu trúc khi người dùng xác nhận.

prepare(): kiểm tra kết nối -> tạo bảng nếu database trống (không tự nâng cấp/xóa gì)
-> thêm các mã đặc biệt mặc định nếu thiếu (giống init_db của bản SQLite).
upgrade_schema(): CHỈ khi cấu trúc cũ hơn ứng dụng (OUTDATED): sao lưu trước, rồi nâng cấp trong
một transaction; kết quả xác định bằng phiên bản đọc lại từ database.
"""
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from . import backup, config, database, schema

# Mã trạng thái (Readiness.code) cho giao diện: mã kết nối của database.check_connection, cộng thêm:
READY = "ok"
CONFIG_ERROR = "config_error"
EMBEDDED_FAILED = "embedded_failed"   # không bật được PostgreSQL tích hợp
PREPARE_FAILED = "prepare_failed"


def schema_code(state_code):
    return f"schema_{state_code}"   # schema_outdated / schema_newer / schema_unmanaged


@dataclass(frozen=True)
class Readiness:
    ok: bool
    message: str
    detail: str = ""
    code: str = ""

    @property
    def can_upgrade(self):
        return self.code == schema_code(schema.OUTDATED)


def seed_special_codes(conn):
    conn.execute(
        text("""INSERT INTO staff (ma_key, ma, ho_ten, loai) VALUES (:ma_key, :ma, :ho_ten, :loai)
                ON CONFLICT (ma_key) DO NOTHING"""),
        [{"ma_key": ma.strip().lower(), "ma": ma, "ho_ten": ho_ten, "loai": loai}
         for ma, loai, ho_ten in config.MA_DAC_BIET],
    )


def prepare(engine, settings):
    status = database.check_connection(engine, settings)
    if not status.ok:
        return Readiness(False, status.message, status.detail, status.code)
    try:
        state = schema.ensure_schema(engine)
        if state.code != schema.CURRENT:
            return Readiness(False, state.message, f"phiên bản database: {state.current}, ứng dụng: {state.head}",
                             schema_code(state.code))
        with engine.begin() as conn:
            seed_special_codes(conn)
    except DBAPIError as exc:
        detail = str(exc.orig).strip() if exc.orig is not None else str(exc)
        return Readiness(False, "Không chuẩn bị được database.", detail, PREPARE_FAILED)
    return Readiness(True, "Database sẵn sàng.", code=READY)


# ---------- Nâng cấp cấu trúc (sau khi sao lưu + người dùng xác nhận) ----------
UPGRADED = "upgraded"      # đã nâng cấp xong (phiên bản đọc lại = phiên bản ứng dụng)
UNCHANGED = "unchanged"    # chắc chắn không đổi (chưa chạy, hoặc phiên bản đọc lại vẫn như cũ)
UNKNOWN = "unknown"        # không xác định được: phải kiểm tra / khôi phục bản sao lưu


class UpgradeError(Exception):
    def __init__(self, message, outcome, backup_info=None):
        super().__init__(message)
        self.outcome = outcome
        self.backup = backup_info


@dataclass(frozen=True)
class UpgradeResult:
    before: str
    after: str
    backup: backup.BackupInfo


def upgrade_schema(engine, settings, directory=None):
    """Sao lưu rồi nâng cấp cấu trúc database lên phiên bản của ứng dụng.

    - Chỉ chạy khi trạng thái là OUTDATED; trường hợp khác không đụng tới database.
    - Sao lưu lỗi -> không nâng cấp.
    - Mọi migration chạy trong MỘT transaction (DDL của PostgreSQL có transaction): lỗi thì rollback hết.
    - Kết quả không suy ra từ việc có/không có lỗi, mà từ phiên bản đọc lại trong database
      (bảng alembic_version được cập nhật trong cùng transaction với các thay đổi)."""
    before = schema.schema_state(engine)
    if before.code != schema.OUTDATED:
        raise UpgradeError(f"Không nâng cấp: {before.message}", UNCHANGED)
    try:
        saved = backup.create_backup(engine, settings, "truoc_nang_cap", directory)
    except backup.BackupError as exc:
        raise UpgradeError(f"Không sao lưu được nên CHƯA nâng cấp. Database KHÔNG thay đổi. {exc}",
                           UNCHANGED) from None
    error = None
    try:
        schema.upgrade_to_head(engine)
    except Exception as exc:  # noqa: BLE001 - mọi lỗi đều phải được đánh giá bằng bằng chứng bên dưới
        error = exc
    try:
        after = schema.schema_state(engine)
    except Exception as exc:  # noqa: BLE001
        raise UpgradeError(
            f"KHÔNG xác định được kết quả nâng cấp (không đọc lại được phiên bản: {_short(exc)}). "
            f"Kiểm tra lại; nếu dữ liệu sai, khôi phục bản sao lưu {saved.name}.", UNKNOWN, saved) from None
    if after.code == schema.CURRENT:
        return UpgradeResult(before.current, after.current, saved)
    if after.current == before.current:
        reason = f" Lỗi: {_short(error)}" if error else ""
        raise UpgradeError(f"Nâng cấp không thành công. Database KHÔNG thay đổi (vẫn phiên bản {before.current})."
                           f"{reason} Bản sao lưu: {saved.name}.", UNCHANGED, saved)
    raise UpgradeError(
        f"KHÔNG xác định được kết quả nâng cấp (phiên bản trước {before.current}, sau {after.current}). "
        f"Kiểm tra lại; nếu dữ liệu sai, khôi phục bản sao lưu {saved.name}.", UNKNOWN, saved)


def _short(exc):
    if isinstance(exc, DBAPIError) and exc.orig is not None:
        exc = exc.orig
    return " ".join(str(exc).split())[:300] or type(exc).__name__
