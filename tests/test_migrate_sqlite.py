"""Công cụ chuyển SQLite -> PostgreSQL (app/migrate_sqlite.py), trên PostgreSQL thật (cluster tạm)."""
import calendar
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sqlalchemy import text

from app import config, database, migrate_sqlite, services
from app.migrate_sqlite import MigrationError, migrate, sha256

import test_app  # dùng chung cluster tạm và database mẫu
from test_app import APP_USER, new_database

ROOT = Path(__file__).resolve().parent.parent
REAL_DB = ROOT / "data" / "golden" / "source_copy.db"
REAL_SNAPSHOT = ROOT / "data" / "golden" / "snapshot_v3_sqlite.json"

# Schema y hệt bản v3 (app/db.py cũ)
V3_SCHEMA = """
CREATE TABLE staff (ma_key TEXT PRIMARY KEY, ma TEXT NOT NULL, ho_ten TEXT, loai TEXT NOT NULL DEFAULT 'nhan_vien');
CREATE TABLE transfers (id INTEGER PRIMARY KEY AUTOINCREMENT, ngay TEXT NOT NULL, bill TEXT,
    so_tien INTEGER NOT NULL CHECK (so_tien > 0), bill_so INTEGER, noi_dung TEXT,
    da_chuyen INTEGER NOT NULL DEFAULT 0, nhan_vien TEXT, ghi_chu TEXT);
CREATE INDEX idx_transfers_ngay ON transfers (ngay);
CREATE TABLE mastercard_days (ngay TEXT PRIMARY KEY, tong INTEGER NOT NULL DEFAULT 0,
    may_a INTEGER NOT NULL DEFAULT 0, may_g INTEGER NOT NULL DEFAULT 0,
    phi_phuc_vu INTEGER NOT NULL DEFAULT 0, ghi_chu TEXT);
CREATE TABLE daily_close (ngay TEXT PRIMARY KEY, doanh_thu INTEGER NOT NULL DEFAULT 0, ghi_chu TEXT);
CREATE TABLE cash_counts (ngay TEXT NOT NULL, menh_gia INTEGER NOT NULL, so_luong INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ngay, menh_gia));
CREATE TABLE advances (id INTEGER PRIMARY KEY AUTOINCREMENT, ngay TEXT NOT NULL, noi_dung TEXT NOT NULL,
    so_luong INTEGER, so_tien INTEGER NOT NULL, nguoi TEXT);
"""


def setUpModule():
    test_app.setUpModule()


def tearDownModule():
    test_app.tearDownModule()


def make_source(path, extra_sql=""):
    conn = sqlite3.connect(path)
    conn.executescript(V3_SCHEMA)
    conn.executescript("""
        INSERT INTO staff VALUES ('ducth0236', 'Ducth0236', 'Trần Đức', 'nhan_vien');
        INSERT INTO staff VALUES ('trung sơn - cn10', 'Trung Sơn - CN10', 'Khách cọc đổi tên', 'coc');
        INSERT INTO transfers VALUES (1, '2026-11-30', 'B1', 1500000, 1, 'N456-01-3011', 1, 'Ducth0236', NULL);
        INSERT INTO transfers VALUES (5, '2026-11-30', NULL, 3000000000, NULL, NULL, 0, 'TRUNG SƠN - CN10', 'ghi chú');
        INSERT INTO transfers VALUES (7, '2026-12-01', NULL, 200, 2147483647, '', 0, NULL, NULL);
        DELETE FROM transfers WHERE id = 7;
        INSERT INTO transfers VALUES (6, '2026-12-01', NULL, 200, 3, NULL, 0, ' ducth0236 ', NULL);
        INSERT INTO mastercard_days VALUES ('2026-11-30', 500, 300, 200, 15, 'Máy A lỗi');
        INSERT INTO daily_close VALUES ('2026-11-30', 25425253, NULL);
        INSERT INTO cash_counts VALUES ('2026-11-30', 500000, 3);
        INSERT INTO cash_counts VALUES ('2026-11-30', 1000, 0);
        INSERT INTO advances VALUES (3, '2026-11-30', 'Mua đá', 2, 150000, 'An');
    """ + extra_sql)
    conn.commit()
    conn.close()
    return path


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = make_source(Path(self.tmp.name) / "chuyen_tien.db")
        self.engine, _ = new_database()

    def tearDown(self):
        self.engine.dispose()
        self.tmp.cleanup()

    def count(self, table):
        with self.engine.connect() as c:
            return c.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()

    def test_dry_run_writes_nothing(self):
        rep = migrate(self.src, self.engine)
        self.assertFalse(rep.committed)
        self.assertEqual(rep.counts["transfers"], 3)
        self.assertEqual(rep.totals["transfers"]["so_tien"], 3_001_500_200)
        self.assertEqual(rep.sequences, {"transfers": 8, "advances": 4})
        self.assertEqual(self.count("transfers"), 0)

    def test_migrates_keeping_ids_dates_amounts_and_sequences(self):
        before = sha256(self.src)
        rep = migrate(self.src, self.engine, confirm=True)
        self.assertTrue(rep.committed)
        self.assertEqual(sha256(self.src), before)  # file nguồn không đổi
        with self.engine.begin() as c:
            items = {i["id"]: i for i in services.list_transfers(c)["items"]}
            self.assertEqual(sorted(items), [1, 5, 6])
            self.assertEqual(items[5]["so_tien"], 3_000_000_000)
            self.assertEqual(items[5]["loai"], "coc")      # mã đặc biệt viết hoa, có dấu
            self.assertIs(items[1]["da_chuyen"], True)
            self.assertEqual(items[1]["ngay"], "2026-11-30")
            s = services.get_cash(c, "2026-11-30")
            self.assertEqual(s["counts"]["500000"], 3)
            self.assertEqual(s["summary"]["tien_mat_nop"], 25425253 - 500 - 1500000 - 3000000000)
            staff = {r["ma_key"]: r for r in services.list_staff(c)}
            self.assertEqual(staff["trung sơn - cn10"]["ho_ten"], "Khách cọc đổi tên")  # theo nguồn
            self.assertIn("cakhuya ts-cn10", staff)  # mã mặc định nguồn thiếu: thêm như bản cũ
            # AUTOINCREMENT: id 7 đã xóa không được dùng lại
            self.assertEqual(services.add_transfer(c, {"ngay": "2026-12-02", "so_tien": 1}), 8)
            self.assertEqual(services.add_advance(c, {"ngay": "2026-12-02", "noi_dung": "x", "so_tien": 1}), 4)

    def test_refuses_when_postgres_has_data(self):
        with self.engine.begin() as c:
            services.add_transfer(c, {"ngay": "2026-01-01", "so_tien": 9})
        for confirm in (False, True):
            with self.assertRaisesRegex(MigrationError, "đã có dữ liệu"):
                migrate(self.src, self.engine, confirm=confirm)
        self.assertEqual(self.count("transfers"), 1)
        self.assertEqual(self.count("advances"), 0)

    def test_edited_special_code_counts_as_data(self):
        with self.engine.begin() as c:
            services.upsert_staff(c, "Chuyển VAT", "Đã sửa tên", config.LOAI_VAT)
        with self.assertRaisesRegex(MigrationError, "staff: 1"):
            migrate(self.src, self.engine, confirm=True)

    def test_bad_source_data_is_listed_and_nothing_written(self):
        conn = sqlite3.connect(self.src)
        conn.execute("INSERT INTO transfers (ngay, so_tien) VALUES ('30/11/2026', 10)")
        conn.execute("INSERT INTO transfers (ngay, so_tien, da_chuyen) VALUES ('2026-11-30', 10, 2)")
        conn.execute("INSERT INTO staff VALUES ('x', 'X', '', 'khong_ro')")
        conn.execute("INSERT INTO mastercard_days VALUES ('2026-02-30', 1, 0, 0, 0, NULL)")
        conn.execute("INSERT INTO daily_close VALUES ('20261201', 1, NULL)")
        conn.execute("INSERT INTO advances VALUES (9, '2026-11-30', 'x', 2147483648, 1, NULL)")
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError) as ctx:
            migrate(self.src, self.engine, confirm=True)
        msg = str(ctx.exception)
        self.assertIn("6 lỗi", msg)
        for part in ("'30/11/2026'", "da_chuyen", "khong_ro", "'2026-02-30'", "'20261201'", "2147483648"):
            self.assertIn(part, msg)
        self.assertEqual(self.count("transfers"), 0)

    def test_busy_database_fails_fast_instead_of_hanging(self):
        with self.engine.connect() as other:
            tx = other.begin()
            other.execute(text("INSERT INTO cash_counts VALUES ('2026-01-01', 1000, 1)"))  # giữ khóa ghi
            with mock.patch.object(migrate_sqlite, "LOCK_TIMEOUT", "200ms"):
                with self.assertRaisesRegex(MigrationError, "đang bận"):
                    migrate(self.src, self.engine, confirm=True)
            tx.rollback()
        self.assertEqual(self.count("transfers"), 0)

    def test_not_a_v3_database(self):
        other = Path(self.tmp.name) / "khac.db"
        sqlite3.connect(other).execute("CREATE TABLE t (x)").connection.close()
        with self.assertRaisesRegex(MigrationError, "thiếu bảng"):
            migrate(other, self.engine)
        junk = Path(self.tmp.name) / "rac.db"
        junk.write_bytes(b"khong phai sqlite" * 100)
        with self.assertRaisesRegex(MigrationError, "Không đọc được"):
            migrate(junk, self.engine)
        with self.assertRaisesRegex(MigrationError, "Không thấy"):
            migrate(Path(self.tmp.name) / "khong_co.db", self.engine)

    def test_source_is_opened_read_only(self):
        os.chmod(self.src, 0o444)  # file chỉ đọc vẫn chuyển được (chứng tỏ không cần quyền ghi)
        migrate(self.src, self.engine, confirm=True)
        self.assertEqual(self.count("transfers"), 3)

    def test_verification_failure_rolls_back_everything(self):
        real = migrate_sqlite._read_target

        def corrupt(conn):
            data = real(conn)
            data["transfers"][0]["so_tien"] += 1
            return data

        with mock.patch.object(migrate_sqlite, "_read_target", side_effect=corrupt):
            with self.assertRaisesRegex(MigrationError, "không khớp"):
                migrate(self.src, self.engine, confirm=True)
        for table in ("transfers", "advances", "mastercard_days", "daily_close", "cash_counts"):
            self.assertEqual(self.count(table), 0, table)
        migrate(self.src, self.engine, confirm=True)  # chạy lại bình thường được
        self.assertEqual(self.count("transfers"), 3)

    def test_empty_database_gets_schema(self):
        name = "qlct_mig_empty"
        test_app.cluster.admin(f"CREATE DATABASE {name} OWNER {APP_USER} ENCODING 'UTF8'")
        engine = database.make_engine(config.DbSettings(port=test_app.cluster.port, dbname=name, user=APP_USER))
        try:
            self.assertFalse(migrate(self.src, engine).committed)
            with engine.connect() as c:  # chạy thử không tạo bảng
                self.assertIsNone(c.execute(text("SELECT to_regclass('transfers')")).scalar())
            migrate(self.src, engine, confirm=True)
            with engine.connect() as c:
                self.assertEqual(c.execute(text("SELECT count(*) FROM transfers")).scalar(), 3)
        finally:
            engine.dispose()

    def test_refuses_unmanaged_database(self):
        name = "qlct_mig_unmanaged"
        test_app.cluster.admin(f"CREATE DATABASE {name} OWNER {APP_USER} ENCODING 'UTF8'")
        engine = database.make_engine(config.DbSettings(port=test_app.cluster.port, dbname=name, user=APP_USER))
        try:
            with engine.begin() as c:
                c.execute(text("CREATE TABLE transfers (x int)"))
            with self.assertRaises(MigrationError):
                migrate(self.src, engine, confirm=True)
        finally:
            engine.dispose()

    def test_cli(self):
        settings = config.DbSettings(port=test_app.cluster.port, dbname=self.engine.url.database, user=APP_USER)
        with mock.patch.object(config, "use_embedded", return_value=False), \
                    mock.patch.object(config, "load_db_settings", return_value=settings):
            out = io.StringIO()
            self.assertEqual(migrate_sqlite.main([str(self.src)], out=out), 0)
            self.assertIn("CHƯA GHI GÌ", out.getvalue())
            self.assertEqual(self.count("transfers"), 0)
            out = io.StringIO()
            self.assertEqual(migrate_sqlite.main([str(self.src), "--confirm"], out=out), 0)
            self.assertIn("ĐÃ CHUYỂN XONG", out.getvalue())
            out = io.StringIO()
            self.assertEqual(migrate_sqlite.main([str(self.src), "--confirm"], out=out), 1)
            self.assertIn("đã có dữ liệu", out.getvalue())
        self.assertEqual(self.count("transfers"), 3)


@unittest.skipUnless(REAL_DB.exists() and REAL_SNAPSHOT.exists(), "Không có dữ liệu thật trong data/golden/")
class RealDataTests(unittest.TestCase):
    """Chuyển chuyen_tien.db thật rồi so với kết quả của code v3 trên chính file đó."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src = Path(cls.tmp.name) / "chuyen_tien.db"
        shutil.copy2(REAL_DB, cls.src)  # làm trên bản sao, không đụng file trong data/
        cls.hash = sha256(cls.src)
        cls.engine, _ = new_database()
        cls.report = migrate(cls.src, cls.engine, confirm=True)
        cls.expected = json.loads(REAL_SNAPSHOT.read_text(encoding="utf-8"))
        cls.conn = cls.engine.connect()

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.engine.dispose()
        cls.tmp.cleanup()

    def same(self, actual, key):
        self.assertEqual(json.loads(json.dumps(actual, ensure_ascii=False)), self.expected[key], key)

    def test_counts_and_sequences(self):
        self.assertEqual(self.report.counts["transfers"], 9963)
        self.assertEqual(self.report.sequences, {"transfers": 9965, "advances": 5})
        self.assertEqual(sha256(self.src), self.hash)

    def test_same_results_as_v3(self):
        self.same(services.list_transfers(self.conn), "transfers")
        self.same(services.list_mastercard(self.conn), "mastercard")
        self.same(services.list_advances(self.conn), "advances")
        self.same(services.list_staff(self.conn), "staff")
        self.same(services.get_cash(self.conn, "2026-11-30"), "cash_2026_11_30")
        rep = json.loads(json.dumps(services.report(self.conn), ensure_ascii=False))
        exp = self.expected["report_all"]
        self.assertEqual((rep["days"], rep["totals"]), (exp["days"], exp["totals"]))
        order = lambda rows: sorted(rows, key=lambda r: (-r["tong"], r["ma"] or ""))  # noqa: E731
        self.assertEqual(order(rep["staff"]), order(exp["staff"]))
        for m, exp in self.expected["months"].items():
            last = calendar.monthrange(2026, int(m))[1]
            got = services.report(self.conn, f"2026-{int(m):02d}-01", f"2026-{int(m):02d}-{last:02d}")
            self.assertEqual(json.loads(json.dumps(got["totals"])), exp, f"tháng {m}")  # snapshot: chỉ có tổng


if __name__ == "__main__":
    unittest.main()
