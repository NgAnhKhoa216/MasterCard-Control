"""PostgreSQL tạm thời cho kiểm thử.

Tạo một cluster riêng trong thư mục tạm bằng initdb/pg_ctl có sẵn trên máy, chỉ nghe ở
127.0.0.1 trên một cổng trống, rồi xóa khi xong. Không đụng đến PostgreSQL thật của máy
(service, database quan_ly_chuyen_tien) và không cần quyền sudo/admin.

Tìm thư mục bin theo thứ tự: biến QLCT_PG_BINDIR, `pg_config --bindir`,
/usr/lib/postgresql/<bản mới nhất>/bin, C:\\Program Files\\PostgreSQL\\<bản mới nhất>\\bin.
"""
import atexit
import glob
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import psycopg

# ---------- Tách môi trường test khỏi máy thật (chạy ngay khi import) ----------
# Biến libpq có thể đưa kết nối sang PostgreSQL thật (PGHOST/PGPORT/PGDATABASE...) hoặc dùng mật khẩu
# thật (PGPASSWORD, pgpass mặc định); biến QLCT_* có thể trỏ tới cấu hình / thư mục sao lưu thật.
LIBPQ_VARS = ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD", "PGPASSFILE",
              "PGSERVICE", "PGSERVICEFILE", "PGSSLMODE", "PGOPTIONS", "PGAPPNAME", "PGTARGETSESSIONATTRS")
# QLCT_PG_BINDIR: chọn bản PostgreSQL cho cluster tạm. QLCT_REQUIRE_PG=1 (CI): thiếu PostgreSQL thì LỖI, không skip.
KEEP_QLCT_VARS = ("QLCT_PG_BINDIR", "QLCT_REQUIRE_PG")
SANDBOX = Path(tempfile.mkdtemp(prefix="qlct-test-home-"))


def isolate_environment():
    """Mọi đường dẫn cấu hình / pgpass / sao lưu trỏ vào thư mục tạm; bỏ biến libpq và QLCT_* của máy."""
    for key in list(os.environ):
        if key in LIBPQ_VARS or (key.startswith("QLCT_") and key not in KEEP_QLCT_VARS):
            del os.environ[key]
    empty_pgpass = SANDBOX / "pgpass-trong"
    empty_pgpass.write_text("", encoding="utf-8")
    os.environ.update({
        "APPDATA": str(SANDBOX / "appdata"),          # Windows: config.ini, pgpass.conf, backups, logs
        "XDG_CONFIG_HOME": str(SANDBOX / "config"),   # Linux
        "LOCALAPPDATA": str(SANDBOX / "localappdata"),  # Windows: dữ liệu PostgreSQL tích hợp
        "XDG_DATA_HOME": str(SANDBOX / "data"),         # Linux
        "QLCT_BACKUP_DIR": str(SANDBOX / "backups"),
        "PGPASSFILE": str(empty_pgpass),              # module nào cần mật khẩu thì tự trỏ tới pgpass của nó
    })


isolate_environment()
atexit.register(lambda: remove_tree(SANDBOX))

SUPERUSER = "postgres"
SUPERUSER_PASSWORD = "qlct-test-superuser"
EXE = ".exe" if os.name == "nt" else ""
MIN_PG_VERSION = 17


def _version_key(path):
    try:
        return int(Path(path).parent.name)
    except ValueError:
        return -1


def find_bindir():
    candidates = []
    if os.environ.get("QLCT_PG_BINDIR"):
        candidates.append(os.environ["QLCT_PG_BINDIR"])
    pg_config = shutil.which("pg_config")
    if pg_config:
        out = subprocess.run([pg_config, "--bindir"], capture_output=True, text=True)
        if out.returncode == 0:
            candidates.append(out.stdout.strip())
    candidates += sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=_version_key, reverse=True)
    candidates += sorted(glob.glob(r"C:\Program Files\PostgreSQL\*\bin"), key=_version_key, reverse=True)
    for c in candidates:
        if (Path(c) / f"initdb{EXE}").exists() and (Path(c) / f"pg_ctl{EXE}").exists():
            return Path(c)
    return None


def remove_tree(path, attempts=10):
    """Xóa thư mục tạm; thử lại vài lần (tiến trình PostgreSQL vừa tắt có thể còn giữ file một lúc).
    Không xóa được thì IN CẢNH BÁO kèm đường dẫn thay vì im lặng bỏ qua."""
    path = Path(path)
    for _ in range(attempts):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return True
        time.sleep(0.2)
    print(f"CẢNH BÁO: không xóa được thư mục tạm {path}", file=sys.stderr)
    return False


def cluster_root():
    """Thư mục tạm cho cluster PostgreSQL.

    Windows + Python 3.13+: tempfile.mkdtemp gắn ACL chỉ cho SYSTEM, Administrators và chủ sở hữu
    (CVE-2024-4030). Chạy dưới tài khoản quản trị, initdb/postgres tự hạ xuống token bị giới hạn
    (Administrators chỉ còn "deny-only") nên không đọc được thư mục đó ("Permission denied").
    Trên Windows tạo thư mục thường (kế thừa quyền của thư mục TEMP của người dùng).
    """
    if os.name != "nt":
        return Path(tempfile.mkdtemp(prefix="qlct-pg-"))
    import uuid
    root = Path(tempfile.gettempdir()) / f"qlct-pg-{uuid.uuid4().hex[:12]}"
    root.mkdir()          # không truyền mode: không gắn ACL riêng
    return root


REAL_PG_PORT = 5432
TOOL_TIMEOUT = 180   # giây cho mỗi lệnh initdb/pg_ctl: treo thì báo lỗi, không chờ mãi


def free_port():
    """Cổng trống trên 127.0.0.1, không bao giờ là cổng mặc định của PostgreSQL thật."""
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port != REAL_PG_PORT:
            return port


class TempCluster:
    def __init__(self):
        self.bindir = find_bindir()
        if self.bindir is None:
            msg = "Không tìm thấy initdb/pg_ctl của PostgreSQL (đặt QLCT_PG_BINDIR)"
            if os.environ.get("QLCT_REQUIRE_PG") == "1":
                raise RuntimeError(msg + " — QLCT_REQUIRE_PG=1 nên không được bỏ qua test")
            raise unittest.SkipTest(msg)
        self.root = cluster_root()
        self.data = self.root / "data"
        self.log = self.root / "server.log"
        self.port = free_port()

    def _run(self, *args, timeout=TOOL_TIMEOUT):
        """Chạy initdb/pg_ctl; output ghi ra FILE tạm, không dùng pipe.

        Trên Windows, tiến trình postgres do `pg_ctl start` bật lên kế thừa handle stdout/stderr: nếu đó là
        pipe (capture_output=True) thì pipe không bao giờ đóng và Python chờ mãi (CI từng treo 40 phút).
        """
        with tempfile.TemporaryFile() as out:
            res = subprocess.run([str(self.bindir / (args[0] + EXE)), *args[1:]],
                                 stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=timeout)
            out.seek(0)
            res.stdout = out.read().decode(errors="replace")
        if res.returncode != 0:
            log = self.log.read_text(errors="replace") if self.log.exists() else ""
            raise RuntimeError(f"{args[0]} lỗi:\n{res.stdout}\n{log}")
        return res

    def major_version(self):
        out = self._run("initdb", "--version").stdout  # "initdb (PostgreSQL) 18.7 (Ubuntu ...)"
        return int(re.search(r"\(PostgreSQL\)\s+(\d+)", out).group(1))

    def start(self):
        """Tạo và bật cluster. Lỗi giữa chừng (initdb/pg_ctl hỏng, không mở được cổng...) thì xóa thư mục
        tạm trước khi báo lỗi: atexit chỉ được đăng ký khi bật thành công."""
        try:
            return self._start()
        except BaseException:
            self.stop()
            raise

    def _start(self):
        # Locale "builtin C.UTF-8" (lower() chuẩn Unicode cho tiếng Việt) có từ PostgreSQL 17.
        # Ứng dụng cũng yêu cầu PostgreSQL 17+ (xem scripts/setup_database.ps1).
        version = self.major_version()
        if version < MIN_PG_VERSION:
            raise RuntimeError(f"Cần PostgreSQL {MIN_PG_VERSION}+ để chạy test, đang có {version} "
                               f"({self.bindir}). Đặt QLCT_PG_BINDIR tới bản mới hơn.")
        pwfile = self.root / "pw"
        pwfile.write_text(SUPERUSER_PASSWORD)
        self._run("initdb", "-D", str(self.data), "-U", SUPERUSER, f"--pwfile={pwfile}",
                  "--auth=scram-sha-256", "-E", "UTF8",
                  "--locale-provider=builtin", "--builtin-locale=C.UTF-8")
        pwfile.unlink()
        self._pg_ctl("start")
        atexit.register(self.stop)
        return self

    def _pg_ctl(self, action):
        # Giá trị rỗng KHÔNG dùng nháy: trên Windows pg_ctl chạy qua cmd, cmd giữ nguyên '' -> thư mục tên "''"
        opts = f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories="
        self._run("pg_ctl", "-D", str(self.data), "-l", str(self.log), "-o", opts, "-w", action)

    def restart(self):
        self._pg_ctl("restart")

    def halt(self, mode="fast"):
        """Tắt server, GIỮ dữ liệu (giả lập dịch vụ PostgreSQL bị dừng). mode="immediate": như mất điện."""
        self._run("pg_ctl", "-D", str(self.data), "-m", mode, "-w", "stop")

    def is_running(self):
        """pg_ctl status: mã 0 = đang chạy, 3 = đã tắt; mã khác là lỗi thật."""
        res = subprocess.run([str(self.bindir / f"pg_ctl{EXE}"), "-D", str(self.data), "status"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             timeout=TOOL_TIMEOUT)
        if res.returncode not in (0, 3):
            raise RuntimeError(f"pg_ctl status lỗi (mã {res.returncode})")
        return res.returncode == 0

    def resume(self):
        """Bật lại server sau halt()."""
        self._pg_ctl("start")

    def stop(self):
        if self.data.exists():
            subprocess.run([str(self.bindir / f"pg_ctl{EXE}"), "-D", str(self.data), "-m", "fast", "-w", "stop"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=TOOL_TIMEOUT)
        remove_tree(self.root)

    def admin(self, sql, dbname="postgres"):
        """Chạy lệnh quản trị (CREATE ROLE/DATABASE...) bằng superuser của cluster tạm."""
        with psycopg.connect(host="127.0.0.1", port=self.port, user=SUPERUSER,
                             password=SUPERUSER_PASSWORD, dbname=dbname, autocommit=True) as conn:
            conn.execute(sql)

    def write_pgpass(self, user, password, path):
        path = Path(path)
        path.write_text(f"127.0.0.1:{self.port}:*:{user}:{password}\n", encoding="utf-8")
        if os.name != "nt":
            path.chmod(0o600)  # libpq bỏ qua pgpass nếu người khác đọc được
        return path
