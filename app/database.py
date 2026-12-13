"""Kết nối PostgreSQL local qua SQLAlchemy 2 + psycopg 3.

- URL không chứa mật khẩu: libpq tự đọc mật khẩu từ pgpass.conf (xem config.pgpass_path).
- Pool nhỏ, pool_pre_ping để tự nối lại sau khi PostgreSQL khởi động lại.
- check_connection() trả về trạng thái kèm thông báo tiếng Việt để hiển thị cho người dùng.
"""
import os
import re
import socket
import subprocess
from dataclasses import dataclass

from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from . import config

CONNECT_TIMEOUT = 5  # giây


def make_url(settings, dbname=None):
    return URL.create(
        "postgresql+psycopg",
        username=settings.user,
        host=settings.host,
        port=settings.port,
        database=dbname or settings.dbname,
    )


def safe_url(settings):
    """Chuỗi kết nối để ghi log / hiển thị (không bao giờ có mật khẩu)."""
    return make_url(settings).render_as_string(hide_password=True)


def make_engine(settings, dbname=None, **overrides):
    options = dict(
        pool_size=5,
        max_overflow=5,
        pool_timeout=10,
        pool_pre_ping=True,      # kiểm tra kết nối trước khi dùng: tự nối lại sau khi server restart
        pool_recycle=1800,
        connect_args={"connect_timeout": CONNECT_TIMEOUT, "application_name": config.APP_NAME},
    )
    options.update(overrides)
    if options.get("poolclass") is NullPool:  # NullPool không nhận các tham số kích thước pool
        for key in ("pool_size", "max_overflow", "pool_timeout", "pool_recycle"):
            options.pop(key)
    return create_engine(make_url(settings, dbname), **options)


# ---------- Kiểm tra kết nối ----------
OK = "ok"
SERVER_UNREACHABLE = "server_unreachable"
NO_PASSWORD = "no_password"
AUTH_FAILED = "auth_failed"
DATABASE_MISSING = "database_missing"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class DbStatus:
    code: str
    message: str      # thông báo cho người dùng
    detail: str = ""  # lỗi gốc của PostgreSQL (không chứa mật khẩu)

    @property
    def ok(self):
        return self.code == OK


def _messages(settings):
    where = f"{settings.host}:{settings.port}"
    pgpass = config.pgpass_path()
    return {
        OK: "Đã kết nối PostgreSQL.",
        SERVER_UNREACHABLE: (
            f"Không kết nối được PostgreSQL tại {where}. Kiểm tra PostgreSQL đã được cài đặt và "
            "dịch vụ (service) postgresql đang chạy: mở Services (services.msc), tìm "
            "\"postgresql\", chọn Start."
        ),
        NO_PASSWORD: (
            f"Chưa có mật khẩu cho user \"{settings.user}\". Thêm dòng "
            f"\"{settings.host}:{settings.port}:*:{settings.user}:<mật khẩu>\" vào file {pgpass} "
            "(host phải ghi giống hệt trong config.ini)."
        ),
        AUTH_FAILED: (
            f"Sai mật khẩu hoặc user \"{settings.user}\" không được phép đăng nhập. "
            f"Kiểm tra mật khẩu trong file {pgpass}."
        ),
        DATABASE_MISSING: (
            f"Chưa có database \"{settings.dbname}\". Hãy chạy bước tạo database lần đầu theo hướng dẫn cài đặt."
        ),
        UNKNOWN: "Không kết nối được database. Xem chi tiết lỗi bên dưới.",
    } | ({
        SERVER_UNREACHABLE: ("PostgreSQL tích hợp của phần mềm đã dừng. Đóng phần mềm rồi mở lại; nếu vẫn lỗi, "
                             "khởi động lại máy."),
    } if settings.embedded else {})


def _port_open(settings):
    try:
        with socket.create_connection((settings.host, settings.port), timeout=CONNECT_TIMEOUT):
            return True
    except OSError:
        return False


def _classify(settings, error_text):
    t = error_text.lower()
    if "no password supplied" in t:
        return NO_PASSWORD
    if "password authentication failed" in t or "no pg_hba.conf entry" in t:
        return AUTH_FAILED
    if "does not exist" in t and "database" in t:
        return DATABASE_MISSING
    # Thông báo có thể bằng ngôn ngữ khác: vào database "postgres" bằng cùng user rồi hỏi
    # thẳng pg_database. Chỉ báo "chưa có database" khi chắc chắn database không tồn tại
    # (nếu có tồn tại mà vẫn không vào được, ví dụ bị thu quyền CONNECT, thì là lỗi khác).
    if settings.dbname != "postgres":
        probe = make_engine(settings, dbname="postgres", poolclass=NullPool)
        try:
            with probe.connect() as conn:
                exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"),
                                      {"n": settings.dbname}).first()
            if exists is None:
                return DATABASE_MISSING
        except DBAPIError:
            pass
        finally:
            probe.dispose()
    return UNKNOWN


# ---------- Dịch vụ PostgreSQL trên Windows (CHỈ ĐỌC: ứng dụng không bao giờ bật/tắt dịch vụ) ----------
SC_STATES = {1: "stopped", 2: "start_pending", 3: "stop_pending", 4: "running",
             5: "continue_pending", 6: "pause_pending", 7: "paused"}


def parse_sc_state(output):
    """Trạng thái từ kết quả `sc query <tên>`. Dùng mã số (không phụ thuộc ngôn ngữ Windows)."""
    m = re.search(r"STATE\s*:\s*(\d+)", output or "")
    return SC_STATES.get(int(m.group(1)), "unknown") if m else "unknown"


def _windows_service_names():
    import winreg  # chỉ có trên Windows
    names = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services") as key:
        for i in range(winreg.QueryInfoKey(key)[0]):
            name = winreg.EnumKey(key, i)
            if name.lower().startswith("postgresql"):
                names.append(name)
    return sorted(names)


def postgres_services():
    """[(tên dịch vụ, trạng thái)] của các dịch vụ PostgreSQL trên Windows ([] = không có dịch vụ nào).
    None: không phải Windows hoặc không đọc được registry. Chỉ đọc (registry + `sc query`)."""
    if os.name != "nt":
        return None
    try:
        names = _windows_service_names()
    except OSError:
        return None
    result = []
    for name in names:
        try:
            out = subprocess.run(["sc", "query", name], capture_output=True, text=True, errors="replace",
                                 timeout=5, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        result.append((name, parse_sc_state(out)))
    return result


def service_hint(settings, services):
    """Thêm hướng dẫn cụ thể theo trạng thái dịch vụ (khi không kết nối được tới cổng)."""
    where = f"{settings.host}:{settings.port}"
    if not services:
        return ""
    stopped = [n for n, st in services if st in ("stopped", "paused", "stop_pending", "pause_pending")]
    starting = [n for n, st in services if st in ("start_pending", "continue_pending")]
    running = [n for n, st in services if st == "running"]
    if stopped and not running:
        return (f"Dịch vụ {', '.join(stopped)} đang DỪNG. Mở Services (services.msc), chọn dịch vụ này, bấm Start "
                "(nên đặt Startup type = Automatic), rồi bấm \"Thử lại\". Phần mềm không tự bật dịch vụ.")
    if starting and not running:
        return f"Dịch vụ {', '.join(starting)} đang khởi động. Chờ vài giây rồi bấm \"Thử lại\"."
    if running:
        return (f"Dịch vụ {', '.join(running)} đang chạy nhưng không nhận kết nối tại {where}. "
                "Kiểm tra cổng (port) trong config.ini có đúng cổng của PostgreSQL không.")
    return ""


def check_connection(engine, settings):
    """Thử kết nối và chạy SELECT 1. Không ném lỗi: luôn trả về DbStatus."""
    msgs = _messages(settings)
    if not _port_open(settings):
        if settings.embedded:          # không liên quan dịch vụ PostgreSQL cài riêng trên Windows
            return DbStatus(SERVER_UNREACHABLE, msgs[SERVER_UNREACHABLE])
        services = postgres_services()
        if services == []:
            return DbStatus(SERVER_UNREACHABLE, (
                f"Không kết nối được PostgreSQL tại {settings.host}:{settings.port} và không thấy dịch vụ "
                "PostgreSQL nào trên máy. Cài PostgreSQL 17 trở lên theo hướng dẫn cài đặt, rồi bấm \"Thử lại\"."))
        hint = service_hint(settings, services)
        if hint:
            return DbStatus(SERVER_UNREACHABLE,
                            f"Không kết nối được PostgreSQL tại {settings.host}:{settings.port}. {hint}")
        return DbStatus(SERVER_UNREACHABLE, msgs[SERVER_UNREACHABLE])
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return DbStatus(OK, msgs[OK])
    except DBAPIError as exc:
        detail = str(exc.orig).strip() if exc.orig is not None else str(exc)
        code = _classify(settings, detail)
        return DbStatus(code, msgs[code], detail)
