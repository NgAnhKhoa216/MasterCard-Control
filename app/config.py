"""Cấu hình chung của phần mềm."""
import configparser
import os
import sys
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "QuanLyChuyenTien"
BASE_DIR = Path(__file__).resolve().parent.parent
# Khi đóng gói thành .exe, dữ liệu phải nằm cạnh file .exe (không nằm trong thư mục tạm của PyInstaller)
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else BASE_DIR
# SQLite: chỉ còn dùng đến khi chuyển xong sang PostgreSQL (Phase 3) và cho công cụ migration.
DB_PATH = Path(os.environ.get("CHUYEN_TIEN_DB", APP_DIR / "data" / "chuyen_tien.db"))


# ---------- PostgreSQL ----------
# Chỉ cho phép kết nối đến PostgreSQL trên chính máy này.
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class ConfigError(ValueError):
    """File cấu hình hoặc biến môi trường không hợp lệ."""


@dataclass(frozen=True)
class DbSettings:
    """Thông tin kết nối. Không chứa mật khẩu: mật khẩu nằm trong pgpass.conf (libpq tự đọc)."""
    host: str = "127.0.0.1"
    port: int = 5432
    dbname: str = "quan_ly_chuyen_tien"
    user: str = "qlct_app"
    embedded: bool = False   # True: PostgreSQL tích hợp do phần mềm tự bật/tắt (app/embedded_pg.py)


def config_dir(env=None):
    """Windows: %APPDATA%\\QuanLyChuyenTien. Linux: ~/.config/QuanLyChuyenTien."""
    env = os.environ if env is None else env
    if os.name == "nt":
        base = Path(env.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / APP_NAME


def config_path(env=None):
    return config_dir(env) / "config.ini"


def pgpass_path(env=None):
    """File mật khẩu mà libpq (psycopg, pg_dump, pg_restore) sẽ đọc."""
    env = os.environ if env is None else env
    if env.get("PGPASSFILE"):
        return Path(env["PGPASSFILE"])
    if os.name == "nt":
        return Path(env.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "postgresql" / "pgpass.conf"
    return Path.home() / ".pgpass"


# Biến môi trường ghi đè config.ini
ENV_KEYS = {"host": "QLCT_DB_HOST", "port": "QLCT_DB_PORT", "dbname": "QLCT_DB_NAME", "user": "QLCT_DB_USER"}


def _read_ini(path):
    parser = configparser.ConfigParser()
    if path.exists():
        try:
            parser.read(path, encoding="utf-8-sig")  # chấp nhận file có BOM (Notepad trên Windows)
        except configparser.Error as exc:
            raise ConfigError(f"File cấu hình {path} bị lỗi: {exc}") from None
    return parser


def _ini_or_env(section, key, env_key, path=None, env=None):
    env = os.environ if env is None else env
    if env.get(env_key):
        return env[env_key]
    parser = _read_ini(Path(path) if path else config_path(env))
    value = parser.get(section, key, fallback="").strip()
    return value or None


def pg_bin_dir(path=None, env=None):
    """Thư mục chứa pg_dump/pg_restore do người dùng chỉ định ([tools] pg_bin hoặc QLCT_PG_BIN), nếu có."""
    value = _ini_or_env("tools", "pg_bin", "QLCT_PG_BIN", path, env)
    return Path(value) if value else None


def backup_dir(path=None, env=None):
    """Thư mục chứa file backup: [backup] dir hoặc QLCT_BACKUP_DIR; mặc định <thư mục cấu hình>\\backups."""
    value = _ini_or_env("backup", "dir", "QLCT_BACKUP_DIR", path, env)
    return Path(value) if value else config_dir(env) / "backups"


def use_embedded(path=None, env=None):
    """Dùng PostgreSQL tích hợp (mặc định), trừ khi người dùng cấu hình PostgreSQL cài riêng:
    có mục [database] trong config.ini hoặc có biến môi trường QLCT_DB_*."""
    env = os.environ if env is None else env
    if any(env.get(key) for key in ENV_KEYS.values()):
        return False
    path = Path(path) if path else config_path(env)
    return not _read_ini(path).has_section("database")


def load_db_settings(path=None, env=None):
    """Đọc [database] trong config.ini (nếu có), rồi áp biến môi trường QLCT_DB_*."""
    env = os.environ if env is None else env
    path = Path(path) if path else config_path(env)
    values = {}
    if path.exists():
        parser = _read_ini(path)
        if parser.has_section("database"):
            section = parser["database"]
            if "password" in section:
                raise ConfigError(
                    f"Không ghi mật khẩu trong {path}. Hãy xóa dòng password và lưu mật khẩu "
                    f"trong {pgpass_path(env)}."
                )
            values = {k: section[k] for k in ENV_KEYS if k in section}
    for key, env_key in ENV_KEYS.items():
        if env.get(env_key):
            values[key] = env[env_key]

    settings = DbSettings()
    host = values.get("host", settings.host).strip()
    if host not in LOCAL_HOSTS:
        raise ConfigError(f"Chỉ được kết nối PostgreSQL trên máy này (127.0.0.1), không dùng {host!r}.")
    try:
        port = int(values.get("port", settings.port))
    except ValueError:
        raise ConfigError(f"Cổng PostgreSQL không hợp lệ: {values['port']!r}") from None
    if not 1 <= port <= 65535:
        raise ConfigError(f"Cổng PostgreSQL không hợp lệ: {port}")
    dbname = values.get("dbname", settings.dbname).strip()
    user = values.get("user", settings.user).strip()
    if not dbname or not user:
        raise ConfigError("Thiếu tên database hoặc tên user PostgreSQL trong cấu hình.")
    return DbSettings(host=host, port=port, dbname=dbname, user=user)

# Các mệnh giá tiền mặt đếm trong ngày (VND)
MENH_GIA = [500000, 200000, 100000, 50000, 20000, 10000, 5000, 2000, 1000]

# Loại đối tượng chuyển khoản. Loại quyết định giao dịch được tính vào nhóm nào
# khi tính "Tiền mặt phải nộp về" (giống logic trong file Excel gốc).
LOAI_NHAN_VIEN = "nhan_vien"    # chuyển khoản thường của nhân viên / khách
LOAI_VAT = "vat"                # chuyển khoản VAT cho công ty
LOAI_COC = "coc"                # khách cọc cho công ty (Trung Sơn - CN10)
LOAI_SAU_24H = "sau24h"         # ca khuya chuyển sau 24h (CaKhuya TS-CN10)

LOAI_LABEL = {
    LOAI_NHAN_VIEN: "Nhân viên",
    LOAI_VAT: "Chuyển khoản VAT",
    LOAI_COC: "Khách cọc",
    LOAI_SAU_24H: "Ca khuya sau 24h",
}

# Các mã đặc biệt có sẵn, khớp với sheet "NV CK" trong file Excel gốc
MA_DAC_BIET = [
    ("Chuyển VAT", LOAI_VAT, "Chuyển khoản VAT"),
    ("Trung Sơn - CN10", LOAI_COC, "Khách cọc"),
    ("CaKhuya TS-CN10", LOAI_SAU_24H, "Ca khuya sau 24h"),
]
