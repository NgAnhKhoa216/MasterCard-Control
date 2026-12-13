"""Phase 6: cửa sổ desktop (launcher), kiểm tra khi khởi động, nâng cấp cấu trúc sau khi sao lưu.

Chạy trên PostgreSQL thật (cluster tạm dùng chung với test_app). Cửa sổ pywebview được thay bằng mock
(máy chạy test không cần GUI); riêng trường hợp "không mở được cửa sổ" dùng pywebview thật nếu máy
không có GUI backend.
"""
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from sqlalchemy import text

import launcher
from app import backup, config, database, db, schema
from app.web import BusyTracker, create_app

import test_app  # dùng chung cluster tạm, pgpass, QLCT_PG_BIN, QLCT_BACKUP_DIR
from test_app import APP_USER, new_database
from pg_cluster import free_port


def setUpModule():
    test_app.setUpModule()


def tearDownModule():
    test_app.tearDownModule()


# ---------- Migration giả cho test nâng cấp (database mẫu đang ở 0001) ----------
MIGRATION_OK = '''
from alembic import op
revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

def upgrade():
    op.execute("CREATE TABLE qlct_test_extra (id int)")
    op.execute("CREATE INDEX qlct_test_transfers_ghi_chu ON transfers (ghi_chu)")
'''

MIGRATION_FAIL = '''
from alembic import op
revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

def upgrade():
    op.execute("CREATE TABLE qlct_test_extra3 (id int)")
    op.execute("SELECT 1/0")
'''


def migrations_with(*sources):
    """Bản sao thư mục migration của ứng dụng + các migration giả."""
    tmp = Path(tempfile.mkdtemp())
    target = tmp / "migrations"
    shutil.copytree(schema.MIGRATIONS_DIR, target, ignore=shutil.ignore_patterns("__pycache__"))
    for i, src in enumerate(sources, start=2):
        (target / "versions" / f"000{i}_test.py").write_text(src, encoding="utf-8")
    return target


def revision(engine):
    with engine.connect() as c:
        return c.execute(text("SELECT version_num FROM alembic_version")).scalar()


def table_exists(engine, name):
    with engine.connect() as c:
        return c.execute(text("SELECT to_regclass(:n)"), {"n": f"public.{name}"}).scalar() is not None


class ServiceCheckTests(unittest.TestCase):
    """Trạng thái dịch vụ PostgreSQL trên Windows: chỉ đọc, thông báo cụ thể."""

    settings = config.DbSettings(port=5432, dbname="x", user=APP_USER)

    def test_parse_sc_state_uses_numeric_code(self):
        out = ("SERVICE_NAME: postgresql-x64-17\n        TYPE               : 10  WIN32_OWN_PROCESS\n"
               "        STATE              : 1  STOPPED\n")
        self.assertEqual(database.parse_sc_state(out), "stopped")
        # Windows tiếng Việt / ngôn ngữ khác: chữ khác nhưng mã số giống
        self.assertEqual(database.parse_sc_state("        STATE              : 4  ĐANG CHẠY"), "running")
        self.assertEqual(database.parse_sc_state(""), "unknown")

    def test_hints(self):
        stopped = database.service_hint(self.settings, [("postgresql-x64-17", "stopped")])
        self.assertIn("postgresql-x64-17", stopped)
        self.assertIn("DỪNG", stopped)
        self.assertIn("không tự bật", stopped)
        running = database.service_hint(self.settings, [("postgresql-x64-17", "running")])
        self.assertIn("đang chạy", running)
        self.assertIn("5432", running)
        self.assertIn("đang khởi động", database.service_hint(self.settings, [("pg", "start_pending")]))
        self.assertEqual(database.service_hint(self.settings, None), "")

    def test_check_connection_messages_when_server_down(self):
        down = config.DbSettings(port=free_port(), dbname="x", user=APP_USER)
        engine = database.make_engine(down)
        try:
            with mock.patch.object(database, "postgres_services", return_value=[("postgresql-x64-17", "stopped")]):
                st = database.check_connection(engine, down)
            self.assertEqual(st.code, database.SERVER_UNREACHABLE)
            self.assertIn("postgresql-x64-17", st.message)
            with mock.patch.object(database, "postgres_services", return_value=[]):
                st = database.check_connection(engine, down)
            self.assertIn("không thấy dịch vụ", st.message)
            with mock.patch.object(database, "postgres_services", return_value=None):  # không phải Windows
                st = database.check_connection(engine, down)
            self.assertIn("services.msc", st.message)
        finally:
            engine.dispose()

    def test_service_check_is_read_only(self):
        # Chỉ gọi "sc query": không bao giờ start/stop
        calls = []

        def run(args, **kw):
            calls.append(args)
            return mock.Mock(stdout="STATE : 4 RUNNING")

        with mock.patch.object(database.os, "name", "nt"), \
                mock.patch.object(database, "_windows_service_names", return_value=["postgresql-x64-17"]), \
                mock.patch.object(database.subprocess, "run", side_effect=run), \
                mock.patch.object(database.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            self.assertEqual(database.postgres_services(), [("postgresql-x64-17", "running")])
        self.assertEqual(calls, [["sc", "query", "postgresql-x64-17"]])


class StatusTests(unittest.TestCase):
    def test_status_codes(self):
        down = config.DbSettings(port=free_port(), dbname="x", user=APP_USER)
        engine = database.make_engine(down)
        try:
            client = create_app(engine, down).test_client()
            st = client.get("/api/status").get_json()
            self.assertEqual((st["ok"], st["code"], st["can_upgrade"]), (False, "server_unreachable", False))
            r = client.get("/api/meta")
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.get_json()["code"], "server_unreachable")
        finally:
            engine.dispose()
        engine, settings = new_database()
        try:
            st = create_app(engine, settings).test_client().get("/api/status").get_json()
            self.assertEqual((st["ok"], st["code"]), (True, "ok"))
        finally:
            engine.dispose()

    def test_config_error_code(self):
        with mock.patch.object(config, "load_db_settings", side_effect=config.ConfigError("cấu hình sai")):
            client = create_app().test_client()
        st = client.get("/api/status").get_json()
        self.assertEqual((st["code"], st["message"]), ("config_error", "cấu hình sai"))

    def test_setup_page_is_served(self):
        down = config.DbSettings(port=free_port(), dbname="x", user=APP_USER)
        engine = database.make_engine(down)
        try:
            client = create_app(engine, down).test_client()
            with client.get("/") as page:
                html = page.get_data(as_text=True)
            self.assertIn('id="setup"', html)
            self.assertIn('id="setup-upgrade-btn"', html)
            with client.get("/static/app.js") as js:
                self.assertIn("/api/schema/upgrade", js.get_data(as_text=True))
        finally:
            engine.dispose()


class UpgradeTests(unittest.TestCase):
    """Cấu trúc cũ hơn ứng dụng: chỉ nâng cấp sau khi sao lưu + xác nhận; kết quả theo bằng chứng."""

    def setUp(self):
        self.engine, self.settings = new_database()      # đang ở 0001
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO transfers (ngay, so_tien, ghi_chu) VALUES ('2026-12-01', 1234, 'giữ')"))
        self.dir = Path(tempfile.mkdtemp())
        patch = mock.patch.dict("os.environ", {"QLCT_BACKUP_DIR": str(self.dir)})
        patch.start()
        self.addCleanup(patch.stop)

    def use_migrations(self, *sources):
        p = mock.patch.object(schema, "MIGRATIONS_DIR", migrations_with(*sources))
        p.start()
        self.addCleanup(p.stop)

    def transfers(self):
        with self.engine.connect() as c:
            return c.execute(text("SELECT count(*), sum(so_tien) FROM transfers")).one()

    def backups(self):
        return sorted(p.name for p in self.dir.glob("*.dump"))

    def test_outdated_blocks_data_and_offers_upgrade(self):
        self.use_migrations(MIGRATION_OK)
        client = create_app(self.engine, self.settings).test_client()
        st = client.get("/api/status").get_json()
        self.assertEqual((st["ok"], st["code"], st["can_upgrade"]), (False, "schema_outdated", True))
        self.assertEqual(client.get("/api/transfers").status_code, 503)
        self.assertEqual(revision(self.engine), "0001")  # khởi động không tự nâng cấp

    def test_upgrade_needs_confirmation(self):
        self.use_migrations(MIGRATION_OK)
        client = create_app(self.engine, self.settings).test_client()
        for payload in ({}, {"confirm": "true"}, {"confirm": 1}):
            r = client.post("/api/schema/upgrade", json=payload)
            self.assertEqual(r.status_code, 400)
        self.assertEqual(revision(self.engine), "0001")
        self.assertEqual(self.backups(), [])

    def test_upgrade_backs_up_then_upgrades(self):
        self.use_migrations(MIGRATION_OK)
        client = create_app(self.engine, self.settings).test_client()
        r = client.post("/api/schema/upgrade", json={"confirm": True})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        data = r.get_json()
        self.assertEqual((data["outcome"], data["before"], data["after"]), ("upgraded", "0001", "0002"))
        self.assertIn("truoc_nang_cap", data["backup"])
        self.assertEqual(self.backups(), [data["backup"]])
        self.assertEqual(revision(self.engine), "0002")
        self.assertTrue(table_exists(self.engine, "qlct_test_extra"))
        self.assertEqual(tuple(self.transfers()), (1, 1234))                   # dữ liệu giữ nguyên
        self.assertTrue(client.get("/api/status").get_json()["ok"])           # dùng được ngay
        self.assertEqual(client.get("/api/transfers").status_code, 200)
        # Bản sao lưu là bản TRƯỚC khi nâng cấp, kiểm tra được
        info = backup.verify_backup(self.dir / data["backup"], backup.find_tools(self.engine))
        self.assertEqual(info.schema, "0001")
        self.assertEqual(info.counts["transfers"], 1)

    def test_failed_migration_leaves_database_unchanged(self):
        self.use_migrations(MIGRATION_OK, MIGRATION_FAIL)   # 0002 chạy được, 0003 lỗi
        client = create_app(self.engine, self.settings).test_client()
        r = client.post("/api/schema/upgrade", json={"confirm": True})
        self.assertEqual(r.status_code, 500)
        data = r.get_json()
        self.assertEqual(data["outcome"], "unchanged")
        self.assertIn("KHÔNG thay đổi", data["error"])
        self.assertIn("division by zero", data["error"])
        # Một transaction: cả 0002 (đã chạy được) cũng bị rollback
        self.assertEqual(revision(self.engine), "0001")
        self.assertFalse(table_exists(self.engine, "qlct_test_extra"))
        self.assertFalse(table_exists(self.engine, "qlct_test_extra3"))
        self.assertEqual(tuple(self.transfers()), (1, 1234))
        self.assertEqual(self.backups(), [data["backup"]])
        self.assertEqual(client.get("/api/status").get_json()["code"], "schema_outdated")

    def test_locked_table_times_out_instead_of_hanging(self):
        # Chương trình khác đang ghi vào transfers (giữ khóa ROW EXCLUSIVE, chặn CREATE INDEX):
        # nâng cấp phải dừng sau lock_timeout, database không đổi, không treo
        self.use_migrations(MIGRATION_OK)
        blocker = self.engine.connect()
        self.addCleanup(blocker.close)
        tx = blocker.begin()
        self.addCleanup(tx.rollback)
        blocker.execute(text("UPDATE transfers SET ghi_chu = ghi_chu"))
        with mock.patch.object(schema, "UPGRADE_LOCK_TIMEOUT", "300ms"):
            with self.assertRaises(db.UpgradeError) as cm:
                db.upgrade_schema(self.engine, self.settings, self.dir)
        self.assertEqual(cm.exception.outcome, db.UNCHANGED)
        self.assertIn("lock timeout", str(cm.exception))
        tx.rollback()
        self.assertEqual(revision(self.engine), "0001")
        self.assertFalse(table_exists(self.engine, "qlct_test_extra"))

    def test_backup_failure_means_no_upgrade(self):
        self.use_migrations(MIGRATION_OK)
        client = create_app(self.engine, self.settings).test_client()
        with mock.patch.object(backup, "create_backup", side_effect=backup.BackupError("ổ đầy")):
            r = client.post("/api/schema/upgrade", json={"confirm": True})
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.get_json()["outcome"], "unchanged")
        self.assertIn("CHƯA nâng cấp", r.get_json()["error"])
        self.assertEqual(revision(self.engine), "0001")

    def test_current_schema_is_not_upgraded(self):
        client = create_app(self.engine, self.settings).test_client()
        r = client.post("/api/schema/upgrade", json={"confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.backups(), [])

    def test_newer_schema_is_never_touched(self):
        with self.engine.begin() as c:
            c.execute(text("UPDATE alembic_version SET version_num = '9999'"))
        client = create_app(self.engine, self.settings).test_client()
        st = client.get("/api/status").get_json()
        self.assertEqual((st["code"], st["can_upgrade"]), ("schema_newer", False))
        self.assertEqual(client.post("/api/schema/upgrade", json={"confirm": True}).status_code, 409)
        self.assertEqual(revision(self.engine), "9999")
        with self.assertRaises(db.UpgradeError) as cm:
            db.upgrade_schema(self.engine, self.settings, self.dir)
        self.assertEqual(cm.exception.outcome, db.UNCHANGED)
        self.assertEqual(self.backups(), [])

    def test_error_after_commit_is_reported_as_upgraded(self):
        # Migration đã commit rồi mới báo lỗi: kết quả lấy từ database (đã nâng cấp), không từ lỗi
        self.use_migrations(MIGRATION_OK)
        real = schema.upgrade_to_head

        def upgrade_then_fail(engine):
            real(engine)
            raise RuntimeError("mất kết nối sau commit")

        with mock.patch.object(schema, "upgrade_to_head", side_effect=upgrade_then_fail):
            result = db.upgrade_schema(self.engine, self.settings, self.dir)
        self.assertEqual((result.before, result.after), ("0001", "0002"))

    def test_unreadable_result_is_unknown_not_unchanged(self):
        self.use_migrations(MIGRATION_OK)
        real = schema.schema_state
        calls = {"n": 0}

        def state(engine):
            calls["n"] += 1
            if calls["n"] >= 2:   # lần đọc lại sau khi nâng cấp
                raise RuntimeError("server tắt")
            return real(engine)

        with mock.patch.object(schema, "schema_state", side_effect=state):
            with self.assertRaises(db.UpgradeError) as cm:
                db.upgrade_schema(self.engine, self.settings, self.dir)
        self.assertEqual(cm.exception.outcome, db.UNKNOWN)
        self.assertIn("KHÔNG xác định", str(cm.exception))
        self.assertIn("truoc_nang_cap", str(cm.exception))


class BusyTrackerTests(unittest.TestCase):
    def test_wait_idle(self):
        busy = BusyTracker()
        self.assertTrue(busy.wait_idle(0))
        busy.enter()
        self.assertFalse(busy.wait_idle(0.01))
        t = threading.Timer(0.05, busy.leave)
        t.start()
        self.assertTrue(busy.wait_idle(5))
        t.join()

    def test_long_operations_are_tracked_until_request_ends(self):
        engine, settings = new_database()
        self.addCleanup(engine.dispose)
        app = create_app(engine, settings)
        busy = app.config["BUSY"]
        seen = {}
        real = backup.create_backup

        def spy(*a, **kw):
            seen["during"] = busy.count
            return real(*a, **kw)

        directory = Path(tempfile.mkdtemp())
        with mock.patch.dict("os.environ", {"QLCT_BACKUP_DIR": str(directory)}), \
                mock.patch.object(backup, "create_backup", side_effect=spy):
            r = app.test_client().post("/api/backups")
        self.assertEqual(r.status_code, 201)
        self.assertEqual((seen["during"], busy.count), (1, 0))
        # Thao tác thường không bị tính; lỗi giữa chừng vẫn trả lại bộ đếm
        app.test_client().get("/api/transfers")
        with mock.patch.object(backup, "create_backup", side_effect=backup.BackupError("lỗi")):
            self.assertEqual(app.test_client().post("/api/backups").status_code, 500)
        self.assertEqual(busy.count, 0)


class SelfTestTests(unittest.TestCase):
    """`QuanLyChuyenTien.exe --self-test`: kiểm tra bản đóng gói, không kết nối database, không mở cửa sổ."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.report = Path(self.tmp.name) / "ket_qua.txt"

    def test_source_tree_passes(self):
        results = launcher.self_test()
        self.assertEqual([name for name, err in results if err], [], results)
        self.assertEqual(len(results), 5)

    def test_missing_static_files_fail(self):
        from app import web
        with mock.patch.object(web, "STATIC_DIR", Path(self.tmp.name) / "khong_co"):
            code = launcher.run_self_test(str(self.report))
        self.assertEqual(code, 1)
        text_ = self.report.read_text(encoding="utf-8")
        self.assertIn("LỖI Giao diện (static)", text_)
        self.assertIn("KẾT QUẢ: KHÔNG ĐẠT", text_)

    def test_broken_migrations_fail(self):
        with mock.patch.object(schema, "MIGRATIONS_DIR", Path(self.tmp.name) / "khong_co"):
            results = dict(launcher.self_test())
        self.assertIsNotNone(results["Migration (Alembic)"])

    @staticmethod
    def _pywebview_stream_patch():
        """Giống webview/http.py trong bản đóng gói Windows: luồng None -> devnull mã hóa mặc định (cp1252)."""
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="cp1252")
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="cp1252")

    def _without_console(self):
        """Giả lập bản .exe không có console (sys.stdout/sys.stderr = None), khôi phục sau test."""
        saved = sys.stdout, sys.stderr

        def restore():
            for stream in (sys.stdout, sys.stderr):
                if stream not in saved and stream is not None:
                    stream.close()
            sys.stdout, sys.stderr = saved

        self.addCleanup(restore)
        sys.stdout = sys.stderr = None

    def test_vietnamese_output_breaks_without_fix(self):
        # Tái hiện lỗi trên CI: print chữ tiếng Việt ra luồng cp1252 của pywebview -> UnicodeEncodeError
        self._without_console()
        self._pywebview_stream_patch()
        with self.assertRaises(UnicodeEncodeError):
            print("KẾT QUẢ: ĐẠT", file=sys.stdout)

    def test_std_streams_are_utf8_before_pywebview(self):
        self._without_console()
        launcher.ensure_std_streams()
        stdout, stderr = sys.stdout, sys.stderr
        self._pywebview_stream_patch()                 # pywebview thấy đã có luồng -> giữ nguyên
        self.assertIs(sys.stdout, stdout)
        self.assertIs(sys.stderr, stderr)
        self.assertEqual(sys.stdout.encoding.lower().replace("-", ""), "utf8")
        print("KẾT QUẢ: ĐẠT", file=sys.stdout)          # không lỗi
        print("Lỗi: không kết nối được", file=sys.stderr)

    def test_existing_streams_untouched(self):
        saved = sys.stdout, sys.stderr
        launcher.ensure_std_streams()
        self.assertEqual((sys.stdout, sys.stderr), saved)

    def test_watchdog_is_cancelled_after_self_test(self):
        # Nếu đồng hồ chẩn đoán không bị hủy, sau 1 giây faulthandler THOÁT cả tiến trình test
        import time
        with mock.patch.object(launcher, "SELF_TEST_WATCHDOG", 1):
            self.assertEqual(launcher.run_self_test(str(self.report)), 0)
        time.sleep(2)
        self.assertEqual(Path(f"{self.report}.stack.txt").read_text(encoding="utf-8"), "")

    def test_main_self_test_never_starts_server_or_window(self):
        # main() gọi setup_logging thật: đóng file nhật ký sau test (Windows không xóa được file đang mở)
        root = logging.getLogger()
        before = list(root.handlers)

        def close_new_handlers():
            for h in [h for h in root.handlers if h not in before]:
                root.removeHandler(h)
                h.close()

        self.addCleanup(close_new_handlers)
        with mock.patch.object(launcher, "Server", side_effect=AssertionError("không được mở máy chủ")), \
                mock.patch.object(launcher, "open_window", side_effect=AssertionError("không được mở cửa sổ")), \
                mock.patch.object(launcher, "create_app", side_effect=AssertionError("không được tạo app")):
            code = launcher.main(["--self-test", str(self.report)])
        self.assertEqual(code, 0)
        self.assertIn("KẾT QUẢ: ĐẠT", self.report.read_text(encoding="utf-8"))


class LauncherTests(unittest.TestCase):
    """Chế độ PostgreSQL cài riêng (config.ini có [database]): phần mềm không bật/tắt PostgreSQL.
    Chế độ tích hợp: tests/test_embedded.py."""

    def setUp(self):
        self.engine, self.settings = new_database()
        self.addCleanup(self.engine.dispose)
        self.app = create_app(self.engine, self.settings)
        external = mock.patch.object(launcher.config, "use_embedded", return_value=False)
        external.start()
        self.addCleanup(external.stop)

    def test_server_serves_on_localhost_and_stops(self):
        server = launcher.Server.first_free(self.app, 18000).start()
        try:
            self.assertTrue(server.url.startswith("http://127.0.0.1:"))
            with urllib.request.urlopen(server.url + "api/status", timeout=10) as resp:
                self.assertTrue(json.load(resp)["ok"])
        finally:
            with mock.patch.object(self.engine, "dispose", wraps=self.engine.dispose) as dispose:
                server.stop()
        dispose.assert_called_once()
        with self.assertRaises(OSError):
            urllib.request.urlopen(server.url + "api/status", timeout=2)

    def test_stop_waits_for_long_operation(self):
        server = launcher.Server.first_free(self.app, 18000).start()
        busy = self.app.config["BUSY"]
        busy.enter()
        stopped = threading.Event()
        t = threading.Thread(target=lambda: (server.stop(), stopped.set()))
        t.start()
        self.assertFalse(stopped.wait(0.3))   # còn thao tác dài: chưa tắt hẳn
        busy.leave()
        self.assertTrue(stopped.wait(10))
        t.join()

    def test_stop_waits_for_real_request_beyond_log_interval(self):
        # Request sao lưu thật đang chạy trong luồng của máy chủ: tắt phần mềm phải chờ nó xong,
        # kể cả khi quá khoảng ghi nhật ký (không có mốc "hết giờ thì bỏ dở").
        server = launcher.Server.first_free(self.app, 18000).start()
        entered, release = threading.Event(), threading.Event()
        real = backup.create_backup

        def slow_backup(*a, **kw):
            entered.set()
            self.assertTrue(release.wait(60))
            return real(*a, **kw)

        directory = Path(tempfile.mkdtemp())
        response = {}

        def client():
            req = urllib.request.Request(server.url + "api/backups", method="POST", data=b"")
            with urllib.request.urlopen(req, timeout=60) as resp:
                response["status"] = resp.status

        stopped = threading.Event()
        with mock.patch.dict("os.environ", {"QLCT_BACKUP_DIR": str(directory)}), \
                mock.patch.object(backup, "create_backup", side_effect=slow_backup), \
                mock.patch.object(launcher, "BUSY_LOG_EVERY", 0.05):
            c = threading.Thread(target=client)
            c.start()
            self.assertTrue(entered.wait(30))
            waiting = []
            logged_twice = threading.Event()

            class Catch(logging.Handler):
                def emit(self, record):
                    waiting.append(record.getMessage())
                    if len(waiting) >= 2:
                        logged_twice.set()

            handler = Catch(logging.WARNING)
            logging.getLogger("qlct").addHandler(handler)
            self.addCleanup(logging.getLogger("qlct").removeHandler, handler)
            t = threading.Thread(target=lambda: (server.stop(), stopped.set()))
            t.start()
            self.assertTrue(logged_twice.wait(30))             # đã qua ít nhất 2 khoảng ghi nhật ký...
            self.assertFalse(stopped.is_set())                  # ...mà vẫn chờ, không bỏ dở
            self.assertIn("Đang chờ 1 thao tác", waiting[0])
            release.set()
            self.assertTrue(stopped.wait(30))
            t.join()
            c.join(30)
        self.assertEqual(response.get("status"), 201)           # request được chạy trọn, có trả kết quả
        self.assertEqual(len(list(directory.glob("*.dump"))), 1)

    def _status_port(self, server):
        with urllib.request.urlopen(server.url + "api/status", timeout=10) as resp:
            self.assertTrue(json.load(resp)["ok"])
        return server.port

    def test_port_in_use_is_skipped(self):
        first = launcher.Server.first_free(self.app, 18300).start()
        self.addCleanup(first.stop)
        second = launcher.Server.first_free(self.app, first.port).start()
        self.addCleanup(second.stop)
        self.assertNotEqual(first.port, second.port)
        self.assertEqual({self._status_port(first), self._status_port(second)}, {first.port, second.port})
        with self.assertRaises(launcher.PortBusy):   # không phải sys.exit (SystemExit) như werkzeug mặc định
            launcher.Server(self.app, first.port)

    def test_simultaneous_starts_get_different_ports(self):
        # Hai lần mở cùng lúc (Barrier): không còn "thử cổng rồi mới bind" nên không thể chọn trùng cổng
        gate = threading.Barrier(4)
        servers, errors = [], []

        def start():
            gate.wait(timeout=10)
            try:
                servers.append(launcher.Server.first_free(self.app, 18400).start())
            except BaseException as err:  # noqa: BLE001 - kể cả SystemExit (werkzeug gọi sys.exit khi cổng bận)
                errors.append(err)

        threads = [threading.Thread(target=start) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        for srv in servers:
            self.addCleanup(srv.stop)
        self.assertEqual(errors, [])
        self.assertEqual(len({srv.port for srv in servers}), 4)
        for srv in servers:
            self._status_port(srv)

    def test_other_socket_with_reuseaddr_cannot_take_port(self):
        # Trên Windows, SO_REUSEADDR cho phép bind trùng cổng đang nghe nếu máy chủ không giữ độc quyền
        # (SO_EXCLUSIVEADDRUSE). Trên Linux điều này vốn đã bị chặn.
        import socket
        server = launcher.Server.first_free(self.app, 18500).start()
        self.addCleanup(server.stop)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                other.bind((launcher.HOST, server.port))
                other.listen()
        self._status_port(server)

    @unittest.skipUnless(os.name == "nt", "chỉ Windows có SO_EXCLUSIVEADDRUSE")
    def test_windows_server_holds_port_exclusively(self):
        import socket
        server = launcher.Server.first_free(self.app, 18600).start()
        self.addCleanup(server.stop)
        self.assertFalse(launcher.LocalWSGIServer.allow_reuse_address)
        self.assertEqual(server._server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE), 1)

    def test_main_opens_window_and_never_touches_postgres_service(self):
        calls = []
        real_run = launcher.Server.stop

        def record(*args, **kwargs):
            calls.append(args[0] if args else kwargs.get("args"))
            return mock.Mock(stdout="", returncode=0)

        with mock.patch.object(launcher, "create_app", return_value=self.app), \
                mock.patch.object(launcher, "setup_logging"), \
                mock.patch.object(launcher, "open_window", return_value=True) as window, \
                mock.patch.object(launcher.Server, "stop", autospec=True, side_effect=real_run) as stop, \
                mock.patch("subprocess.run", side_effect=record), \
                mock.patch("subprocess.Popen", side_effect=record):
            launcher.main([])
        window.assert_called_once()
        self.assertTrue(window.call_args[0][0].startswith("http://127.0.0.1:"))
        stop.assert_called_once()
        self.assertEqual(calls, [])  # không chạy sc/net/pg_ctl hay bất kỳ lệnh nào

    def test_falls_back_to_browser_when_window_cannot_open(self):
        with mock.patch.object(launcher, "create_app", return_value=self.app), \
                mock.patch.object(launcher, "setup_logging"), \
                mock.patch.object(launcher, "open_window", return_value=False), \
                mock.patch.object(launcher, "wait_in_browser") as browser:
            launcher.main([])
        browser.assert_called_once()
        self.assertIn("WebView2", browser.call_args[0][1])

    def test_browser_flag(self):
        with mock.patch.object(launcher, "create_app", return_value=self.app), \
                mock.patch.object(launcher, "setup_logging"), \
                mock.patch.object(launcher, "open_window") as window, \
                mock.patch.object(launcher, "wait_in_browser") as browser:
            launcher.main(["--browser"])
        window.assert_not_called()
        browser.assert_called_once()

    def test_open_window_settings_and_failure(self):
        import webview
        with mock.patch.object(webview, "create_window") as create, mock.patch.object(webview, "start"):
            self.assertTrue(launcher.open_window("http://127.0.0.1:1/"))
        self.assertTrue(webview.settings["ALLOW_DOWNLOADS"])     # "Xuất Excel" tải file được
        self.assertEqual(create.call_args[0][1], "http://127.0.0.1:1/")
        self.assertTrue(create.call_args[1]["text_select"])
        with mock.patch.object(webview, "create_window"), \
                mock.patch.object(webview, "start", side_effect=webview.WebViewException("no GUI")):
            self.assertFalse(launcher.open_window("http://127.0.0.1:1/"))
        with mock.patch.dict("sys.modules", {"webview": None}):
            self.assertFalse(launcher.open_window("http://127.0.0.1:1/"))


if __name__ == "__main__":
    unittest.main()
