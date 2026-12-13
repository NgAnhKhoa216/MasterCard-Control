"""Chuyển dữ liệu từ file SQLite của bản cũ (chuyen_tien.db) sang PostgreSQL.

    python -m app.migrate_sqlite <đường dẫn chuyen_tien.db>             # chỉ kiểm tra, không ghi gì
    python -m app.migrate_sqlite <đường dẫn chuyen_tien.db> --confirm   # chuyển thật

An toàn dữ liệu:
- File SQLite mở ở chế độ CHỈ ĐỌC; kiểm tra sha256 trước và sau, không bao giờ sửa/xóa file nguồn.
- Từ chối nếu database PostgreSQL đã có dữ liệu (không ghi đè, không xóa gì).
- Dữ liệu nguồn sai (ngày, số tiền, loại...) thì dừng và liệt kê, không tự sửa.
- Toàn bộ nằm trong MỘT transaction: giữ nguyên id, ngày, số tiền; đặt lại sequence;
  đọc lại từng dòng đã ghi so với nguồn, khớp hết mới commit, sai một dòng là rollback.
"""
import argparse
import hashlib
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from . import config, database, db, schema

# Bảng -> (cột theo thứ tự, khóa sắp xếp, cột ngày, cột boolean, cột tiền để báo tổng)
TABLES = {
    "staff": (("ma_key", "ma", "ho_ten", "loai"), ("ma_key",), (), (), ()),
    "transfers": (("id", "ngay", "bill", "so_tien", "bill_so", "noi_dung", "da_chuyen", "nhan_vien", "ghi_chu"),
                  ("id",), ("ngay",), ("da_chuyen",), ("so_tien",)),
    "mastercard_days": (("ngay", "tong", "may_a", "may_g", "phi_phuc_vu", "ghi_chu"),
                        ("ngay",), ("ngay",), (), ("tong", "may_a", "may_g", "phi_phuc_vu")),
    "daily_close": (("ngay", "doanh_thu", "ghi_chu"), ("ngay",), ("ngay",), (), ("doanh_thu",)),
    "cash_counts": (("ngay", "menh_gia", "so_luong"), ("ngay", "menh_gia"), ("ngay",), (), ()),
    "advances": (("id", "ngay", "noi_dung", "so_luong", "so_tien", "nguoi"), ("id",), ("ngay",), (), ("so_tien",)),
}
IDENTITY_TABLES = ("transfers", "advances")
INT_COLUMNS = {
    "so_tien", "bill_so", "tong", "may_a", "may_g", "phi_phuc_vu", "doanh_thu", "menh_gia", "so_luong", "id",
}
NOT_NULL = {
    "staff": {"ma_key", "ma", "loai"}, "transfers": {"id", "ngay", "so_tien"},
    "mastercard_days": {"ngay", "tong", "may_a", "may_g", "phi_phuc_vu"}, "daily_close": {"ngay", "doanh_thu"},
    "cash_counts": {"ngay", "menh_gia", "so_luong"}, "advances": {"id", "ngay", "noi_dung", "so_tien"},
}
MAX_ERRORS_SHOWN = 20
INT32_COLUMNS = {("transfers", "bill_so"), ("advances", "so_luong")}  # INTEGER trên PostgreSQL
INT32_RANGE = (-(2**31), 2**31 - 1)
INT64_RANGE = (-(2**63), 2**63 - 1)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")  # fromisoformat còn nhận '20261130', bản cũ thì không
LOCK_TIMEOUT = "5s"


class MigrationError(Exception):
    """Không chuyển được; database PostgreSQL không bị thay đổi."""


@dataclass
class Report:
    counts: dict = field(default_factory=dict)
    totals: dict = field(default_factory=dict)
    sequences: dict = field(default_factory=dict)
    committed: bool = False
    warning: str = ""

    def lines(self):
        out = []
        for table, n in self.counts.items():
            extra = ", ".join(f"{col} = {v:,}".replace(",", ".") for col, v in self.totals.get(table, {}).items())
            out.append(f"  {table:<16} {n:>6} dòng" + (f"  ({extra})" if extra else ""))
        for table, nxt in self.sequences.items():
            out.append(f"  id mới tiếp theo của {table}: {nxt}")
        if self.warning:
            out.append("CẢNH BÁO: " + self.warning)
        return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------- Đọc và kiểm tra nguồn ----------
def _open_readonly(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise MigrationError(f"Không thấy file SQLite: {path}")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise MigrationError(f"Không đọc được file SQLite: {exc}") from exc
    return conn


def _clean_value(table, col, value, errors, where):
    if value is None:
        if col in NOT_NULL[table]:
            errors.append(f"{where}: thiếu {col}")
        return None
    cols = TABLES[table]
    if col in cols[2]:  # ngày
        try:
            if not isinstance(value, str) or not ISO_DATE.fullmatch(value):
                raise ValueError
            return date.fromisoformat(value)
        except ValueError:
            errors.append(f"{where}: {col} không phải ngày YYYY-MM-DD: {value!r}")
            return None
    if col in cols[3]:  # boolean 0/1
        if value in (0, 1):
            return bool(value)
        errors.append(f"{where}: {col} phải là 0 hoặc 1: {value!r}")
        return None
    if col in INT_COLUMNS:
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append(f"{where}: {col} không phải số nguyên: {value!r}")
            return None
        lo, hi = INT32_RANGE if (table, col) in INT32_COLUMNS else INT64_RANGE
        if not lo <= value <= hi:
            errors.append(f"{where}: {col} vượt giới hạn cột PostgreSQL ({lo}..{hi}): {value}")
            return None
        return value
    if not isinstance(value, str):
        errors.append(f"{where}: {col} không phải chữ: {value!r}")
        return None
    return value


def read_source(conn):
    """Đọc 6 bảng, đổi kiểu sang kiểu PostgreSQL. Trả (rows theo bảng, sequence SQLite)."""
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = [t for t in TABLES if t not in names]
    if missing:
        raise MigrationError("File SQLite không đúng mẫu, thiếu bảng: " + ", ".join(missing))
    errors, data = [], {}
    for table, (cols, key, *_rest) in TABLES.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        lack = [c for c in cols if c not in have]
        if lack:
            raise MigrationError(f"Bảng {table} thiếu cột: {', '.join(lack)}")
        rows = []
        for raw in conn.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY {', '.join(key)}"):
            where = f"{table} " + ", ".join(f"{k}={raw[cols.index(k)]!r}" for k in key)
            rows.append({c: _clean_value(table, c, v, errors, where) for c, v in zip(cols, raw)})
        data[table] = rows
    for r in data["staff"]:
        if r["loai"] is not None and r["loai"] not in config.LOAI_LABEL:
            errors.append(f"staff ma_key={r['ma_key']!r}: loai không hợp lệ: {r['loai']!r}")
        if r["ma_key"] is not None and r["ma"] is not None and r["ma_key"] != r["ma"].strip().lower():
            errors.append(f"staff ma_key={r['ma_key']!r}: ma_key không khớp ma {r['ma']!r}")
    for r in data["transfers"]:
        if r["so_tien"] is not None and r["so_tien"] <= 0:
            errors.append(f"transfers id={r['id']}: so_tien phải > 0: {r['so_tien']}")
    if errors:
        shown = "\n".join("  - " + e for e in errors[:MAX_ERRORS_SHOWN])
        more = f"\n  ... và {len(errors) - MAX_ERRORS_SHOWN} lỗi khác" if len(errors) > MAX_ERRORS_SHOWN else ""
        raise MigrationError(f"Dữ liệu nguồn có {len(errors)} lỗi, không chuyển gì:\n{shown}{more}")
    seq = {}
    if "sqlite_sequence" in names:
        seq = {name: n for name, n in conn.execute("SELECT name, seq FROM sqlite_sequence")}
    # Bản cũ thêm lại 3 mã đặc biệt mỗi lần khởi động (init_db); làm y như vậy nếu nguồn thiếu
    have = {r["ma_key"] for r in data["staff"]}
    for ma_key, ma, ho_ten, loai in sorted(_seed_rows()):
        if ma_key not in have:
            data["staff"].append({"ma_key": ma_key, "ma": ma, "ho_ten": ho_ten, "loai": loai})
    data["staff"].sort(key=lambda r: r["ma_key"])
    return data, seq


# ---------- Database đích ----------
def _seed_rows():
    return {(ma.strip().lower(), ma, ho_ten, loai) for ma, loai, ho_ten in config.MA_DAC_BIET}


def _existing_data(conn):
    """Mô tả dữ liệu đang có trong PostgreSQL (rỗng = database trống, được phép ghi)."""
    found = []
    for table in TABLES:
        if table == "staff":
            rows = {tuple(r) for r in conn.execute(text("SELECT ma_key, ma, ho_ten, loai FROM staff"))}
            n = len(rows - _seed_rows())  # 3 mã đặc biệt mặc định không tính là dữ liệu
        else:
            n = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
        if n:
            found.append(f"{table}: {n} dòng")
    return found


def _read_target(conn):
    data = {}
    for table, (cols, key, *_rest) in TABLES.items():
        result = conn.execute(text(f"SELECT {', '.join(cols)} FROM {table} ORDER BY {', '.join(key)}"))
        data[table] = [dict(r) for r in result.mappings()]
    return data


def _verify(source, target):
    problems = []
    for table, rows in source.items():
        key = TABLES[table][1]
        order = lambda r: tuple(r[k] for k in key)  # noqa: E731  sắp bằng Python: không phụ thuộc collation
        rows, got = sorted(rows, key=order), sorted(target[table], key=order)
        if len(got) != len(rows):
            problems.append(f"{table}: nguồn {len(rows)} dòng, PostgreSQL {len(got)} dòng")
            continue
        for a, b in zip(rows, got):
            if a != b:
                problems.append(f"{table}: khác nhau ở dòng {a} / {b}")
                break
    return problems


def _report(data):
    rep = Report()
    for table, (_c, _k, _d, _b, money) in TABLES.items():
        rows = data[table]
        rep.counts[table] = len(rows)
        if money:
            rep.totals[table] = {col: sum(r[col] for r in rows) for col in money}
    return rep


def _next_ids(data, seq):
    """id tiếp theo: lớn hơn cả id lớn nhất lẫn sequence SQLite (AUTOINCREMENT không dùng lại id đã xóa)."""
    return {t: max([seq.get(t, 0)] + [r["id"] for r in data[t]]) + 1 for t in IDENTITY_TABLES}


def migrate(sqlite_path, engine, confirm=False):
    """Chạy chuyển dữ liệu. confirm=False: chỉ kiểm tra. Lỗi -> MigrationError, PostgreSQL không đổi."""
    src = _open_readonly(sqlite_path)  # báo lỗi rõ ràng nếu không có file / không phải SQLite
    before = sha256(sqlite_path)
    try:
        data, seq = read_source(src)
    finally:
        src.close()
    report = _report(data)
    next_ids = _next_ids(data, seq)
    report.sequences = dict(next_ids)

    state = schema.schema_state(engine)
    if state.code not in (schema.EMPTY, schema.CURRENT):
        raise MigrationError(state.message)
    if state.code == schema.CURRENT:
        with engine.connect() as conn:
            existing = _existing_data(conn)
        if existing:
            raise MigrationError("Database PostgreSQL đã có dữ liệu, không ghi đè: " + "; ".join(existing))
    if not confirm:
        return report

    if state.code == schema.EMPTY:
        schema.upgrade_to_head(engine)
    with engine.begin() as conn:  # một transaction: lỗi ở bất kỳ bước nào -> rollback toàn bộ
        # Khóa ghi các bảng để app đang mở không chen dữ liệu vào giữa chừng
        # Chờ khóa tối đa LOCK_TIMEOUT: nếu đang có thao tác khác giữ bảng thì báo lỗi, không treo
        conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        try:
            conn.execute(text("LOCK TABLE " + ", ".join(TABLES) + " IN SHARE ROW EXCLUSIVE MODE"))
        except OperationalError as exc:
            raise MigrationError("Database đang bận (app hoặc chương trình khác đang ghi). Đóng app rồi chạy lại."
                                 ) from exc
        existing = _existing_data(conn)
        if existing:
            raise MigrationError("Database PostgreSQL đã có dữ liệu, không ghi đè: " + "; ".join(existing))
        db.seed_special_codes(conn)  # bảo đảm có 3 mã mặc định để ON CONFLICT bên dưới cập nhật đúng
        for table, (cols, key, *_rest) in TABLES.items():
            rows = data[table]
            if not rows:
                continue
            sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"
            if table == "staff":  # mã đặc biệt mặc định: lấy theo nguồn
                sql += " ON CONFLICT (ma_key) DO UPDATE SET ma = excluded.ma, ho_ten = excluded.ho_ten, " \
                       "loai = excluded.loai"
            conn.execute(text(sql), rows)
        for table, nxt in next_ids.items():
            conn.execute(text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), :v, false)"), {"v": nxt})
        problems = _verify(data, _read_target(conn))
        if problems:
            raise MigrationError("Đối chiếu sau khi ghi không khớp, đã hủy (không lưu gì):\n  "
                                 + "\n  ".join(problems))
    report.committed = True
    if sha256(sqlite_path) != before:  # file chỉ được mở để đọc; nếu đổi thì do chương trình khác ghi vào
        report.warning = ("File SQLite nguồn bị chương trình khác thay đổi trong lúc chuyển. Dữ liệu đã chuyển "
                          "là bản lúc đọc; hãy kiểm tra lại.")
    return report


def main(argv=None, out=sys.stdout):
    p = argparse.ArgumentParser(prog="python -m app.migrate_sqlite",
                                description="Chuyển dữ liệu từ chuyen_tien.db (SQLite) sang PostgreSQL.")
    p.add_argument("sqlite_file", help="đường dẫn file chuyen_tien.db của bản cũ")
    p.add_argument("--confirm", action="store_true", help="chuyển thật (không có thì chỉ kiểm tra)")
    args = p.parse_args(argv)

    from . import embedded_pg
    try:
        with embedded_pg.command_line_settings() as settings:
            return _run(args, settings, out)
    except config.ConfigError as exc:
        print(f"Lỗi cấu hình: {exc}", file=out)
        return 2
    except embedded_pg.AlreadyRunning:
        print("Phần mềm đang mở. Đóng phần mềm rồi chạy lại lệnh này.", file=out)
        return 2
    except embedded_pg.EmbeddedError as exc:
        print(f"Không bật được PostgreSQL tích hợp: {exc}", file=out)
        return 2


def _run(args, settings, out):
    engine = database.make_engine(settings)
    try:
        status = database.check_connection(engine, settings)
        if not status.ok:
            print(status.message, file=out)
            return 2
        print(f"Nguồn: {args.sqlite_file}", file=out)
        print(f"Đích:  {database.safe_url(settings)}", file=out)
        try:
            report = migrate(args.sqlite_file, engine, confirm=args.confirm)
        except MigrationError as exc:
            print(f"KHÔNG CHUYỂN: {exc}", file=out)
            return 1
        print("\n".join(report.lines()), file=out)
        if report.committed:
            print("ĐÃ CHUYỂN XONG. Đã đối chiếu từng dòng; file SQLite nguồn không bị thay đổi.", file=out)
        else:
            print("Kiểm tra xong, CHƯA GHI GÌ. Chạy lại với --confirm để chuyển thật.", file=out)
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
