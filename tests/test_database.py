"""Kiểm thử kết nối PostgreSQL thật (cluster tạm, xem pg_cluster.py)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sqlalchemy import text

from app import config, database
from pg_cluster import TempCluster, free_port

APP_USER = "qlct_app"
APP_PASSWORD = "qlct-test-app"
DBNAME = "quan_ly_chuyen_tien"
cluster = None


def setUpModule():
    global cluster
    cluster = TempCluster().start()
    cluster.admin(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}'")
    cluster.admin(f"CREATE DATABASE {DBNAME} OWNER {APP_USER} ENCODING 'UTF8'")


def tearDownModule():
    cluster.stop()


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = config.DbSettings(port=cluster.port, dbname=DBNAME, user=APP_USER)
        self.use_pgpass(APP_PASSWORD)
        self.engines = []

    def tearDown(self):
        for e in self.engines:
            e.dispose()
        self.env.stop()
        self.tmp.cleanup()

    def use_pgpass(self, password):
        if hasattr(self, "env"):
            self.env.stop()
        self.pgpass_n = getattr(self, "pgpass_n", 0) + 1
        path = Path(self.tmp.name) / f"pgpass-{self.pgpass_n}"
        if password:
            cluster.write_pgpass(APP_USER, password, path)
        self.env = mock.patch.dict(os.environ, {"PGPASSFILE": str(path)})
        self.env.start()

    def engine(self, settings=None):
        e = database.make_engine(settings or self.settings)
        self.engines.append(e)
        return e

    def test_connects_with_password_from_pgpass(self):
        st = database.check_connection(self.engine(), self.settings)
        self.assertTrue(st.ok, st.detail)

    def test_url_never_contains_password(self):
        self.assertNotIn(APP_PASSWORD, str(database.make_url(self.settings)))
        self.assertNotIn(APP_PASSWORD, database.safe_url(self.settings))

    def test_server_unreachable(self):
        s = config.DbSettings(port=free_port(), dbname=DBNAME, user=APP_USER)
        st = database.check_connection(self.engine(s), s)
        self.assertEqual(st.code, database.SERVER_UNREACHABLE)
        self.assertIn("service", st.message)

    def test_no_password(self):
        self.use_pgpass(None)
        st = database.check_connection(self.engine(), self.settings)
        self.assertEqual(st.code, database.NO_PASSWORD)

    def test_wrong_password(self):
        self.use_pgpass("sai-mat-khau")
        st = database.check_connection(self.engine(), self.settings)
        self.assertEqual(st.code, database.AUTH_FAILED)
        self.assertNotIn("sai-mat-khau", st.message + st.detail)

    def test_database_missing(self):
        s = config.DbSettings(port=cluster.port, dbname="khong_ton_tai", user=APP_USER)
        st = database.check_connection(self.engine(s), s)
        self.assertEqual(st.code, database.DATABASE_MISSING)

    def test_database_missing_detected_without_english_message(self):
        # Mô phỏng PostgreSQL trả thông báo bằng ngôn ngữ khác: vẫn nhận ra nhờ thử database "postgres".
        s = config.DbSettings(port=cluster.port, dbname="khong_ton_tai", user=APP_USER)
        self.assertEqual(database._classify(s, "FATAL: (thông báo bản địa hóa)"), database.DATABASE_MISSING)

    def test_denied_connect_is_not_reported_as_missing_database(self):
        # Database có tồn tại nhưng user bị thu quyền CONNECT: không được báo "chưa có database"
        cluster.admin("CREATE DATABASE qlct_khoa")
        cluster.admin("REVOKE CONNECT ON DATABASE qlct_khoa FROM PUBLIC")
        s = config.DbSettings(port=cluster.port, dbname="qlct_khoa", user=APP_USER)
        st = database.check_connection(self.engine(s), s)
        self.assertNotEqual(st.code, database.DATABASE_MISSING)
        self.assertFalse(st.ok)

    def test_reconnects_after_server_restart(self):
        e = self.engine()
        with e.connect() as c:
            self.assertEqual(c.execute(text("SELECT 1")).scalar(), 1)
        cluster.restart()
        with e.connect() as c:  # kết nối cũ trong pool đã chết; pool_pre_ping thay bằng kết nối mới
            self.assertEqual(c.execute(text("SELECT 1")).scalar(), 1)

    def test_transaction_rolls_back_on_error(self):
        e = self.engine()
        with e.begin() as c:
            c.execute(text("CREATE TABLE IF NOT EXISTS t_rollback (n int)"))
            c.execute(text("DELETE FROM t_rollback"))
        with self.assertRaises(RuntimeError):
            with e.begin() as c:
                c.execute(text("INSERT INTO t_rollback VALUES (1)"))
                raise RuntimeError("lỗi giữa chừng")
        with e.connect() as c:
            self.assertEqual(c.execute(text("SELECT count(*) FROM t_rollback")).scalar(), 0)

    def test_vietnamese_text_roundtrip_and_lower(self):
        e = self.engine()
        with e.connect() as c:
            row = c.execute(text("SELECT CAST(:s AS text), lower(:s)"), {"s": "TRUNG SƠN - CN10"}).one()
        self.assertEqual(row[0], "TRUNG SƠN - CN10")
        self.assertEqual(row[1], "trung sơn - cn10")


if __name__ == "__main__":
    unittest.main()
