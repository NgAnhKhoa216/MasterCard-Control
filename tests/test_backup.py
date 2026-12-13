"""Sao lưu / khôi phục (app/backup.py) và tự backup trước khi nhập Excel — trên PostgreSQL thật."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
from sqlalchemy import text

from app import backup, config, services
from app.backup import BackupError
from app.web import create_app

import test_app  # dùng chung cluster tạm, pgpass, QLCT_PG_BIN, QLCT_BACKUP_DIR
from test_app import new_database


def setUpModule():
    test_app.setUpModule()


def tearDownModule():
    test_app.tearDownModule()


def separate_connection(settings):
    """Kết nối riêng (NullPool) để giữ khóa trong test: không mượn từ engine mà restore_backup sẽ dispose()
    (kết nối đang mượn từ pool đã dispose chỉ được đóng khi thu gom rác -> ResourceWarning)."""
    from sqlalchemy.pool import NullPool
    from app import database
    engine = database.make_engine(settings, poolclass=NullPool)
    return engine, engine.connect()


def minimal_xlsx():
    """File Excel đúng mẫu nhưng không có dòng dữ liệu nào."""
    wb = openpyxl.Workbook()
    wb.active.title = "DBT-2026"
    wb.create_sheet("MasterCard")
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.settings = new_database()
        self.dir = Path(tempfile.mkdtemp(dir=Path(os.environ["QLCT_BACKUP_DIR"]).parent))
        with self.engine.begin() as c:
            services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 3_000_000_000, "nhan_vien": "Trung Sơn - CN10"})
            services.add_transfer(c, {"ngay": "2026-12-02", "so_tien": 250, "nhan_vien": "A1"})
            services.save_cash(c, "2026-12-01", {"500000": 2}, 7000, "ghi chú")
            services.save_mastercard(c, "2026-12-01", {"tong": 100, "phi_phuc_vu": 3})
            services.add_advance(c, {"ngay": "2026-12-01", "noi_dung": "Mua đá", "so_tien": 50})

    def tearDown(self):
        self.engine.dispose()

    def backup(self, reason="thu_cong"):
        return backup.create_backup(self.engine, self.settings, reason, self.dir)

    def restore(self, path, confirm=True):
        return backup.restore_backup(self.engine, self.settings, path, confirm=confirm, directory=self.dir)

    def scalar(self, sql):
        with self.engine.connect() as c:
            return c.execute(text(sql)).scalar()

    def snapshot(self):
        with self.engine.connect() as c:
            return services.report(c), services.list_transfers(c), services.list_staff(c)

    def test_create_backup_writes_verified_file_and_stats(self):
        info = self.backup()
        self.assertTrue(info.path.is_file())
        self.assertEqual([p.name for p in self.dir.iterdir() if p.suffix == ".partial"], [])
        meta = json.loads(info.path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(meta["counts"]["transfers"], 2)
        self.assertEqual(meta["totals"]["transfers.so_tien"], 3_000_000_250)
        self.assertEqual(meta["schema"], "0001")
        self.assertEqual(meta["sha256"], backup.sha256(info.path))
        tools = backup.find_tools(self.engine)
        self.assertEqual(backup.verify_backup(info.path, tools).counts["advances"], 1)
        self.assertEqual([b.name for b in backup.list_backups(self.dir)], [info.name])

    def test_restore_brings_back_exact_data(self):
        before = self.snapshot()
        info = self.backup()
        with self.engine.begin() as c:  # thay đổi sau khi backup
            c.execute(text("DELETE FROM transfers WHERE so_tien = 250"))
            services.add_transfer(c, {"ngay": "2026-12-05", "so_tien": 999})
            services.upsert_staff(c, "Moi", "Mới", config.LOAI_NHAN_VIEN)
        changed = self.snapshot()

        self.restore(info.path, confirm=False)  # chỉ kiểm tra: không đổi gì
        self.assertEqual(self.snapshot(), changed)

        result = self.restore(info.path)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(result.schema_state, "current")
        # Bản "trước khi khôi phục" giữ đúng trạng thái đã thay đổi
        self.assertEqual(result.safety_backup.reason, "truoc_khoi_phuc")
        self.assertEqual(result.safety_backup.totals["transfers.so_tien"], 3_000_000_999)
        # sequence trở về đúng lúc backup: id mới lớn hơn mọi id đang có, không trùng
        with self.engine.begin() as c:
            new_id = services.add_transfer(c, {"ngay": "2026-12-06", "so_tien": 1})
        self.assertGreater(new_id, self.scalar("SELECT max(id) FROM transfers WHERE id <> %d" % new_id))

    def test_failed_restore_leaves_database_unchanged(self):
        info = self.backup()
        with self.engine.begin() as c:
            services.add_transfer(c, {"ngay": "2026-12-05", "so_tien": 999})
        changed = self.snapshot()
        other, blocker = separate_connection(self.settings)
        self.addCleanup(other.dispose)
        try:
            tx = blocker.begin()
            blocker.execute(text("SELECT count(*) FROM transfers"))  # giữ khóa: DROP TABLE phải chờ
            with mock.patch.object(backup, "RESTORE_LOCK_WAIT", 0.5):
                with self.assertRaisesRegex(backup.RestoreRolledBack,
                                            "đang được dùng[\\s\\S]*KHÔNG thay đổi.*bảng vẫn là bảng cũ"):
                    self.restore(info.path)
            tx.rollback()
        finally:
            blocker.close()
        self.assertEqual(self.snapshot(), changed)
        reasons = sorted(b.reason for b in backup.list_backups(self.dir))
        self.assertEqual(reasons, ["thu_cong", "truoc_khoi_phuc"])  # đã backup trước khi thử khôi phục

    def test_tampered_or_foreign_files_are_rejected(self):
        tools = backup.find_tools(self.engine)
        info = self.backup()
        data = bytearray(info.path.read_bytes())
        data[len(data) // 2] ^= 0xFF
        info.path.write_bytes(bytes(data))
        with self.assertRaisesRegex(BackupError, "sha256"):
            self.restore(info.path)
        junk = self.dir / "rac.dump"
        junk.write_bytes(b"khong phai file dump")
        with self.assertRaises(BackupError):
            backup.verify_backup(junk, tools)
        # File dump của database khác (không có bảng của phần mềm)
        test_app.cluster.admin("CREATE DATABASE qlct_khac OWNER qlct_app")
        other = config.DbSettings(port=self.settings.port, dbname="qlct_khac", user=self.settings.user)
        foreign = self.dir / "khac.dump"
        backup._run([tools["pg_dump"], "-Fc", *backup._conn_args(other), "-d", "qlct_khac", "-f", foreign], "dump")
        with self.assertRaisesRegex(BackupError, "Thiếu file khac.json"):  # mặc định: bắt buộc có .json
            backup.verify_backup(foreign, tools)
        with self.assertRaisesRegex(BackupError, "thiếu bảng"):  # kể cả khi cho phép thiếu .json
            backup.verify_backup(foreign, tools, allow_no_metadata=True)
        self.assertEqual(self.scalar("SELECT count(*) FROM transfers"), 2)

    def test_old_tools_are_refused_with_hint(self):
        with mock.patch.object(backup, "tool_major", return_value=12), \
                mock.patch.object(backup.shutil, "which", return_value=None):
            with self.assertRaisesRegex(BackupError, "pg_bin"):
                backup.find_tools(self.engine)

    def test_resolve_name_blocks_other_paths(self):
        info = self.backup()
        self.assertEqual(backup.resolve_name(info.name, self.dir), info.path)
        for bad in ("../x.dump", "a/b.dump", "x.txt", "", None, "khong_co.dump"):
            with self.assertRaises(BackupError, msg=repr(bad)):
                backup.resolve_name(bad, self.dir)


class BackupApiTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.settings = new_database()
        self.dir = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {"QLCT_BACKUP_DIR": str(self.dir)})
        self.env.start()
        self.client = create_app(self.engine, self.settings).test_client()

    def tearDown(self):
        self.env.stop()
        self.engine.dispose()

    def test_import_makes_backup_first_and_can_be_undone(self):
        self.client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 1000, "nhan_vien": "X1"})
        r = self.client.post("/api/import", data={"file": (minimal_xlsx(), "rong.xlsx")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        name = r.get_json()["backup"]
        self.assertIn("truoc_nhap_excel", name)
        self.assertEqual(self.client.get("/api/transfers").get_json()["so_luong"], 0)  # nhập đã thay dữ liệu

        items = self.client.get("/api/backups").get_json()["items"]
        self.assertEqual(items[0]["counts"]["transfers"], 1)

        r = self.client.post("/api/backups/restore", json={"name": name})
        self.assertEqual(r.status_code, 400)  # chưa xác nhận
        self.assertEqual(self.client.get("/api/transfers").get_json()["so_luong"], 0)
        r = self.client.post("/api/backups/restore", json={"name": name, "confirm": True})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        self.assertIn("truoc_khoi_phuc", r.get_json()["safety_backup"])
        self.assertEqual(self.client.get("/api/transfers").get_json()["tong"], 1000)

    def test_import_refused_when_backup_fails(self):
        self.client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 1000})
        with mock.patch.object(backup, "find_tools", side_effect=BackupError("không có pg_dump")):
            r = self.client.post("/api/import", data={"file": (minimal_xlsx(), "rong.xlsx")},
                                 content_type="multipart/form-data")
        self.assertEqual(r.status_code, 500)
        self.assertIn("CHƯA nhập", r.get_json()["error"])
        self.assertEqual(self.client.get("/api/transfers").get_json()["so_luong"], 1)

    def test_manual_backup_and_bad_names(self):
        r = self.client.post("/api/backups")
        self.assertEqual(r.status_code, 201)
        self.assertIn("thu_cong", r.get_json()["name"])
        r = self.client.post("/api/backups/restore", json={"name": "../../etc/passwd.dump", "confirm": True})
        self.assertEqual(r.status_code, 500)
        self.assertIn("không hợp lệ", r.get_json()["error"])

    def test_backup_list_works_while_database_is_down(self):
        down = config.DbSettings(port=test_app.free_port(), dbname="x", user="qlct_app")
        from app import database
        client = create_app(database.make_engine(down), down).test_client()
        self.assertEqual(client.get("/api/backups").status_code, 200)
        self.assertEqual(client.get("/api/transfers").status_code, 503)


class CliTests(unittest.TestCase):
    def test_cli_create_list_verify_restore(self):
        engine, settings = new_database()
        directory = Path(tempfile.mkdtemp())
        try:
            with mock.patch.object(config, "use_embedded", return_value=False), \
                    mock.patch.object(config, "load_db_settings", return_value=settings), \
                    mock.patch.dict(os.environ, {"QLCT_BACKUP_DIR": str(directory)}):
                out = io.StringIO()
                self.assertEqual(backup.main(["create"], out=out), 0)
                path = next(directory.glob("*.dump"))
                self.assertEqual(backup.main(["list"], out=out), 0)
                self.assertEqual(backup.main(["verify", str(path)], out=out), 0)
                self.assertEqual(backup.main(["restore", str(path)], out=out), 0)
                self.assertIn("CHƯA khôi phục", out.getvalue())
                self.assertEqual(backup.main(["restore", str(path), "--confirm"], out=out), 0)
                self.assertIn("ĐÃ KHÔI PHỤC", out.getvalue())
                self.assertEqual(backup.main(["verify", str(directory / "khong_co.dump")], out=out), 1)
        finally:
            engine.dispose()


# ---------- Sửa theo review Codex (Phase 5) ----------
def restore_sessions(engine):
    with engine.connect() as c:
        return c.execute(text("SELECT count(*) FROM pg_stat_activity "
                              "WHERE application_name LIKE 'qlct_restore_%'")).scalar()


class PopenRecorder:
    """Bọc subprocess.Popen thật, ghi lại các tiến trình pg_restore khôi phục (có --clean)."""

    def __init__(self):
        self.real = backup.subprocess.Popen
        self.restores = []

    def __call__(self, args, *a, **kw):
        proc = self.real(args, *a, **kw)
        if "--clean" in [str(x) for x in args]:
            self.restores.append(proc)
        return proc


class RestoreOutcomeTests(unittest.TestCase):
    """Kết quả khôi phục xác định bằng bằng chứng: COMPLETED / ROLLED_BACK / UNKNOWN."""

    def setUp(self):
        self.engine, self.settings = new_database()
        self.dir = Path(tempfile.mkdtemp())
        with self.engine.begin() as c:
            services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 1000, "nhan_vien": "A1"})
        self.info = backup.create_backup(self.engine, self.settings, "goc", self.dir)
        with self.engine.begin() as c:  # dữ liệu hiện tại khác bản backup
            services.add_transfer(c, {"ngay": "2026-12-02", "so_tien": 777})
        self.before = self.state()
        self.recorder = PopenRecorder()
        patches = [mock.patch.object(backup.subprocess, "Popen", self.recorder),
                   mock.patch.object(backup, "SESSION_GONE_WAIT", 1.0)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.engine.dispose()

    def state(self):
        with self.engine.connect() as c:
            return backup._table_oids(c), c.execute(text("SELECT count(*), sum(so_tien) FROM transfers")).one()

    def restore(self):
        return backup.restore_backup(self.engine, self.settings, self.info.path, confirm=True, directory=self.dir)

    def assert_reaped(self):
        for proc in self.recorder.restores:
            self.assertIsNotNone(proc.returncode, "pg_restore chưa được thu hồi")
        self.assertEqual(restore_sessions(self.engine), 0)

    def hold_lock(self):
        other, blocker = separate_connection(self.settings)
        tx = blocker.begin()
        blocker.execute(text("SELECT count(*) FROM transfers"))  # ACCESS SHARE: DROP TABLE phải chờ
        self.addCleanup(other.dispose)
        self.addCleanup(blocker.close)
        self.addCleanup(tx.rollback)

    def test_completed(self):
        result = self.restore()
        self.assertEqual((result.outcome, result.content_verified), (backup.COMPLETED, True))
        oids, agg = self.state()
        self.assertEqual(tuple(agg), (1, 1000))
        self.assertTrue(all(oids[t] != self.before[0][t] for t in backup.REQUIRED_IN_DUMP))
        self.assert_reaped()

    def test_watch_connection_failure_before_start_never_runs_pg_restore(self):  # R1
        with mock.patch.object(backup, "_table_oids", side_effect=RuntimeError("không kết nối được")):
            with self.assertRaisesRegex(backup.RestoreRolledBack, "pg_restore chưa được chạy"):
                self.restore()
        self.assertEqual(self.recorder.restores, [])
        self.assertEqual(self.state(), self.before)

    def test_watcher_failure_mid_restore_is_rolled_back_with_evidence(self):  # R2
        self.hold_lock()
        calls = {"n": 0}

        def flaky(conn, appname):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise RuntimeError("mất kết nối canh")
            return None

        with mock.patch.object(backup, "_lock_waiter_pid", side_effect=flaky):
            with self.assertRaises(backup.RestoreRolledBack) as ctx:
                self.restore()
        self.assertIn("mất kết nối canh", str(ctx.exception))
        self.assertIn("các bảng vẫn là bảng cũ", str(ctx.exception))
        self.assertEqual(len(self.recorder.restores), 1)
        self.assert_reaped()
        self.assertEqual(self.state(), self.before)

    def test_watcher_failure_after_commit_is_reported_completed(self):  # R3 (race)
        def wait_then_fail(conn, appname):
            # pg_restore chạy xong (commit, thoát) rồi việc canh mới lỗi
            for _ in range(200):
                if not conn.execute(text("SELECT 1 FROM pg_stat_activity WHERE application_name = :a"),
                                    {"a": appname}).first():
                    break
                conn.rollback()
                import time
                time.sleep(0.05)
            raise RuntimeError("canh lỗi sau khi pg_restore đã xong")

        with mock.patch.object(backup, "_lock_waiter_pid", side_effect=wait_then_fail):
            result = self.restore()
        self.assertEqual(result.outcome, backup.COMPLETED)
        self.assertEqual(tuple(self.state()[1]), (1, 1000))
        self.assert_reaped()

    def test_keyboard_interrupt_is_reraised_after_cleanup_and_assessment(self):
        self.hold_lock()
        with mock.patch.object(backup, "_lock_waiter_pid", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt) as ctx:
                self.restore()
        notes = "\n".join(getattr(ctx.exception, "__notes__", []))
        self.assertIn("KHÔNG thay đổi", notes)
        self.assert_reaped()
        self.assertEqual(self.state(), self.before)

    def test_missing_evidence_is_unknown_not_unchanged(self):  # R6
        real = backup._table_oids
        calls = {"n": 0}

        def oids(conn):
            calls["n"] += 1
            if calls["n"] == 1:
                return real(conn)
            raise RuntimeError("database không trả lời")

        with mock.patch.object(backup, "_table_oids", side_effect=oids):
            with self.assertRaises(backup.RestoreOutcomeUnknown) as ctx:
                self.restore()
        msg = str(ctx.exception)
        self.assertNotIn("KHÔNG thay đổi", msg)
        self.assertIn("truoc_khoi_phuc", msg)
        self.assert_reaped()

    def test_session_not_confirmed_gone_is_unknown(self):  # R7
        with mock.patch.object(backup, "_ensure_session_gone", return_value=False):
            with self.assertRaisesRegex(backup.RestoreOutcomeUnknown, "chưa kết thúc"):
                self.restore()

    def test_stats_mismatch_after_commit_is_unknown_and_says_changed(self):  # R8
        meta_path = self.info.path.with_suffix(".json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["counts"]["transfers"] += 1  # .json vẫn đúng cấu trúc, sha256 của .dump vẫn đúng
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        with self.assertRaisesRegex(backup.RestoreOutcomeUnknown, "ĐÃ thay đổi"):
            self.restore()

    def test_partial_oid_change_is_unknown(self):  # R9
        real = backup._table_oids
        first = {}

        def oids(conn):
            got = real(conn)
            if not first:
                first.update(got)
                return got
            return dict(got, staff=first["staff"])

        with mock.patch.object(backup, "_table_oids", side_effect=oids):
            with self.assertRaisesRegex(backup.RestoreOutcomeUnknown, "một phần"):
                self.restore()

    def test_oids_cover_seven_tables_in_public_schema_only(self):
        with self.engine.begin() as c:
            c.execute(text("CREATE SCHEMA khac"))
            c.execute(text("CREATE TABLE khac.transfers (x int)"))
            oids = backup._table_oids(c)
            public = c.execute(text("SELECT 'public.transfers'::regclass::oid::bigint")).scalar()
        self.assertEqual(set(oids), set(backup.REQUIRED_IN_DUMP))
        self.assertEqual(oids["transfers"], public)

    @unittest.skipIf(os.name == "nt", "SIGTERM chỉ bỏ qua được trên POSIX")
    def test_stop_process_escalates_to_kill_and_reaps(self):  # R5
        import subprocess
        import sys
        import time
        proc = subprocess.Popen(
            [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                   "print('ready', flush=True); time.sleep(60)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        started = time.monotonic()
        with mock.patch.object(backup, "STOP_WAIT", 0.5):
            backup._stop_process(proc)
        self.assertEqual(proc.returncode, -9)
        self.assertLess(time.monotonic() - started, 5)


class MetadataValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.settings = new_database()
        cls.tools = backup.find_tools(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.info = backup.create_backup(self.engine, self.settings, "m", self.dir)
        self.meta_path = self.info.path.with_suffix(".json")
        self.meta = json.loads(self.meta_path.read_text(encoding="utf-8"))

    def write(self, meta):
        self.meta_path.write_text(json.dumps(meta) if not isinstance(meta, str) else meta, encoding="utf-8")

    def refused(self, allow=False):
        with self.assertRaises(BackupError) as ctx:
            backup.verify_backup(self.info.path, self.tools, allow_no_metadata=allow)
        return str(ctx.exception)

    def test_generated_metadata_is_complete(self):
        self.assertEqual(set(self.meta), {"format", "created", "reason", "dbname", "schema", "size", "sha256",
                                          "counts", "totals"})
        self.assertEqual(self.meta["format"], 1)
        self.assertEqual(set(self.meta["totals"]), set(backup.TOTAL_KEYS))
        self.assertTrue(backup.verify_backup(self.info.path, self.tools).has_metadata)

    def test_missing_metadata_refused_unless_cli_opt_in(self):  # M1 + phần hàm của M2
        self.meta_path.unlink()
        self.assertIn("Thiếu file", self.refused())
        with self.assertRaisesRegex(BackupError, "Thiếu file"):
            backup.restore_backup(self.engine, self.settings, self.info.path, confirm=True, directory=self.dir)
        info = backup.verify_backup(self.info.path, self.tools, allow_no_metadata=True)
        self.assertFalse(info.has_metadata)

    def test_malformed_metadata_refused_even_with_opt_in(self):  # M3
        for bad in ("{", "[1, 2]", '"chuoi"'):
            self.write(bad)
            self.assertIn("bị hỏng", self.refused(allow=True), bad)

    def test_each_required_field(self):  # M4
        for key in ("format", "sha256", "size", "schema", "counts", "totals"):
            with self.subTest(key=key):
                self.write({k: v for k, v in self.meta.items() if k != key})
                self.assertIn(key, self.refused(allow=True))

    def test_wrong_types_and_values(self):  # M5 + M6
        def counts(**kw):
            return dict(self.meta, counts=dict(self.meta["counts"], **kw))
        cases = {
            "format bool": dict(self.meta, format=True),
            "format 2": dict(self.meta, format=2),
            "sha256 hoa": dict(self.meta, sha256=self.meta["sha256"].upper()),
            "size chữ": dict(self.meta, size="1"),
            "count bool": counts(transfers=True),
            "count âm": counts(transfers=-1),
            "count chữ": counts(transfers="2"),
            "count thừa bảng": counts(bang_la=0),
            "count thiếu bảng": dict(self.meta, counts={k: v for k, v in self.meta["counts"].items()
                                                        if k != "staff"}),
            "totals thiếu": dict(self.meta, totals={k: v for k, v in self.meta["totals"].items()
                                                    if k != "advances.so_tien"}),
            "totals chữ": dict(self.meta, totals=dict(self.meta["totals"], **{"transfers.so_tien": "0"})),
            "schema rỗng": dict(self.meta, schema=""),
            "created số": dict(self.meta, created=1),
        }
        for name, meta in cases.items():
            with self.subTest(name):
                self.write(meta)
                self.refused(allow=True)

    def test_size_and_sha_mismatch(self):  # M7
        self.write(dict(self.meta, size=self.meta["size"] + 1))
        self.assertIn("kích thước", self.refused())
        self.write(dict(self.meta, sha256="0" * 64))
        self.assertIn("sha256", self.refused())

    def test_list_marks_invalid_metadata(self):
        self.write(dict(self.meta, format=9))
        self.assertFalse(backup.list_backups(self.dir)[0].has_metadata)


class PublishOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.settings = new_database()

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def test_failed_final_publish_leaves_nothing(self):  # P1
        directory = Path(tempfile.mkdtemp())
        with mock.patch.object(backup, "_publish_no_clobber", side_effect=OSError("ổ đầy")):
            with self.assertRaisesRegex(BackupError, "ổ đầy"):
                backup.create_backup(self.engine, self.settings, "x", directory)
        self.assertEqual(list(directory.iterdir()), [])
        self.assertEqual(backup.list_backups(directory), [])

    def test_json_is_complete_before_dump_appears(self):
        directory = Path(tempfile.mkdtemp())
        seen = {}
        real = backup._publish_no_clobber

        def publish(src, dst):
            meta = json.loads(Path(dst).with_suffix(".json").read_text(encoding="utf-8"))
            seen["json_complete"] = not backup._meta_problems(meta)
            seen["dump_absent"] = not Path(dst).exists()
            return real(src, dst)

        with mock.patch.object(backup, "_publish_no_clobber", side_effect=publish):
            backup.create_backup(self.engine, self.settings, "x", directory)
        self.assertEqual(seen, {"json_complete": True, "dump_absent": True})

    def test_reserve_skips_names_in_use(self):  # P2
        from datetime import datetime as real_datetime
        directory = Path(tempfile.mkdtemp())
        (directory / "qlct_20261213_100000_x.json").write_text("{}", encoding="utf-8")   # .json lẻ
        (directory / "qlct_20261213_100000_x_1.dump").write_bytes(b"cu")               # .dump lẻ
        with mock.patch.object(backup, "datetime") as dt:
            dt.now.return_value = real_datetime(2026, 12, 13, 10, 0, 0)
            path, meta = backup._reserve(directory, "x")
        self.assertEqual(path.name, "qlct_20261213_100000_x_2.dump")
        self.assertTrue(meta.exists())
        self.assertEqual((directory / "qlct_20261213_100000_x_1.dump").read_bytes(), b"cu")  # không bị đụng

    def test_publish_never_overwrites(self):
        directory = Path(tempfile.mkdtemp())
        src, dst = directory / "moi.partial", directory / "a.dump"
        src.write_bytes(b"moi")
        dst.write_bytes(b"cua-lan-khac")
        with self.assertRaises(FileExistsError):
            backup._publish_no_clobber(src, dst)
        self.assertEqual(dst.read_bytes(), b"cua-lan-khac")
        self.assertTrue(src.exists())


FIXED_NOW = (2026, 12, 13, 10, 0, 0)


class ConcurrentBackupTests(unittest.TestCase):
    """Hai lần backup cùng lý do, cùng một giây, chạy song song (đồng bộ bằng Barrier/Event, không sleep)."""

    @classmethod
    def setUpClass(cls):
        cls.engine, cls.settings = new_database()
        with cls.engine.begin() as c:
            services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 1234, "nhan_vien": "A1"})

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        from datetime import datetime as real_datetime
        self.dir = Path(tempfile.mkdtemp())
        p = mock.patch.object(backup, "datetime")
        dt = p.start()
        self.addCleanup(p.stop)
        dt.now.return_value = real_datetime(*FIXED_NOW)  # cùng một giây -> cùng tên gốc
        self.tools = backup.find_tools(self.engine)

    def run_two(self, both_dumping, extra_dump=None, publish=None):
        """Chạy backup ở 2 luồng A, B. both_dumping: Barrier giữ cả hai ở pg_dump (cả hai đã giữ chỗ tên)."""
        import threading
        results, errors = {}, {}
        real_run, real_publish = backup._run, backup._publish_no_clobber

        def run(args, what, extra_env=None):
            if "-Fc" in [str(a) for a in args]:
                both_dumping.wait(timeout=60)
                if extra_dump:
                    extra_dump(threading.current_thread().name)
            return real_run(args, what, extra_env)

        def pub(src, dst):
            if publish:
                publish(threading.current_thread().name)
            return real_publish(src, dst)

        def worker():
            name = threading.current_thread().name
            try:
                results[name] = backup.create_backup(self.engine, self.settings, "x", self.dir, self.tools)
            except BaseException as exc:  # noqa: BLE001
                errors[name] = exc
            finally:
                done[name].set()

        done = {"A": threading.Event(), "B": threading.Event()}
        with mock.patch.object(backup, "_run", side_effect=run), \
                mock.patch.object(backup, "_publish_no_clobber", side_effect=pub):
            threads = [threading.Thread(target=worker, name=n) for n in ("A", "B")]
            self.done = done
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=120)
                self.assertFalse(t.is_alive(), "luồng backup bị treo")
        return results, errors

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    def assert_valid(self, info):
        self.assertTrue(info.path.is_file())
        self.assertTrue(backup.verify_backup(info.path, self.tools).has_metadata)

    def test_both_succeed_with_distinct_files(self):
        import threading
        results, errors = self.run_two(threading.Barrier(2))
        self.assertEqual(errors, {})
        names = {results["A"].name, results["B"].name}
        self.assertEqual(names, {"qlct_20261213_100000_x.dump", "qlct_20261213_100000_x_1.dump"})
        self.assertEqual(self.files(), sorted(names | {n.replace(".dump", ".json") for n in names}))
        for info in results.values():
            self.assert_valid(info)
            meta = json.loads(info.path.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(meta["sha256"], backup.sha256(info.path))  # mỗi .json đúng với .dump của nó
        # Cả hai khôi phục được
        for info in results.values():
            r = backup.restore_backup(self.engine, self.settings, info.path, confirm=True,
                                      directory=Path(tempfile.mkdtemp()), tools=self.tools)
            self.assertEqual(r.outcome, backup.COMPLETED)

    def test_failure_at_publish_after_other_succeeded_does_not_touch_its_files(self):
        import threading

        def publish(name):
            if name == "A":  # A chỉ thất bại SAU KHI B đã công bố xong
                self.assertTrue(self.done["B"].wait(timeout=60))
                raise OSError("ổ đầy (giả lập)")

        results, errors = self.run_two(threading.Barrier(2), publish=publish)
        self.assertIsInstance(errors.get("A"), BackupError)
        self.assertNotIn("B", errors)
        b = results["B"]
        self.assertEqual(self.files(), sorted([b.name, b.path.with_suffix(".json").name]))
        self.assert_valid(b)
        r = backup.restore_backup(self.engine, self.settings, b.path, confirm=True,
                                  directory=Path(tempfile.mkdtemp()), tools=self.tools)
        self.assertEqual(r.outcome, backup.COMPLETED)

    def test_failure_at_dump_after_other_succeeded_does_not_touch_its_files(self):
        import threading

        def dump(name):
            if name == "A":
                self.assertTrue(self.done["B"].wait(timeout=60))
                raise BackupError("pg_dump lỗi (giả lập)")

        results, errors = self.run_two(threading.Barrier(2), extra_dump=dump)
        self.assertIsInstance(errors.get("A"), BackupError)
        b = results["B"]
        self.assertEqual(self.files(), sorted([b.name, b.path.with_suffix(".json").name]))
        self.assert_valid(b)

    def test_reserve_is_exclusive_under_contention(self):
        import threading
        n = 8
        gate = threading.Barrier(n)
        got, lock = [], threading.Lock()

        def worker():
            gate.wait(timeout=30)
            path, _meta = backup._reserve(self.dir, "x")
            with lock:
                got.append(path.name)

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(got), n)
        self.assertEqual(len(set(got)), n)  # không có hai lần giữ cùng một tên
        self.assertEqual(sorted(p.name for p in self.dir.glob("*.json")),
                         sorted(g.replace(".dump", ".json") for g in got))


class ImportLockAndBusyTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.settings = new_database()
        self.dir = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {"QLCT_BACKUP_DIR": str(self.dir)})
        self.env.start()
        self.client = create_app(self.engine, self.settings).test_client()
        self.client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 1000})

    def tearDown(self):
        self.env.stop()
        self.engine.dispose()

    def import_empty(self):
        return self.client.post("/api/import", data={"file": (minimal_xlsx(), "rong.xlsx")},
                                content_type="multipart/form-data")

    def test_writers_are_blocked_between_backup_and_import(self):  # I1
        real = backup.create_backup
        blocked = {}

        def backup_while_someone_writes(*a, **kw):
            with self.engine.connect() as other:
                other.execute(text("SET lock_timeout = '200ms'"))
                try:
                    other.execute(text("INSERT INTO transfers (ngay, so_tien) VALUES ('2026-12-03', 5)"))
                    other.commit()
                    blocked["ok"] = False
                except Exception as exc:  # noqa: BLE001
                    blocked["ok"] = getattr(getattr(exc, "orig", None), "sqlstate", None) == "55P03"
                    other.rollback()
            return real(*a, **kw)

        with mock.patch.object(backup, "create_backup", side_effect=backup_while_someone_writes):
            r = self.import_empty()
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        self.assertTrue(blocked["ok"], "ghi chen vào lúc đang backup/nhập lẽ ra phải bị chặn")
        self.assertEqual(backup.list_backups(self.dir)[0].counts["transfers"], 1)

    def test_import_returns_busy_when_tables_are_locked(self):  # I2
        blocker = self.engine.connect()
        tx = blocker.begin()
        blocker.execute(text("INSERT INTO transfers (ngay, so_tien) VALUES ('2026-12-04', 9)"))  # giữ khóa ghi
        try:
            with mock.patch("app.web.IMPORT_LOCK_TIMEOUT", "200ms"):
                r = self.import_empty()
        finally:
            tx.rollback()
            blocker.close()
        self.assertEqual(r.status_code, 503)
        self.assertIn("đang bận", r.get_json()["error"])
        self.assertEqual(backup.list_backups(self.dir), [])
        self.assertEqual(self.client.get("/api/transfers").get_json()["so_luong"], 1)
        self.assertTrue(self.client.get("/api/status").get_json()["ok"])  # không bị coi là mất kết nối

    def test_deadlock_returns_busy_and_rolls_back(self):  # 40P01
        import psycopg
        from sqlalchemy.exc import OperationalError
        dead = OperationalError("UPDATE ...", {}, psycopg.errors.DeadlockDetected("deadlock detected"))
        real = services.add_transfer

        def write_then_deadlock(conn, data):
            real(conn, data)
            raise dead

        with mock.patch.object(services, "add_transfer", side_effect=write_then_deadlock):
            r = self.client.post("/api/transfers", json={"ngay": "2026-12-05", "so_tien": 3})
        self.assertEqual(r.status_code, 503)
        self.assertIn("đang bận", r.get_json()["error"])
        self.assertEqual(self.client.get("/api/transfers").get_json()["so_luong"], 1)  # phần đã ghi bị hủy
        self.assertTrue(self.client.get("/api/status").get_json()["ok"])


class RestoreApiOutcomeTests(unittest.TestCase):  # R10 + M8
    def setUp(self):
        self.engine, self.settings = new_database()
        self.dir = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {"QLCT_BACKUP_DIR": str(self.dir)})
        self.env.start()
        self.client = create_app(self.engine, self.settings).test_client()
        self.name = self.client.post("/api/backups").get_json()["name"]

    def tearDown(self):
        self.env.stop()
        self.engine.dispose()

    def restore(self, **extra):
        return self.client.post("/api/backups/restore", json={"name": self.name, "confirm": True, **extra})

    def test_completed_response(self):
        d = self.restore().get_json()
        self.assertEqual((d["outcome"], d["content_verified"]), ("completed", True))

    def test_rolled_back_response(self):
        other, blocker = separate_connection(self.settings)
        self.addCleanup(other.dispose)
        tx = blocker.begin()
        blocker.execute(text("SELECT count(*) FROM transfers"))
        try:
            with mock.patch.object(backup, "RESTORE_LOCK_WAIT", 0.5):
                r = self.restore()
        finally:
            tx.rollback()
            blocker.close()
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.get_json()["outcome"], "rolled_back")

    def test_unknown_response(self):
        with mock.patch.object(backup, "_ensure_session_gone", return_value=False):
            r = self.restore()
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.get_json()["outcome"], "unknown")
        self.assertNotIn("KHÔNG thay đổi", r.get_json()["error"])

    def test_api_never_skips_metadata(self):  # M8
        (self.dir / self.name).with_suffix(".json").unlink()
        r = self.restore(allow_no_metadata=True)
        self.assertEqual(r.status_code, 500)
        self.assertIn("Thiếu file", r.get_json()["error"])


class CliNoMetadataTests(unittest.TestCase):  # M2
    def test_cli_opt_in_restores_with_warning(self):
        engine, settings = new_database()
        directory = Path(tempfile.mkdtemp())
        try:
            info = backup.create_backup(engine, settings, "x", directory)
            info.path.with_suffix(".json").unlink()
            with mock.patch.object(config, "use_embedded", return_value=False), \
                    mock.patch.object(config, "load_db_settings", return_value=settings), \
                    mock.patch.dict(os.environ, {"QLCT_BACKUP_DIR": str(directory)}):
                out = io.StringIO()
                self.assertEqual(backup.main(["restore", str(info.path), "--confirm"], out=out), 1)
                self.assertIn("Thiếu file", out.getvalue())
                out = io.StringIO()
                self.assertEqual(backup.main(["restore", str(info.path), "--confirm", "--allow-no-metadata"],
                                             out=out), 0)
                self.assertIn("ĐÃ KHÔI PHỤC", out.getvalue())
                self.assertIn("CẢNH BÁO", out.getvalue())
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
