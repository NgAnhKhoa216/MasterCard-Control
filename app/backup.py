"""Sao lưu và khôi phục database bằng pg_dump / pg_restore.

- Backup: `pg_dump -Fc` (một file .dump) + file .json bên cạnh ghi số dòng, tổng tiền, sha256.
  Số liệu trong .json và nội dung file dump lấy từ CÙNG một snapshot (pg_export_snapshot),
  nên khôi phục xong có thể đối chiếu chính xác. Ghi ra file tạm, kiểm tra bằng `pg_restore --list`
  rồi mới đổi tên thành file chính thức.
- Restore: kiểm tra file + .json -> TỰ BACKUP database hiện tại -> `pg_restore --single-transaction`
  -> xác định kết quả bằng BẰNG CHỨNG trong database (OID 7 bảng trước/sau, số dòng/tổng tiền):
  COMPLETED (đã khôi phục, khớp), ROLLED_BACK (chắc chắn không đổi), UNKNOWN (cần kiểm tra tay).
- Không bao giờ tự xóa file backup.
- pg_dump/pg_restore đọc mật khẩu từ pgpass.conf như app; chạy với -w (không bao giờ hỏi mật khẩu).

Dòng lệnh (dùng được cả khi app không mở):
    python -m app.backup list
    python -m app.backup create
    python -m app.backup verify <file.dump> [--allow-no-metadata]
    python -m app.backup restore <file.dump> [--confirm] [--allow-no-metadata]
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from . import config, database, schema

DATA_TABLES = ("staff", "transfers", "mastercard_days", "daily_close", "cash_counts", "advances")
REQUIRED_IN_DUMP = DATA_TABLES + ("alembic_version",)
MONEY = {
    "transfers": ("so_tien",), "advances": ("so_tien",), "daily_close": ("doanh_thu",),
    "mastercard_days": ("tong", "phi_phuc_vu"),
}
NAME_RE = re.compile(r"[A-Za-z0-9_.-]+\.dump")
RUN_TIMEOUT = 900          # giây
RESTORE_LOCK_WAIT = 10.0   # giây pg_restore được chờ khóa bảng (app/chương trình khác đang dùng) trước khi hủy
SESSION_GONE_WAIT = 10.0   # giây chờ phiên pg_restore trên server kết thúc (mỗi lượt)
STOP_WAIT = 5.0            # giây chờ pg_restore thoát sau terminate() trước khi kill()
POLL = 0.3

META_FORMAT = 1
TOTAL_KEYS = tuple(f"{t}.{c}" for t, cols in MONEY.items() for c in cols)
SHA256_RE = re.compile(r"[0-9a-f]{64}")


class BackupError(Exception):
    """Sao lưu / khôi phục không thành công. Thông báo tiếng Việt, không chứa mật khẩu."""
    outcome = None


# Kết quả khôi phục
COMPLETED = "completed"      # đã khôi phục (bằng chứng: OID mới ở cả 7 bảng; nội dung khớp .json nếu có)
ROLLED_BACK = "rolled_back"  # chắc chắn không đổi (pg_restore không chạy, hoặc OID 7 bảng y như trước)
UNKNOWN = "unknown"          # không đủ bằng chứng: cần kiểm tra tay


class RestoreRolledBack(BackupError):
    """Khôi phục không thành công; database KHÔNG thay đổi (đã có bằng chứng)."""
    outcome = ROLLED_BACK


class RestoreOutcomeUnknown(BackupError):
    """Không xác định được database có bị thay đổi hay không: cần kiểm tra."""
    outcome = UNKNOWN


@dataclass
class BackupInfo:
    path: Path
    format: int = 0
    created: str = ""
    reason: str = ""
    dbname: str = ""
    schema: str = ""
    size: int = 0
    sha256: str = ""
    counts: dict = field(default_factory=dict)
    totals: dict = field(default_factory=dict)
    has_metadata: bool = False   # có file .json hợp lệ (không ghi vào .json)

    @property
    def name(self):
        return self.path.name

    def to_json(self):
        d = asdict(self)
        d["path"] = str(self.path)
        d["name"] = self.name
        return d

    def meta(self):
        """Nội dung file .json."""
        return {k: v for k, v in asdict(self).items() if k not in ("path", "has_metadata")}


# ---------- Tìm pg_dump / pg_restore ----------
def _exe(name):
    return name + ".exe" if os.name == "nt" else name


def _windows_candidates():
    dirs = []
    try:
        import winreg  # chỉ có trên Windows
        root = r"SOFTWARE\PostgreSQL\Installations"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                with winreg.OpenKey(key, winreg.EnumKey(key, i)) as sub:
                    base, _ = winreg.QueryValueEx(sub, "Base Directory")
                    dirs.append(Path(base) / "bin")
    except OSError:
        pass
    for env_key in ("ProgramFiles", "ProgramW6432"):
        if os.environ.get(env_key):
            dirs += (Path(os.environ[env_key]) / "PostgreSQL").glob("*/bin")
    return dirs


def tool_major(path):
    try:
        out = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=30,
                             **_no_window()).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\(PostgreSQL\)\s+(\d+)", out)
    return int(m.group(1)) if m else None


def server_major(engine):
    with engine.connect() as conn:
        return int(conn.execute(text("SHOW server_version_num")).scalar_one()) // 10000


def find_tools(engine):
    """Trả {'pg_dump': path, 'pg_restore': path} với phiên bản >= server (yêu cầu của pg_dump)."""
    need = server_major(engine)
    configured = config.pg_bin_dir()
    dirs = [configured] if configured else []
    if os.name == "nt":
        dirs += sorted(_windows_candidates(), key=lambda d: tool_major(d / _exe("pg_dump")) or 0, reverse=True)
    which = shutil.which("pg_dump")
    if which:
        dirs.append(Path(which).parent)
    seen = []
    for d in dirs:
        dump, restore = d / _exe("pg_dump"), d / _exe("pg_restore")
        if not (dump.is_file() and restore.is_file()):
            continue
        major = tool_major(dump)
        seen.append(f"{d} (bản {major})")
        if major is not None and major >= need:
            return {"pg_dump": dump, "pg_restore": restore}
    hint = f" Đã thấy: {', '.join(seen)}." if seen else ""
    raise BackupError(
        f"Không tìm thấy pg_dump/pg_restore bản {need} trở lên (cùng bản với PostgreSQL đang chạy).{hint} "
        f"Ghi đường dẫn thư mục bin của PostgreSQL vào {config.config_path()} mục [tools] pg_bin."
    )


# ---------- Chạy lệnh ----------
def _no_window():
    # Bản .exe không có cửa sổ console: tránh nháy cửa sổ đen khi gọi pg_dump trên Windows
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _conn_args(settings):
    return ["-h", settings.host, "-p", str(settings.port), "-U", settings.user, "-w"]


def _env(extra=None):
    env = dict(os.environ)
    env.pop("PGPASSWORD", None)  # mật khẩu chỉ lấy từ pgpass.conf
    env.update(extra or {})
    return env


def _run(args, what, extra_env=None):
    env = _env(extra_env)
    try:
        proc = subprocess.run([str(a) for a in args], capture_output=True, text=True, env=env,
                              timeout=RUN_TIMEOUT, encoding="utf-8", errors="replace", **_no_window())
    except subprocess.TimeoutExpired:
        raise BackupError(f"{what}: quá thời gian chờ ({RUN_TIMEOUT} giây).") from None
    except OSError as exc:
        raise BackupError(f"{what}: không chạy được {args[0]}: {exc}") from None
    if proc.returncode != 0:
        raise BackupError(f"{what} thất bại: {proc.stderr.strip()[-1500:]}")
    return proc.stdout


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------- Số liệu để đối chiếu ----------
def snapshot_stats(conn):
    """Số dòng và tổng tiền từng bảng (chỉ các bảng đang có)."""
    counts, totals = {}, {}
    for table in DATA_TABLES:
        if conn.execute(text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}).scalar() is None:
            continue
        counts[table] = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
        for col in MONEY.get(table, ()):
            totals[f"{table}.{col}"] = conn.execute(
                text(f"SELECT COALESCE(SUM({col}), 0)::bigint FROM {table}")).scalar_one()
    rev = None
    if conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar() is not None:
        rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    return counts, totals, rev or ""


# ---------- Sao lưu ----------
def _meta_path(path):
    return Path(path).with_suffix(".json")


def _load_meta(path):
    """('missing', None) | ('malformed', lý do) | ('ok', dict)."""
    mp = _meta_path(path)
    if not mp.exists():
        return "missing", None
    try:
        meta = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return "malformed", f"không đọc được {mp.name}: {exc}"
    if not isinstance(meta, dict):
        return "malformed", f"{mp.name} không phải một đối tượng JSON"
    return "ok", meta


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _meta_problems(meta):
    """Kiểm tra cấu trúc .json (không đọc file .dump). Trả danh sách lỗi."""
    p = []
    if meta.get("format") != META_FORMAT or not _is_int(meta.get("format")):
        p.append(f"format phải là {META_FORMAT} (đang là {meta.get('format')!r})")
    if not isinstance(meta.get("sha256"), str) or not SHA256_RE.fullmatch(meta["sha256"]):
        p.append("sha256 thiếu hoặc sai dạng")
    if not _is_int(meta.get("size")) or meta["size"] < 0:
        p.append("size thiếu hoặc không phải số nguyên")
    if not isinstance(meta.get("schema"), str) or not meta["schema"]:
        p.append("schema thiếu")
    counts = meta.get("counts")
    if not isinstance(counts, dict) or set(counts) != set(DATA_TABLES):
        p.append(f"counts phải có đúng các bảng {', '.join(DATA_TABLES)}")
    elif not all(_is_int(v) and v >= 0 for v in counts.values()):
        p.append("counts phải là số nguyên không âm")
    totals = meta.get("totals")
    if not isinstance(totals, dict) or set(totals) != set(TOTAL_KEYS):
        p.append(f"totals phải có đúng các mục {', '.join(TOTAL_KEYS)}")
    elif not all(_is_int(v) for v in totals.values()):
        p.append("totals phải là số nguyên")
    for k in ("created", "reason", "dbname"):
        if k in meta and not isinstance(meta[k], str):
            p.append(f"{k} phải là chữ")
    return p


def _reserve(directory, reason):
    """Giữ chỗ một tên backup CHƯA AI DÙNG, an toàn khi nhiều lần backup chạy cùng lúc.

    Tên vẫn là qlct_<thời gian>_<lý do>[_n].dump. Giữ chỗ bằng cách tạo file .json của tên đó với
    O_CREAT|O_EXCL (nguyên tử: hai lần backup không thể cùng tạo được một file). File .json này thuộc về
    lần backup đã tạo nó; lần khác thấy đã có thì chuyển sang tên kế tiếp. Không bao giờ dùng lại tên
    đang có .dump hoặc .json. Trả (đường dẫn .dump, đường dẫn .json đã giữ chỗ)."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    reason = re.sub(r"[^A-Za-z0-9_-]", "_", reason) or "backup"
    for i in range(1000):
        path = directory / (f"qlct_{stamp}_{reason}" + (f"_{i}" if i else "") + ".dump")
        if path.exists():  # .dump lẻ (ví dụ .json đã bị xóa tay): không đụng tới
            continue
        meta = _meta_path(path)
        try:
            fd = os.open(meta, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        except OSError as exc:
            raise BackupError(f"Không tạo được file trong thư mục backup {directory}: {exc}") from None
        os.close(fd)
        if path.exists():  # có .dump xuất hiện cùng lúc từ bên ngoài: trả lại chỗ, thử tên khác
            meta.unlink(missing_ok=True)
            continue
        return path, meta
    raise BackupError("Không tạo được tên file backup mới.")


def _publish_no_clobber(src, dst):
    """Đổi tên src -> dst, KHÔNG BAO GIỜ ghi đè dst đã có (FileExistsError)."""
    if os.name == "nt":
        os.rename(src, dst)          # Windows: tự báo lỗi nếu dst đã có
    else:
        os.link(src, dst)            # POSIX: link báo lỗi nếu dst đã có (rename thì ghi đè im lặng)
        try:
            os.unlink(src)
        except OSError:              # dst đã công bố xong; file tạm còn lại vô hại (không được liệt kê)
            pass


def create_backup(engine, settings, reason="thu_cong", directory=None, tools=None):
    directory = Path(directory) if directory else config.backup_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"Không tạo được thư mục backup {directory}: {exc}") from None
    tools = tools or find_tools(engine)
    final, meta_final = _reserve(directory, reason)
    token = uuid.uuid4().hex[:12]  # file tạm riêng của lần backup này
    partial = final.with_name(f"{final.name}.{token}.partial")
    meta_tmp = meta_final.with_name(f"{meta_final.name}.{token}.partial")
    published = False
    try:
        # Giữ transaction mở trong lúc pg_dump chạy: pg_dump và số liệu đối chiếu cùng một snapshot
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn, conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            snap = conn.execute(text("SELECT pg_export_snapshot()")).scalar_one()
            counts, totals, rev = snapshot_stats(conn)
            _run([tools["pg_dump"], "-Fc", *_conn_args(settings), "-d", settings.dbname,
                  "--snapshot", snap, "-f", partial], "Sao lưu (pg_dump)")
        _check_dump(partial, tools)
        info = BackupInfo(path=final, format=META_FORMAT, created=datetime.now().isoformat(timespec="seconds"),
                          reason=reason, dbname=settings.dbname, schema=rev, size=partial.stat().st_size,
                          sha256=sha256(partial), counts=counts, totals=totals, has_metadata=True)
        # Thứ tự: .json (đã giữ chỗ) được điền trước, .dump xuất hiện sau cùng.
        try:
            meta_tmp.write_text(json.dumps(info.meta(), ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(meta_tmp, meta_final)   # chỉ thay file giữ chỗ của chính lần này
            _publish_no_clobber(partial, final)
        except OSError as exc:
            raise BackupError(f"Không ghi được file backup vào {directory}: {exc}") from None
        published = True
        return info
    finally:
        if not published:
            # Chỉ xóa file CỦA CHÍNH lần backup này: 2 file tạm mang mã riêng và .json đã giữ chỗ bằng
            # O_EXCL (không lần nào khác có thể giữ cùng tên). Không bao giờ xóa .dump.
            for f in (partial, meta_tmp, meta_final):
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass


def _check_dump(path, tools):
    listing = _run([tools["pg_restore"], "--list", path], "Kiểm tra file backup (pg_restore --list)")
    missing = [t for t in REQUIRED_IN_DUMP
               if not re.search(rf"^\d+;.*\bTABLE DATA public {re.escape(t)}\b", listing, re.M)]
    if missing:
        raise BackupError("File backup không phải của phần mềm này hoặc bị thiếu bảng: " + ", ".join(missing))


def verify_backup(path, tools, allow_no_metadata=False):
    """Kiểm tra file .dump + .json. Mặc định BẮT BUỘC có .json hợp lệ (đủ trường, đúng size và sha256).
    allow_no_metadata=True (chỉ dòng lệnh, ngoại lệ): chấp nhận file KHÔNG có .json; .json hỏng thì vẫn từ chối."""
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"Không thấy file backup: {path}")
    status, meta = _load_meta(path)
    if status == "malformed":
        raise BackupError(f"File thông tin của backup bị hỏng ({meta}). Không dùng được file này.")
    if status == "missing":
        if not allow_no_metadata:
            raise BackupError(f"Thiếu file {_meta_path(path).name} đi kèm {path.name}: không kiểm tra được "
                              "file backup nên không dùng. (Chỉ dòng lệnh: --allow-no-metadata)")
        _check_dump(path, tools)
        return BackupInfo(path=path, size=path.stat().st_size)
    problems = _meta_problems(meta)
    if problems:
        raise BackupError(f"File thông tin {_meta_path(path).name} không hợp lệ: " + "; ".join(problems))
    if path.stat().st_size != meta["size"]:
        raise BackupError(f"File backup {path.name} đã bị thay đổi hoặc hỏng (sai kích thước).")
    if sha256(path) != meta["sha256"]:
        raise BackupError(f"File backup {path.name} đã bị thay đổi hoặc hỏng (sai sha256).")
    _check_dump(path, tools)
    return _info(path, meta)


def _info(path, meta):
    fields = {k: v for k, v in (meta or {}).items()
              if k in BackupInfo.__dataclass_fields__ and k not in ("path", "has_metadata")}
    fields["size"] = path.stat().st_size
    return BackupInfo(path=path, has_metadata=bool(meta), **fields)


def list_backups(directory=None):
    directory = Path(directory) if directory else config.backup_dir()
    if not directory.is_dir():
        return []
    files = sorted(directory.glob("*.dump"), key=lambda p: p.stat().st_mtime, reverse=True)
    items = []
    for p in files:
        status, meta = _load_meta(p)
        ok = status == "ok" and not _meta_problems(meta)  # kiểm tra cấu trúc; sha256 kiểm tra khi khôi phục
        items.append(_info(p, meta if ok else None))
    return items


def resolve_name(name, directory=None):
    """Tên file do giao diện gửi lên -> đường dẫn trong thư mục backup (chặn ../ và đường dẫn khác)."""
    directory = Path(directory) if directory else config.backup_dir()
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise BackupError("Tên file backup không hợp lệ.")
    path = directory / name
    if not path.is_file():
        raise BackupError(f"Không thấy file backup {name} trong {directory}.")
    return path


# ---------- Khôi phục ----------
def _short(exc):
    return f"{type(exc).__name__}: {str(exc).strip().splitlines()[0] if str(exc).strip() else ''}"[:300]


def _close_quietly(conn):
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001  kết nối đã hỏng: không còn gì để đóng
            pass


def _table_oids(conn):
    """OID của 7 bảng (6 bảng dữ liệu + alembic_version) trong schema public. Bảng chưa có: không có khóa.
    `pg_restore --clean` xóa rồi tạo lại mọi bảng có trong dump -> commit thì CẢ 7 OID đổi, rollback thì
    không OID nào đổi."""
    rows = conn.execute(
        text("SELECT c.relname, c.oid::bigint FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
             "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname = ANY(:names)"),
        {"names": list(REQUIRED_IN_DUMP)},
    ).all()
    return {name: oid for name, oid in rows}


def _session_pids(conn, appname):
    pids = [r[0] for r in conn.execute(
        text("SELECT pid FROM pg_stat_activity WHERE application_name = :a"), {"a": appname})]
    conn.rollback()
    return pids


def _lock_waiter_pid(conn, appname):
    pid = conn.execute(text("SELECT pid FROM pg_stat_activity WHERE application_name = :a "
                            "AND wait_event_type = 'Lock'"), {"a": appname}).scalar()
    conn.rollback()  # không giữ snapshot/transaction trong lúc canh
    return pid


def _ensure_session_gone(conn, appname):
    """Chờ phiên pg_restore trên server kết thúc; quá hạn thì pg_terminate_backend rồi chờ thêm.
    True = chắc chắn đã hết phiên; False = không xác nhận được."""
    deadline, terminated = time.monotonic() + SESSION_GONE_WAIT, False
    while True:
        pids = _session_pids(conn, appname)
        if not pids:
            return True
        if time.monotonic() > deadline:
            if terminated:
                return False
            for pid in pids:
                conn.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
            conn.rollback()
            terminated, deadline = True, time.monotonic() + SESSION_GONE_WAIT
        time.sleep(0.2)


def _stop_process(proc):
    """Dừng (terminate -> kill) và LUÔN thu hồi tiến trình con. Trả stderr còn lại."""
    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=STOP_WAIT)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
    if proc.stderr is None or proc.stderr.closed:  # communicate() đã đọc xong trước đó
        proc.wait()
        return ""
    try:
        _out, err = proc.communicate(timeout=STOP_WAIT)  # đọc hết ống dẫn + thu hồi
    except subprocess.TimeoutExpired:
        proc.kill()
        _out, err = proc.communicate()
    return err or ""


@dataclass
class _Run:
    outcome: str
    reason: str = ""          # vì sao không COMPLETED / vì sao UNKNOWN
    stderr: str = ""
    cancelled: bool = False   # đã hủy vì chờ khóa quá lâu
    problem: str = ""         # lỗi xảy ra trong lúc chạy/canh (nếu có)
    interrupt: BaseException = None
    content_verified: bool = False
    started: bool = False     # pg_restore đã được khởi chạy


def _assess(engine, watch, appname, before, expected):
    """Kết quả dựa trên bằng chứng trong database, không dựa trên việc có lỗi hay không."""
    last = None
    for conn_factory in (lambda: watch, engine.connect):
        conn = None
        try:
            conn = conn_factory()
            if conn is None:
                continue
            conn.rollback()  # kết nối canh có thể đang ở transaction lỗi
            if not _ensure_session_gone(conn, appname):
                return UNKNOWN, "phiên pg_restore trên server chưa kết thúc (không dừng được)", False
            after = _table_oids(conn)
            stats = snapshot_stats(conn)[:2]
            conn.rollback()
            break
        except Exception as exc:  # noqa: BLE001  thử kết nối khác; hết cách thì UNKNOWN
            last = exc
            if conn is not watch:
                _close_quietly(conn)
            continue
        finally:
            if conn is not None and conn is not watch:
                _close_quietly(conn)
    else:
        return UNKNOWN, f"không kiểm tra được database sau khi chạy pg_restore ({_short(last)})", False
    names = REQUIRED_IN_DUMP
    unchanged = [n for n in names if after.get(n) == before.get(n)]           # cùng OID, hoặc cùng chưa có
    replaced = [n for n in names if after.get(n) is not None and after.get(n) != before.get(n)]
    if len(unchanged) == len(names):
        return ROLLED_BACK, "", False
    if len(replaced) != len(names):
        return UNKNOWN, (f"chỉ một phần bảng bị thay ({', '.join(replaced) or 'không bảng nào'} mới; "
                         f"{', '.join(n for n in names if n not in replaced)} không)"), False
    if expected is None:
        return COMPLETED, "", False
    if stats != expected:
        return UNKNOWN, (f"database ĐÃ thay đổi nhưng số liệu không khớp file backup "
                         f"(backup: {expected[0]}, hiện tại: {stats[0]})"), False
    return COMPLETED, "", True


def _run_restore(engine, args, expected):
    """Chạy pg_restore và xác định kết quả. Ngoại lệ KeyboardInterrupt/SystemExit được trả về trong
    _Run.interrupt (người gọi raise lại SAU khi đã dọn tiến trình và đánh giá kết quả)."""
    appname = f"qlct_restore_{os.getpid()}_{time.monotonic_ns()}"
    watch = None
    try:  # 1. Kết nối canh + OID trước khi chạy. Lỗi ở đây: pg_restore CHƯA chạy.
        watch = engine.connect()
        before = _table_oids(watch)
        watch.rollback()
    except Exception as exc:  # noqa: BLE001
        _close_quietly(watch)
        return _Run(ROLLED_BACK, f"không mở được kết nối theo dõi nên chưa chạy pg_restore ({_short(exc)})")
    try:
        proc = subprocess.Popen([str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                env=_env({"PGAPPNAME": appname}), **_no_window())
    except OSError as exc:
        _close_quietly(watch)
        return _Run(ROLLED_BACK, f"không chạy được {args[0]} ({exc})")

    run = _Run(UNKNOWN, started=True)
    stderr = ""
    try:  # 2. Canh: chờ khóa quá lâu thì hủy câu lệnh của pg_restore (file dump tự đặt lock_timeout = 0)
        started, waiting_since = time.monotonic(), None
        while True:
            try:
                _out, stderr = proc.communicate(timeout=POLL)
                break
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() - started > RUN_TIMEOUT:
                run.problem = f"quá thời gian chờ ({RUN_TIMEOUT} giây)"
                break
            pid = _lock_waiter_pid(watch, appname)
            if pid is None:
                waiting_since = None
            elif waiting_since is None:
                waiting_since = time.monotonic()
            elif not run.cancelled and time.monotonic() - waiting_since > RESTORE_LOCK_WAIT:
                watch.execute(text("SELECT pg_cancel_backend(:p)"), {"p": pid})
                watch.rollback()
                run.cancelled = True
    except BaseException as exc:  # noqa: BLE001  mọi lỗi (kể cả Ctrl+C): dọn tiến trình, đánh giá, rồi mới báo
        run.problem = _short(exc)
        if not isinstance(exc, Exception):
            run.interrupt = exc
    finally:
        stderr = (stderr or "") + _stop_process(proc)  # 3. Luôn dừng + thu hồi tiến trình con
    run.stderr = stderr.strip()
    try:  # 4. Bằng chứng
        run.outcome, run.reason, run.content_verified = _assess(engine, watch, appname, before, expected)
    except BaseException as exc:  # noqa: BLE001
        run.outcome, run.reason = UNKNOWN, f"lỗi khi kiểm tra kết quả ({_short(exc)})"
        if not isinstance(exc, Exception) and run.interrupt is None:
            run.interrupt = exc
    finally:
        _close_quietly(watch)
    return run


@dataclass
class RestoreResult:
    restored: BackupInfo
    safety_backup: BackupInfo
    schema_state: str
    outcome: str = COMPLETED
    content_verified: bool = False   # False khi khôi phục file không có .json (--allow-no-metadata)


def restore_backup(engine, settings, path, confirm=False, directory=None, tools=None, allow_no_metadata=False):
    """Khôi phục `path` vào database đang dùng. confirm=False: chỉ kiểm tra file, không làm gì.
    Thành công: RestoreResult (outcome COMPLETED). Không thành công: RestoreRolledBack (chắc chắn không đổi)
    hoặc RestoreOutcomeUnknown (cần kiểm tra tay). Ctrl+C: dọn tiến trình, đánh giá, rồi raise lại."""
    tools = tools or find_tools(engine)
    info = verify_backup(path, tools, allow_no_metadata=allow_no_metadata)
    if not confirm:
        return info
    # 1. Luôn backup database hiện tại trước: khôi phục nhầm vẫn quay lại được
    try:
        safety = create_backup(engine, settings, "truoc_khoi_phuc", directory, tools)
    except BackupError as exc:
        raise RestoreRolledBack(
            f"Không backup được database hiện tại nên CHƯA khôi phục (dữ liệu không đổi): {exc}") from None
    engine.dispose()  # trả các kết nối của app để pg_restore xóa/tạo lại bảng được
    expected = (info.counts, info.totals) if info.has_metadata else None
    # 2. Một transaction (--single-transaction); kết quả xác định bằng bằng chứng (_assess)
    run = _run_restore(engine, [tools["pg_restore"], *_conn_args(settings), "-d", settings.dbname, "--clean",
                                "--if-exists", "--no-owner", "--no-privileges", "--single-transaction",
                                "--exit-on-error", info.path], expected)
    if run.outcome == COMPLETED:
        try:
            state = schema.schema_state(engine).code
        except Exception:  # noqa: BLE001  đã khôi phục xong; trạng thái schema sẽ được kiểm tra lại khi dùng
            state = UNKNOWN
        result = RestoreResult(restored=info, safety_backup=safety, outcome=COMPLETED, schema_state=state,
                               content_verified=run.content_verified)
        if run.interrupt is not None:
            run.interrupt.add_note(f"Khôi phục ĐÃ hoàn tất trước khi bị ngắt (từ {info.name}).")
            raise run.interrupt
        return result
    if run.outcome == ROLLED_BACK:
        if run.cancelled:
            why = ("bị hủy vì database đang được dùng (app hoặc chương trình khác đang mở dữ liệu). "
                   "Đóng các chương trình đó rồi thử lại")
        else:
            why = run.reason or run.problem or f"pg_restore lỗi: {run.stderr[-1500:]}"
        evidence = "các bảng vẫn là bảng cũ" if run.started else "pg_restore chưa được chạy"
        err = RestoreRolledBack(f"Khôi phục không thành công: {why}.\nDatabase KHÔNG thay đổi (đã kiểm tra: "
                                f"{evidence}). Backup trước khi khôi phục: {safety.name}")
    else:
        detail = f" Lỗi trong lúc chạy: {run.problem}." if run.problem else ""
        tail = f" pg_restore: {run.stderr[-800:]}" if run.stderr else ""
        err = RestoreOutcomeUnknown(
            f"KHÔNG xác định được kết quả khôi phục: {run.reason}.{detail}{tail}\nCần kiểm tra dữ liệu. "
            f"Nếu sai, khôi phục lại bản {safety.name} (backup ngay trước khi khôi phục).")
    if run.interrupt is not None:
        run.interrupt.add_note(str(err))
        raise run.interrupt
    raise err


# ---------- Dòng lệnh ----------
NO_META_WARNING = ("CẢNH BÁO: file không có .json đi kèm: KHÔNG kiểm tra được sha256, số dòng và tổng tiền. "
                   "Hãy tự kiểm tra dữ liệu sau khi khôi phục.")

def _print_info(info, out):
    counts = ", ".join(f"{k} {v}" for k, v in info.counts.items())
    print(f"  {info.name}  {info.size:,} byte  {info.created}  {info.reason}  {counts}".replace(",", "."), file=out)


def main(argv=None, out=sys.stdout):
    p = argparse.ArgumentParser(prog="python -m app.backup", description="Sao lưu / khôi phục database.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="liệt kê file backup")
    sub.add_parser("create", help="tạo backup ngay")
    no_meta_help = ("NGOẠI LỆ: chấp nhận file .dump KHÔNG có file .json đi kèm (không kiểm tra được sha256, "
                    "số dòng, tổng tiền). File .json bị hỏng thì vẫn từ chối.")
    v = sub.add_parser("verify", help="kiểm tra một file backup")
    v.add_argument("file")
    v.add_argument("--allow-no-metadata", action="store_true", help=no_meta_help)
    r = sub.add_parser("restore", help="khôi phục từ file backup")
    r.add_argument("file")
    r.add_argument("--confirm", action="store_true", help="khôi phục thật (không có thì chỉ kiểm tra)")
    r.add_argument("--allow-no-metadata", action="store_true", help=no_meta_help)
    args = p.parse_args(argv)

    if args.cmd == "list":
        items = list_backups()
        print(f"Thư mục backup: {config.backup_dir()} ({len(items)} file)", file=out)
        for info in items:
            _print_info(info, out)
        return 0
    from . import embedded_pg
    try:
        with embedded_pg.command_line_settings() as settings:
            return _db_command(args, settings, out)
    except config.ConfigError as exc:
        print(f"Lỗi cấu hình: {exc}", file=out)
        return 2
    except embedded_pg.AlreadyRunning:
        print("Phần mềm đang mở. Đóng phần mềm rồi chạy lại lệnh này.", file=out)
        return 2
    except embedded_pg.EmbeddedError as exc:
        print(f"Không bật được PostgreSQL tích hợp: {exc}", file=out)
        return 2


def _db_command(args, settings, out):
    engine = database.make_engine(settings)
    try:
        status = database.check_connection(engine, settings)
        if not status.ok:
            print(status.message, file=out)
            return 2
        if args.cmd == "create":
            info = create_backup(engine, settings)
            print(f"Đã tạo backup: {info.path}", file=out)
            _print_info(info, out)
        elif args.cmd == "verify":
            info = verify_backup(args.file, find_tools(engine), allow_no_metadata=args.allow_no_metadata)
            _print_info(info, out)
            print("File backup đọc được và đủ bảng.", file=out)
            if not info.has_metadata:
                print(NO_META_WARNING, file=out)
        else:
            result = restore_backup(engine, settings, args.file, confirm=args.confirm,
                                    allow_no_metadata=args.allow_no_metadata)
            if not args.confirm:
                _print_info(result, out)
                if not result.has_metadata:
                    print(NO_META_WARNING, file=out)
                print("File hợp lệ, CHƯA khôi phục. Chạy lại với --confirm để khôi phục "
                      "(database hiện tại sẽ được backup trước).", file=out)
            else:
                print(f"ĐÃ KHÔI PHỤC từ {result.restored.name}. "
                      f"Backup trước khi khôi phục: {result.safety_backup.path}", file=out)
                if not result.content_verified:
                    print(NO_META_WARNING, file=out)
        return 0
    except RestoreOutcomeUnknown as exc:
        print(f"CẦN KIỂM TRA: {exc}", file=out)
        return 3
    except BackupError as exc:
        print(f"LỖI: {exc}", file=out)
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
