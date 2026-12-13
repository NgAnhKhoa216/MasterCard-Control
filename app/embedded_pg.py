"""PostgreSQL tích hợp: phần mềm tự mang PostgreSQL, không cần cài riêng.

- Lần mở đầu tiên: tạo dữ liệu (initdb), user qlct_app và database quan_ly_chuyen_tien, mật khẩu ngẫu nhiên.
- Mỗi lần mở: bật PostgreSQL; đóng phần mềm: tắt PostgreSQL (sau khi các thao tác dài đã xong).
- Chỉ nghe 127.0.0.1, trên cổng riêng (không phải 5432, để không đụng PostgreSQL khác trên máy).

Chương trình PostgreSQL: thư mục pgsql\\bin cạnh file .exe (bản phát hành); khi chạy từ mã nguồn thì
QLCT_PG_BINDIR hoặc PostgreSQL 17+ có sẵn trên máy.

Dữ liệu (KHÔNG nằm cạnh .exe: cập nhật phần mềm = thay thư mục chương trình, dữ liệu giữ nguyên):
    %LOCALAPPDATA%\\QuanLyChuyenTien\\  (Linux: ~/.local/share/QuanLyChuyenTien; đổi bằng QLCT_DATA_DIR)
        pgdata\\          dữ liệu PostgreSQL; pgdata\\qlct.conf: cổng và địa chỉ nghe
        pgpass.conf      mật khẩu ngẫu nhiên của superuser và user phần mềm (không bao giờ ghi vào nhật ký)
        server.lock      chỉ MỘT lần mở phần mềm được điều khiển PostgreSQL
        server.log       nhật ký lúc bật PostgreSQL; nhật ký trong lúc chạy ở pgdata\\log\\ (xoay vòng 7 ngày)

An toàn dữ liệu: initdb chỉ chạy khi CHƯA có pgdata, vào thư mục tạm rồi mới đổi tên thành pgdata
(lỗi giữa chừng không để lại pgdata dở dang). Không bao giờ xóa hay khởi tạo lại pgdata đã có.
"""
import glob
import os
from contextlib import contextmanager
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import psycopg
from psycopg import sql

from . import config

SUPERUSER = "postgres"
HOST = "127.0.0.1"
EXE = ".exe" if os.name == "nt" else ""
MIN_MAJOR = 17               # locale "builtin C.UTF-8" (lower() chuẩn Unicode cho tiếng Việt) có từ bản 17
TOOLS = ("initdb", "pg_ctl", "postgres", "pg_dump", "pg_restore")
TIMEOUT = 120                # giây cho mỗi lệnh initdb / pg_ctl
START_WAIT = 60              # giây pg_ctl chờ PostgreSQL sẵn sàng
AVOID_PORTS = {5432}         # cổng mặc định của PostgreSQL cài riêng
CONF_NAME = "qlct.conf"
INCLUDE_LINE = f"include_if_exists = '{CONF_NAME}'"


class EmbeddedError(Exception):
    """Không bật / tắt được PostgreSQL tích hợp. Thông báo tiếng Việt, không chứa mật khẩu."""


class AlreadyRunning(EmbeddedError):
    """Phần mềm đang mở ở một cửa sổ khác (đang giữ server.lock)."""


def data_root(env=None):
    env = os.environ if env is None else env
    if env.get("QLCT_DATA_DIR"):
        return Path(env["QLCT_DATA_DIR"])
    if os.name == "nt":
        base = Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / config.APP_NAME


def bundled_bindir():
    """pgsql\\bin cạnh file .exe (bản phát hành)."""
    return config.APP_DIR / "pgsql" / "bin"


def _version_key(path):
    try:
        return int(Path(path).parent.name)
    except ValueError:
        return -1


def find_bindir(env=None):
    """Thư mục bin có đủ initdb/pg_ctl/postgres/pg_dump/pg_restore; None nếu không có."""
    env = os.environ if env is None else env
    candidates = [bundled_bindir()]
    if env.get("QLCT_PG_BINDIR"):
        candidates.insert(0, Path(env["QLCT_PG_BINDIR"]))
    if not getattr(sys, "frozen", False):   # chạy từ mã nguồn: dùng PostgreSQL có sẵn trên máy
        pg_config = shutil.which("pg_config")
        if pg_config:
            out = subprocess.run([pg_config, "--bindir"], capture_output=True, text=True, **_no_window())
            if out.returncode == 0:
                candidates.append(Path(out.stdout.strip()))
        candidates += sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=_version_key, reverse=True)
        candidates += sorted(glob.glob(r"C:\Program Files\PostgreSQL\*\bin"), key=_version_key, reverse=True)
    for c in candidates:
        if all((Path(c) / f"{tool}{EXE}").is_file() for tool in TOOLS):
            return Path(c)
    return None


def _no_window():
    # Bản .exe không có console: không để cửa sổ đen nháy lên khi gọi initdb / pg_ctl
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name == "nt":   # không có cờ này Windows cho bind trùng cổng đang có chương trình nghe
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind((HOST, port))
            return True
        except OSError:
            return False


def new_port():
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((HOST, 0))
            port = s.getsockname()[1]
        if port not in AVOID_PORTS:
            return port


class _FileLock:
    """Khóa độc quyền một file; hệ điều hành tự mở khóa khi tiến trình kết thúc (kể cả bị tắt ngang)."""

    def __init__(self, path):
        self.path = Path(path)
        self._file = None

    def acquire(self):
        f = open(self.path, "a+b")   # handle không kế thừa sang tiến trình con (PEP 446): postgres không giữ khóa
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._file = f
        return True

    def release(self):
        if self._file is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            self._file.close()
            self._file = None


def _write_private(path, text):
    """Ghi file chỉ người dùng hiện tại đọc được (Linux: 0600, libpq bỏ qua pgpass nếu người khác đọc được).
    Ghi ra file tạm rồi đổi tên: không bao giờ để lại file ghi dở."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def read_pgpass(path):
    """{user: mật khẩu} từ pgpass.conf của PostgreSQL tích hợp."""
    result = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        parts = line.split(":")
        if len(parts) == 5 and not line.startswith("#"):
            result[parts[3]] = parts[4]
    return result


class EmbeddedServer:
    def __init__(self, bindir=None, root=None):
        self.bindir = Path(bindir) if bindir else find_bindir()
        self.root = Path(root) if root else data_root()
        self.data = self.root / "pgdata"
        self.pgpass = self.root / "pgpass.conf"
        self.log = self.root / "server.log"
        self.port = None
        self._lock = _FileLock(self.root / "server.lock")
        self._locked = False

    @property
    def settings(self):
        defaults = config.DbSettings()
        return config.DbSettings(host=HOST, port=self.port, dbname=defaults.dbname, user=defaults.user,
                                 embedded=True)

    # ---------- Bật / tắt ----------
    def start(self):
        """Bật PostgreSQL (tạo dữ liệu nếu là lần đầu). Lỗi -> EmbeddedError; đã bật được thì tắt lại trước khi báo."""
        if self.bindir is None:
            raise EmbeddedError("Không tìm thấy chương trình PostgreSQL đi kèm (thư mục pgsql\\bin cạnh file .exe). "
                                "Hãy giải nén lại đầy đủ bản phát hành.")
        self.root.mkdir(parents=True, exist_ok=True)
        if not self._lock.acquire():
            raise AlreadyRunning("Phần mềm đang mở ở một cửa sổ khác. Hãy dùng cửa sổ đó "
                                 "(xem trên thanh tác vụ), hoặc đóng nó rồi mở lại.")
        self._locked = True
        try:
            self._start()
        except BaseException:
            self.stop()
            raise
        return self

    def _start(self):
        if not self.data.exists():
            self._init_cluster()
        elif not self.pgpass.is_file():
            raise EmbeddedError(f"Có dữ liệu {self.data} nhưng thiếu file mật khẩu {self.pgpass}. "
                                "Phần mềm KHÔNG tạo lại dữ liệu. Khôi phục file pgpass.conf từ bản sao, "
                                "hoặc liên hệ người quản trị.")
        if self.running():
            # Lần trước phần mềm bị tắt ngang (mất điện, End task...): PostgreSQL vẫn chạy -> dùng tiếp
            self.port = self._running_port() or self._conf_port()
        else:
            self.port = self._conf_port()
            if self.port is None or not port_free(self.port):
                self.port = new_port()      # cổng cũ bị chương trình khác chiếm: đổi cổng
                self._write_conf(self.data, self.port)
            self._pg_ctl("start", "-l", str(self.log), "-t", str(START_WAIT))
        self._ensure_database()

    def stop(self):
        """Tắt PostgreSQL (chế độ fast: hủy phiên đang mở, transaction chưa commit được rollback) và nhả khóa."""
        try:
            if self._locked and self.data.exists() and self.running():
                self._pg_ctl("stop", "-m", "fast", "-t", str(START_WAIT))
        finally:
            self._lock.release()
            self._locked = False

    def running(self):
        """pg_ctl status: 0 = đang chạy, 3 = đã tắt (4 = không có thư mục dữ liệu)."""
        try:
            res = subprocess.run([str(self.bindir / f"pg_ctl{EXE}"), "-D", str(self.data), "status"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 timeout=TIMEOUT, **_no_window())
        except (OSError, subprocess.SubprocessError) as exc:
            raise EmbeddedError(f"Không chạy được pg_ctl: {exc}") from None
        if res.returncode not in (0, 3, 4):
            raise EmbeddedError(f"pg_ctl status lỗi (mã {res.returncode})")
        return res.returncode == 0

    # ---------- Tạo dữ liệu lần đầu ----------
    def _init_cluster(self):
        major = self._major()
        if major < MIN_MAJOR:
            raise EmbeddedError(f"Cần PostgreSQL {MIN_MAJOR} trở lên, chương trình đi kèm là bản {major}.")
        tmp = self.root / f"pgdata.tmp-{uuid.uuid4().hex[:8]}"
        pwfile = self.root / f"pw-{uuid.uuid4().hex[:8]}.tmp"
        passwords = {SUPERUSER: secrets.token_hex(24), config.DbSettings().user: secrets.token_hex(24)}
        try:
            _write_private(pwfile, passwords[SUPERUSER])
            self._run("initdb", "-D", str(tmp), "-U", SUPERUSER, f"--pwfile={pwfile}", "--auth=scram-sha-256",
                      "-E", "UTF8", "--locale=C", "--locale-provider=builtin", "--builtin-locale=C.UTF-8")
            with open(tmp / "postgresql.conf", "a", encoding="utf-8") as f:
                f.write(f"\n# Cấu hình của phần mềm QuanLyChuyenTien (cổng, địa chỉ nghe)\n{INCLUDE_LINE}\n")
            self._write_conf(tmp, new_port())
            _write_private(self.pgpass, "".join(f"{HOST}:*:*:{user}:{pw}\n" for user, pw in passwords.items()))
            tmp.rename(self.data)
        finally:
            pwfile.unlink(missing_ok=True)
            if tmp.exists():   # thư mục tạm của chính lần tạo này (chưa bao giờ là pgdata)
                shutil.rmtree(tmp, ignore_errors=True)

    @staticmethod
    def _write_conf(data_dir, port):
        _write_private(Path(data_dir) / CONF_NAME, (
            "# Do phần mềm QuanLyChuyenTien ghi; sửa tay sẽ bị ghi đè khi cần đổi cổng.\n"
            f"port = {port}\n"
            f"listen_addresses = '{HOST}'\n"
            "unix_socket_directories = ''\n"
            "logging_collector = on\n"
            "log_directory = 'log'\n"
            "log_filename = 'postgresql-%a.log'\n"
            "log_truncate_on_rotation = on\n"
            "log_rotation_age = 1d\n"
            "log_rotation_size = 0\n"))

    def _ensure_database(self):
        """Tạo user + database của phần mềm nếu chưa có (lần đầu, hoặc lần trước bị tắt ngang giữa chừng)."""
        settings = self.settings
        passwords = read_pgpass(self.pgpass)
        for user in (SUPERUSER, settings.user):
            if not passwords.get(user):
                raise EmbeddedError(f"File {self.pgpass} thiếu mật khẩu của user {user}.")
        app_password = passwords[settings.user]
        try:
            # Đưa thẳng mật khẩu: libpq ưu tiên biến PGPASSWORD của máy (nếu có) hơn passfile
            with psycopg.connect(host=HOST, port=self.port, user=SUPERUSER, dbname="postgres",
                                 password=passwords[SUPERUSER], connect_timeout=10, autocommit=True,
                                 application_name=config.APP_NAME) as conn:
                if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (settings.user,)).fetchone() is None:
                    conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}")
                                 .format(sql.Identifier(settings.user), sql.Literal(app_password)))
                if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s",
                                (settings.dbname,)).fetchone() is None:
                    conn.execute(sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8' LOCALE 'C' "
                                         "LOCALE_PROVIDER builtin BUILTIN_LOCALE 'C.UTF-8' TEMPLATE template0")
                                 .format(sql.Identifier(settings.dbname), sql.Identifier(settings.user)))
        except psycopg.Error as exc:
            raise EmbeddedError(f"Không chuẩn bị được database tích hợp: {str(exc).strip()}") from None

    # ---------- Tiện ích ----------
    def _conf_port(self):
        try:
            m = re.search(r"^port\s*=\s*(\d+)", (self.data / CONF_NAME).read_text(encoding="utf-8"), re.M)
        except OSError:
            return None
        return int(m.group(1)) if m else None

    def _running_port(self):
        """Cổng của PostgreSQL đang chạy: dòng 4 của postmaster.pid."""
        try:
            lines = (self.data / "postmaster.pid").read_text(encoding="utf-8", errors="replace").splitlines()
            return int(lines[3])
        except (OSError, IndexError, ValueError):
            return None

    def _major(self):
        out = self._run("initdb", "--version")
        m = re.search(r"\(PostgreSQL\)\s+(\d+)", out)
        if not m:
            raise EmbeddedError(f"Không đọc được phiên bản PostgreSQL: {out.strip()}")
        return int(m.group(1))

    def _pg_ctl(self, action, *args):
        self._run("pg_ctl", "-D", str(self.data), "-w", *args, action)

    def _run(self, tool, *args):
        """Chạy initdb / pg_ctl. Output ghi ra FILE tạm, không dùng pipe: postgres do `pg_ctl start` bật lên
        kế thừa stdout/stderr, nếu là pipe thì pipe không bao giờ đóng và lệnh treo mãi (Windows)."""
        cmd = [str(self.bindir / f"{tool}{EXE}"), *args]
        try:
            with tempfile.TemporaryFile() as out:
                res = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                     timeout=TIMEOUT, **_no_window())
                out.seek(0)
                text = out.read().decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise EmbeddedError(f"{tool} {args[-1]}: quá {TIMEOUT} giây.{self._log_tail()}") from None
        except OSError as exc:
            raise EmbeddedError(f"Không chạy được {tool}: {exc}") from None
        if res.returncode != 0:
            raise EmbeddedError(f"{tool} {args[-1]} lỗi (mã {res.returncode}): "
                                f"{text.strip()[-1500:]}{self._log_tail()}")
        return text

    def _log_tail(self):
        try:
            tail = self.log.read_text(encoding="utf-8", errors="replace").strip()[-1500:]
        except OSError:
            return ""
        return f"\nNhật ký PostgreSQL ({self.log}):\n{tail}" if tail else ""


ENV_KEYS = ("PGPASSFILE", "PGPASSWORD", "QLCT_PG_BIN")


def use_env(server):
    """psycopg và pg_dump/pg_restore (sao lưu) đọc mật khẩu từ pgpass.conf của PostgreSQL tích hợp, và dùng
    pg_dump/pg_restore đi kèm (cùng phiên bản với server) nếu người dùng chưa chỉ định [tools] pg_bin.
    PGPASSWORD của máy (nếu có) bị bỏ: libpq ưu tiên nó hơn pgpass.conf nên sẽ báo sai mật khẩu.
    Trả giá trị cũ của các biến để restore_env() đặt lại."""
    saved = {key: os.environ.get(key) for key in ENV_KEYS}
    os.environ.pop("PGPASSWORD", None)
    os.environ["PGPASSFILE"] = str(server.pgpass)
    if config.pg_bin_dir() is None:
        os.environ["QLCT_PG_BIN"] = str(server.bindir)
    return saved


def restore_env(saved):
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@contextmanager
def command_line_settings():
    """DbSettings cho công cụ dòng lệnh (python -m app.backup, python -m app.migrate_sqlite).

    PostgreSQL tích hợp: bật trong lúc chạy lệnh rồi tắt; phần mềm phải đang ĐÓNG (đang mở -> AlreadyRunning).
    PostgreSQL cài riêng (config.ini có [database]): đọc cấu hình như phần mềm, không bật/tắt gì.
    Ai dùng engine thì phải dispose() TRƯỚC khi ra khỏi khối with."""
    if not config.use_embedded():
        yield config.load_db_settings()
        return
    server = EmbeddedServer().start()
    saved = use_env(server)
    try:
        yield server.settings
    finally:
        restore_env(saved)
        server.stop()

