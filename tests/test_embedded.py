"""PostgreSQL tích hợp (app/embedded_pg.py): tạo dữ liệu lần đầu, bật/tắt, giữ dữ liệu, một cửa sổ,
phần mềm bị tắt ngang, cổng bị chiếm, lỗi giữa chừng không làm mất / hỏng dữ liệu."""
import os
import shutil
import socket
import unittest
import uuid
from pathlib import Path
from unittest import mock

import pg_cluster
from sqlalchemy import text

import launcher
from app import config, database, db, embedded_pg
from app.web import create_app


def bindir():
    found = pg_cluster.find_bindir()
    if found is None or not all((found / f"{t}{embedded_pg.EXE}").is_file() for t in embedded_pg.TOOLS):
        msg = "Không tìm thấy initdb/pg_ctl/postgres/pg_dump/pg_restore (đặt QLCT_PG_BINDIR)"
        if os.environ.get("QLCT_REQUIRE_PG") == "1":
            raise RuntimeError(msg + " — QLCT_REQUIRE_PG=1 nên không được bỏ qua test")
        raise unittest.SkipTest(msg)
    return found


def new_root():
    """Thư mục dữ liệu riêng cho mỗi test. Không đặt trong SANDBOX: SANDBOX tạo bằng mkdtemp, trên Windows +
    Python 3.13 mang ACL chỉ-chủ-sở-hữu mà initdb/postgres (token bị hạ quyền khi chạy bằng tài khoản quản trị)
    không đọc được. pg_cluster.cluster_root() tạo thư mục thường trên Windows."""
    return pg_cluster.cluster_root()


class Base(unittest.TestCase):
    def server(self, root=None):
        srv = embedded_pg.EmbeddedServer(bindir=self.bindir, root=root or self.root)
        self.addCleanup(srv.stop)
        return srv

    def setUp(self):
        self.bindir = bindir()
        self.root = new_root()
        self.addCleanup(pg_cluster.remove_tree, self.root)
        self.addCleanup(self.force_stop)   # chạy TRƯỚC remove_tree: test hỏng cũng không để sót PostgreSQL
        env = mock.patch.dict(os.environ)       # launcher/test đặt PGPASSFILE, QLCT_PG_BIN: trả lại sau test
        env.start()
        self.addCleanup(env.stop)

    def force_stop(self):
        data = self.root / "pgdata"
        if data.exists():
            import subprocess
            subprocess.run([str(self.bindir / f"pg_ctl{embedded_pg.EXE}"), "-D", str(data), "-m", "immediate",
                            "-w", "stop"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=120)

    def engine(self, srv):
        os.environ["PGPASSFILE"] = str(srv.pgpass)
        engine = database.make_engine(srv.settings)
        self.addCleanup(engine.dispose)
        return engine


class LifecycleTests(Base):
    def test_first_start_creates_database_on_localhost_only(self):
        srv = self.server().start()
        self.assertTrue(srv.running())
        self.assertNotEqual(srv.port, 5432)
        self.assertTrue(srv.settings.embedded)
        if os.name != "nt":
            self.assertEqual(srv.pgpass.stat().st_mode & 0o777, 0o600)
        engine = self.engine(srv)
        ready = db.prepare(engine, srv.settings)
        self.assertTrue(ready.ok, ready.detail)
        with engine.connect() as conn:
            self.assertEqual(conn.execute(text("SHOW listen_addresses")).scalar_one(), "127.0.0.1")
            self.assertEqual(conn.execute(text("SELECT current_user")).scalar_one(), srv.settings.user)
            self.assertFalse(conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
                             .scalar_one())
            self.assertEqual(conn.execute(text("SELECT lower('ĐẠT')")).scalar_one(), "đạt")

    def test_data_and_password_survive_restart(self):
        srv = self.server().start()
        engine = self.engine(srv)
        self.assertTrue(db.prepare(engine, srv.settings).ok)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO staff (ma_key, ma, ho_ten, loai) VALUES ('nv1', 'NV1', 'Thử', 'nhan_vien')"))
        engine.dispose()
        pgpass = srv.pgpass.read_bytes()
        srv.stop()
        self.assertFalse(srv.running())

        again = self.server().start()
        self.assertEqual(again.pgpass.read_bytes(), pgpass)
        with self.engine(again).connect() as conn:
            self.assertEqual(conn.execute(text("SELECT ho_ten FROM staff WHERE ma_key = 'nv1'")).scalar_one(), "Thử")

    def test_password_variable_on_machine_is_ignored(self):
        # Máy có sẵn PGPASSWORD (máy build GitHub đặt PGPASSWORD=root; người từng cài công cụ PostgreSQL):
        # libpq ưu tiên biến này hơn pgpass.conf -> trước đây báo sai mật khẩu
        os.environ["PGPASSWORD"] = "mat-khau-cua-may"
        srv = self.server().start()
        embedded_pg.use_env(srv)
        engine = database.make_engine(srv.settings)
        self.addCleanup(engine.dispose)
        self.assertTrue(db.prepare(engine, srv.settings).ok)

    def test_second_window_is_refused_and_first_keeps_running(self):
        first = self.server().start()
        with self.assertRaises(embedded_pg.AlreadyRunning):
            self.server().start()
        self.assertTrue(first.running())
        with self.engine(first).connect() as conn:
            conn.execute(text("SELECT 1"))

    def test_server_left_running_by_crashed_app_is_reused(self):
        crashed = self.server().start()
        port = crashed.port
        crashed._lock.release()                 # như tiến trình bị tắt ngang: khóa mất, PostgreSQL vẫn chạy
        crashed._locked = False
        self.assertTrue(crashed.running())

        srv = self.server().start()
        self.assertEqual(srv.port, port)
        with self.engine(srv).connect() as conn:
            conn.execute(text("SELECT 1"))
        srv.stop()
        self.assertFalse(srv.running())

    def test_port_taken_by_other_program_moves_to_new_port(self):
        srv = self.server().start()
        old = srv.port
        srv.stop()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
            if os.name == "nt":
                other.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            other.bind(("127.0.0.1", old))
            other.listen()
            srv = self.server().start()
            self.assertNotEqual(srv.port, old)
            self.assertEqual(srv._conf_port(), srv.port)
            with self.engine(srv).connect() as conn:
                conn.execute(text("SELECT 1"))


class SafetyTests(Base):
    def test_existing_data_without_password_file_is_never_reinitialised(self):
        srv = self.server().start()
        srv.stop()
        srv.pgpass.unlink()
        before = sorted(p.relative_to(srv.data) for p in srv.data.rglob("*"))
        marker = (srv.data / "PG_VERSION").read_bytes()
        with self.assertRaisesRegex(embedded_pg.EmbeddedError, "KHÔNG tạo lại"):
            self.server().start()
        self.assertEqual((srv.data / "PG_VERSION").read_bytes(), marker)
        self.assertEqual(sorted(p.relative_to(srv.data) for p in srv.data.rglob("*")), before)
        self.assertFalse(srv.running())

    def test_failed_first_setup_leaves_no_partial_data(self):
        srv = self.server()
        with mock.patch.object(embedded_pg.EmbeddedServer, "_write_conf", side_effect=OSError("đĩa đầy")):
            with self.assertRaises(OSError):
                srv.start()
        self.assertFalse(srv.data.exists())
        self.assertFalse(srv.pgpass.exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name != "server.lock"], [])
        again = self.server().start()           # lần sau tạo lại từ đầu bình thường
        self.assertTrue(again.running())

    def test_failure_after_start_stops_server_and_releases_lock(self):
        srv = self.server()
        with mock.patch.object(embedded_pg.EmbeddedServer, "_ensure_database",
                               side_effect=embedded_pg.EmbeddedError("lỗi thử")):
            with self.assertRaisesRegex(embedded_pg.EmbeddedError, "lỗi thử"):
                srv.start()
        self.assertFalse(srv.running())
        self.assertTrue(self.server().start().running())   # khóa đã được nhả

    def test_missing_binaries_reported(self):
        srv = embedded_pg.EmbeddedServer(bindir=None, root=self.root)
        srv.bindir = None
        with self.assertRaisesRegex(embedded_pg.EmbeddedError, "pgsql"):
            srv.start()


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.dir = pg_cluster.SANDBOX / f"mode-{uuid.uuid4().hex[:8]}"
        self.dir.mkdir()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_embedded_by_default(self):
        self.assertTrue(config.use_embedded(self.dir / "khong_co.ini", env={}))
        ini = self.dir / "config.ini"
        ini.write_text("[backup]\ndir = D:\\saoluu\n", encoding="utf-8")
        self.assertTrue(config.use_embedded(ini, env={}))

    def test_external_when_configured(self):
        ini = self.dir / "config.ini"
        ini.write_text("[database]\nport = 5432\n", encoding="utf-8")
        self.assertFalse(config.use_embedded(ini, env={}))
        self.assertFalse(config.use_embedded(self.dir / "khong_co.ini", env={"QLCT_DB_PORT": "5433"}))

    def test_startup_error_shown_on_setup_page(self):
        app = create_app(startup_error=("Không bật được PostgreSQL tích hợp của phần mềm.", "chi tiết lỗi"))
        r = app.test_client().get("/api/status").get_json()
        self.assertEqual((r["ok"], r["code"], r["detail"]), (False, db.EMBEDDED_FAILED, "chi tiết lỗi"))
        self.assertIn("tích hợp", r["message"])

    def test_stopped_embedded_server_message_skips_windows_services(self):
        s = config.DbSettings(port=pg_cluster.free_port(), embedded=True)
        engine = database.make_engine(s)
        self.addCleanup(engine.dispose)
        with mock.patch.object(database, "postgres_services") as services:
            st = database.check_connection(engine, s)
        services.assert_not_called()
        self.assertEqual(st.code, database.SERVER_UNREACHABLE)
        self.assertIn("tích hợp", st.message)


class LauncherTests(Base):
    def test_self_test_runs_full_cycle_in_temp_dir(self):
        before = set(Path(launcher_tempdir()).glob("qlct-selftest-*"))
        launcher.check_embedded(self.bindir)
        self.assertEqual(set(Path(launcher_tempdir()).glob("qlct-selftest-*")), before)
        self.assertNotEqual(os.environ.get("PGPASSFILE"), None)   # giữ giá trị của sandbox
        self.assertTrue(Path(os.environ["PGPASSFILE"]).is_relative_to(pg_cluster.SANDBOX))
        self.assertNotIn("QLCT_PG_BIN", os.environ)

    def test_main_starts_and_stops_embedded_server(self):
        os.environ["QLCT_DATA_DIR"] = str(self.root)
        os.environ["QLCT_PG_BINDIR"] = str(self.bindir)
        seen = {}

        def window(url):
            import urllib.request
            import json
            with urllib.request.urlopen(url + "api/status", timeout=30) as resp:
                seen.update(json.load(resp))
            return True                          # như người dùng đóng cửa sổ

        import logging
        root_log = logging.getLogger()
        handlers = list(root_log.handlers)

        def drop_new_handlers():              # main() gắn handler ghi app.log: đóng lại (Windows giữ file)
            for h in root_log.handlers[:]:
                if h not in handlers:
                    root_log.removeHandler(h)
                    h.close()

        self.addCleanup(drop_new_handlers)
        with mock.patch.object(launcher, "open_window", side_effect=window):
            self.assertIsNone(launcher.main([]))
        self.assertTrue(seen.get("ok"), seen)
        srv = self.server()
        self.assertFalse(srv.running())          # đóng phần mềm -> PostgreSQL tắt
        self.assertTrue(srv._lock.acquire())     # và khóa được nhả
        srv._lock.release()

    def test_main_second_window_shows_message_and_exits(self):
        os.environ["QLCT_DATA_DIR"] = str(self.root)
        os.environ["QLCT_PG_BINDIR"] = str(self.bindir)
        first = self.server().start()
        with mock.patch.object(launcher, "show_message") as msg, \
                mock.patch.object(launcher.Server, "first_free", side_effect=AssertionError("không được mở")):
            self.assertEqual(launcher.main([]), 0)
        self.assertIn("cửa sổ khác", msg.call_args[0][0])
        self.assertTrue(first.running())


class CommandLineTests(Base):
    """python -m app.backup / app.migrate_sqlite với PostgreSQL tích hợp: bật khi chạy lệnh, tắt khi xong."""

    def setUp(self):
        super().setUp()
        os.environ["QLCT_DATA_DIR"] = str(self.root)
        os.environ["QLCT_PG_BINDIR"] = str(self.bindir)
        os.environ["QLCT_BACKUP_DIR"] = str(self.root / "backups")

    def test_backup_cli_starts_and_stops_embedded_server(self):
        import io
        from app import backup
        opened = self.server().start()           # phần mềm đã mở ít nhất một lần: đã có bảng
        engine = self.engine(opened)
        self.assertTrue(db.prepare(engine, opened.settings).ok)
        engine.dispose()
        opened.stop()
        os.environ.pop("PGPASSFILE")
        out = io.StringIO()
        self.assertEqual(backup.main(["create"], out=out), 0, out.getvalue())
        self.assertIn("Đã tạo backup", out.getvalue())
        self.assertEqual(len(list((self.root / "backups").glob("*.dump"))), 1)
        self.assertFalse(self.server().running())
        self.assertNotIn("PGPASSFILE", os.environ)   # biến môi trường được trả lại như trước khi chạy lệnh

    def test_cli_refuses_while_app_is_open(self):
        import io
        from app import backup
        app_open = self.server().start()
        out = io.StringIO()
        self.assertEqual(backup.main(["create"], out=out), 2)
        self.assertIn("Đóng phần mềm", out.getvalue())
        self.assertTrue(app_open.running())


def launcher_tempdir():
    import tempfile
    return tempfile.gettempdir()


if __name__ == "__main__":
    unittest.main()
