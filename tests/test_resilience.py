"""Phase 8: chạy trên PostgreSQL thật khi có sự cố và khi nhiều thao tác cùng lúc.

- PostgreSQL bị tắt / bật lại / khởi động lại trong lúc app đang chạy (app không phải mở lại).
- Mất điện giữa lúc nhập Excel: dữ liệu cũ còn nguyên (transaction chưa commit).
- Nhiều request ghi cùng lúc qua máy chủ HTTP thật (launcher.Server, nhiều luồng).
- Luồng đầu-cuối như người dùng: database trống -> nhập Excel -> sửa -> tổng quan -> xuất Excel
  -> sao lưu -> khôi phục.

Module này dùng cluster PostgreSQL tạm RIÊNG vì có test tắt server.
"""
import io
import itertools
import json
import os
import tempfile
import threading
from datetime import datetime
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import openpyxl
from sqlalchemy import text

import launcher
from app import backup, config, database, importer
from app.web import create_app
from pg_cluster import TempCluster

SAMPLE = Path(os.environ.get("CHUYEN_TIEN_SAMPLE", "/khong/co/file/mau.xlsx"))
APP_USER = "qlct_app"
APP_PASSWORD = "qlct-test-resilience"
cluster = None
_tmp = None
_env = None
_counter = itertools.count(1)


def setUpModule():
    global cluster, _tmp, _env
    cluster = TempCluster().start()
    cluster.admin(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}'")
    _tmp = tempfile.TemporaryDirectory()
    pgpass = cluster.write_pgpass(APP_USER, APP_PASSWORD, Path(_tmp.name) / "pgpass")
    _env = mock.patch.dict(os.environ, {
        "PGPASSFILE": str(pgpass),
        "QLCT_PG_BIN": str(cluster.bindir),
        "QLCT_BACKUP_DIR": str(Path(_tmp.name) / "backups"),
    })
    _env.start()


def tearDownModule():
    _env.stop()
    cluster.stop()
    _tmp.cleanup()


def empty_database():
    """Database MỚI, TRỐNG (chưa có bảng): app tự tạo bảng như lần chạy đầu tiên của người dùng."""
    name = f"qlct_r{next(_counter)}"
    cluster.admin(f"CREATE DATABASE {name} OWNER {APP_USER} ENCODING 'UTF8'")
    settings = config.DbSettings(port=cluster.port, dbname=name, user=APP_USER)
    return database.make_engine(settings), settings


def count(engine, table="transfers"):
    with engine.connect() as c:
        return c.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def ensure_running():
    """Bật lại cluster nếu đang tắt. Bật không được thì BÁO LỖI (không nuốt), tránh lỗi dây chuyền khó hiểu."""
    if not cluster.is_running():
        cluster.resume()


class OutageTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.settings = empty_database()
        self.addCleanup(self.engine.dispose)
        self.addCleanup(ensure_running)   # test lỗi giữa chừng cũng không để cluster tắt
        self.app = create_app(self.engine, self.settings)
        self.client = self.app.test_client()

    def add(self, so_tien):
        return self.client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": so_tien, "nhan_vien": "A1"})

    def test_service_stopped_then_started_while_app_runs(self):
        self.assertEqual(self.add(100).status_code, 201)
        cluster.halt("fast")
        r = self.client.get("/api/transfers")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(self.add(200).status_code, 503)            # ghi trong lúc tắt: không lưu
        st = self.client.get("/api/status").get_json()
        self.assertEqual((st["ok"], st["code"]), (False, "server_unreachable"))
        with self.client.get("/") as page:                          # giao diện vẫn mở để hiện hướng dẫn
            self.assertEqual(page.status_code, 200)
        cluster.resume()
        r = self.client.get("/api/transfers")                       # cùng app, không phải mở lại
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        self.assertEqual([t["so_tien"] for t in r.get_json()["items"]], [100])
        self.assertEqual(self.add(300).status_code, 201)
        self.assertEqual(count(self.engine), 2)

    def test_power_loss_then_restart(self):
        self.assertEqual(self.add(100).status_code, 201)
        cluster.halt("immediate")                                   # như mất điện: không đóng kết nối tử tế
        cluster.resume()
        self.assertEqual(self.client.get("/api/transfers").status_code, 200)
        self.assertEqual(self.add(200).status_code, 201)
        self.assertEqual(count(self.engine), 2)

    def test_restart_between_requests(self):
        self.assertEqual(self.add(100).status_code, 201)
        cluster.restart()
        r = self.client.get("/api/transfers")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])

    def test_app_started_while_service_down(self):
        self.engine.dispose()
        cluster.halt("fast")
        engine = database.make_engine(self.settings)
        self.addCleanup(engine.dispose)
        client = create_app(engine, self.settings).test_client()
        self.assertEqual(client.get("/api/status").get_json()["code"], "server_unreachable")
        self.assertEqual(client.get("/api/meta").status_code, 503)
        cluster.resume()
        self.assertTrue(client.get("/api/status").get_json()["ok"])
        self.assertEqual(client.get("/api/meta").status_code, 200)

    def test_power_loss_during_import_keeps_old_data(self):
        for v in (100, 200):
            self.assertEqual(self.add(v).status_code, 201)
        directory = Path(os.environ["QLCT_BACKUP_DIR"]) / f"import{next(_counter)}"
        seen = {}
        real_mastercard = importer._import_mastercard

        def crash_after_real_writes(conn, ws, stats):
            # Importer THẬT đã xóa dữ liệu cũ và ghi 3 giao dịch + doanh thu từ file (chưa commit)...
            seen["transfers"] = conn.execute(text("SELECT count(*), sum(so_tien) FROM transfers")).one()
            seen["daily_close"] = conn.execute(text("SELECT count(*) FROM daily_close")).scalar()
            cluster.halt("immediate")                       # ...thì mất điện
            real_mastercard(conn, ws, stats)
            # Bước ghi kế tiếp gặp kết nối đã chết (sheet MasterCard của file này trống nên bước trên không ghi gì)
            conn.execute(text("UPDATE transfers SET ghi_chu = ghi_chu"))

        with mock.patch.dict(os.environ, {"QLCT_BACKUP_DIR": str(directory)}), \
                mock.patch.object(importer, "_import_mastercard", side_effect=crash_after_real_writes):
            r = self.client.post("/api/import", data={"file": (excel_with_transfers(), "a.xlsx")},
                                 content_type="multipart/form-data")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(tuple(seen["transfers"]), (3, 6_000_000))   # bằng chứng importer đã ghi thật
        self.assertEqual(seen["daily_close"], 1)
        cluster.resume()
        with self.engine.connect() as c:                   # dữ liệu cũ còn nguyên, không có dòng nào từ file
            self.assertEqual(sorted(c.execute(text("SELECT so_tien FROM transfers")).scalars()), [100, 200])
            self.assertEqual(c.execute(text("SELECT count(*) FROM daily_close")).scalar(), 0)
        dumps = list(directory.glob("*truoc_nhap_excel.dump"))
        self.assertEqual(len(dumps), 1)                    # bản sao lưu trước khi nhập vẫn dùng được
        info = backup.verify_backup(dumps[0], backup.find_tools(self.engine))
        self.assertEqual(info.counts["transfers"], 2)

    def test_same_file_imports_when_no_outage(self):
        # Đối chứng cho test trên: cùng file, không mất điện -> nhập đủ 3 giao dịch
        r = self.client.post("/api/import", data={"file": (excel_with_transfers(), "a.xlsx")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        self.assertEqual(count(self.engine), 3)


def excel_with_transfers():
    """File Excel đúng mẫu, sheet DBT-2026 có 3 giao dịch (dữ liệu từ dòng 3, cột B..J)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DBT-2026"
    wb.create_sheet("MasterCard")
    for k, so_tien in enumerate((1_000_000, 2_000_000, 3_000_000)):
        ws.cell(row=3 + k, column=2, value=datetime(2026, 12, 7))
        ws.cell(row=3 + k, column=4, value=9_000_000)                  # doanh thu ngày
        ws.cell(row=3 + k, column=5, value=so_tien)
        ws.cell(row=3 + k, column=9, value="NV Nhập")
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


class EnsureRunningTests(unittest.TestCase):
    """Dọn dẹp sau test tắt PostgreSQL: bật lại khi đang tắt, và KHÔNG nuốt lỗi khi bật không được."""

    def test_running_cluster_is_left_alone(self):
        with mock.patch.object(cluster, "is_running", return_value=True), \
                mock.patch.object(cluster, "resume") as resume:
            ensure_running()
        resume.assert_not_called()

    def test_start_failure_is_reported(self):
        with mock.patch.object(cluster, "is_running", return_value=False), \
                mock.patch.object(cluster, "resume", side_effect=RuntimeError("pg_ctl lỗi: cổng bận")):
            with self.assertRaisesRegex(RuntimeError, "cổng bận"):
                ensure_running()

    def test_real_status(self):
        self.assertTrue(cluster.is_running())
        cluster.halt("fast")
        try:
            self.assertFalse(cluster.is_running())
        finally:
            ensure_running()
        self.assertTrue(cluster.is_running())


# ---------- Nhiều request cùng lúc qua máy chủ HTTP thật ----------
def http(server, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(server.url + path.lstrip("/"), data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        with err:
            return err.code, json.loads(err.read() or b"null")


def run_parallel(n, fn):
    """Chạy fn(i) ở n luồng, bắt đầu cùng lúc (Barrier). Trả danh sách kết quả theo i."""
    gate = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        gate.wait(timeout=30)
        results[i] = fn(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    return results


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.settings = empty_database()
        self.addCleanup(self.engine.dispose)
        self.app = create_app(self.engine, self.settings)
        self.server = launcher.Server.first_free(self.app, 18100).start()
        self.addCleanup(self.server.stop)

    def test_parallel_inserts_all_saved(self):
        n, per = 8, 25

        def insert(i):
            return [http(self.server, "POST", "/api/transfers",
                         {"ngay": "2026-12-01", "so_tien": 1000 * i + k + 1, "nhan_vien": f"NV{i}"})[0]
                    for k in range(per)]

        statuses = run_parallel(n, insert)
        self.assertEqual({s for row in statuses for s in row}, {201})
        with self.engine.connect() as c:
            got = c.execute(text("SELECT count(*), sum(so_tien) FROM transfers")).one()
        expected = sum(1000 * i + k + 1 for i in range(n) for k in range(per))
        self.assertEqual(tuple(got), (n * per, expected))

    def test_parallel_saves_of_same_cash_day_never_mix(self):
        # Mỗi request lưu cả 9 mệnh giá và doanh thu trong một transaction: kết quả cuối phải là đúng MỘT
        # lần lưu, không lẫn số tờ / doanh thu của hai lần lưu khác nhau. (save_cash ghi dòng daily_close
        # trước: khóa dòng này giữ tới khi commit nên các lần lưu cùng ngày nối tiếp nhau.)
        n = 8
        submissions = [{str(m): i + 1 for m in config.MENH_GIA} for i in range(n)]

        def save(i):
            return http(self.server, "PUT", "/api/cash/2026-12-05",
                        {"counts": submissions[i], "doanh_thu": 1_000_000 * (i + 1), "ghi_chu": f"lần {i}"})[0]

        self.assertEqual(set(run_parallel(n, save)), {200})
        with self.engine.connect() as c:
            rows = dict(c.execute(text("SELECT menh_gia, so_luong FROM cash_counts WHERE ngay = '2026-12-05'")).all())
            revenue = c.execute(text("SELECT doanh_thu FROM daily_close WHERE ngay = '2026-12-05'")).scalar()
        self.assertIn({str(k): v for k, v in rows.items()}, submissions)
        winner = next(iter(rows.values())) - 1                 # lần lưu i có số tờ i + 1
        self.assertEqual(revenue, 1_000_000 * (winner + 1))    # doanh thu cùng lần lưu với số tờ

    def test_parallel_upsert_same_staff_code(self):
        def upsert(i):
            return http(self.server, "PUT", "/api/staff", {"ma": "Ducth0236", "ho_ten": f"Tên {i}", "loai": "nhan_vien"})[0]

        self.assertEqual(set(run_parallel(8, upsert)), {200})
        with self.engine.connect() as c:
            self.assertEqual(c.execute(text("SELECT count(*) FROM staff WHERE ma_key = 'ducth0236'")).scalar(), 1)

    def test_reads_during_writes(self):
        def mixed(i):
            if i % 2:
                return http(self.server, "POST", "/api/transfers",
                            {"ngay": "2026-12-03", "so_tien": 10, "nhan_vien": "A1"})[0]
            return http(self.server, "GET", "/api/dashboard?ngay=2026-12-03")[0]

        self.assertEqual(set(run_parallel(10, mixed)), {200, 201})


# ---------- Luồng đầu-cuối ----------
def small_xlsx():
    """File Excel đúng mẫu tối thiểu (khi không có file gốc): 2 sheet bắt buộc, không có dòng dữ liệu."""
    wb = openpyxl.Workbook()
    wb.active.title = "DBT-2026"
    wb.create_sheet("MasterCard")
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


class JourneyTests(unittest.TestCase):
    def test_first_run_to_restore(self):
        engine, settings = empty_database()
        self.addCleanup(engine.dispose)
        directory = Path(os.environ["QLCT_BACKUP_DIR"]) / f"journey{next(_counter)}"
        patch = mock.patch.dict(os.environ, {"QLCT_BACKUP_DIR": str(directory)})
        patch.start()
        self.addCleanup(patch.stop)
        client = create_app(engine, settings).test_client()

        # 1. Lần chạy đầu: bảng được tạo, mã đặc biệt có sẵn
        self.assertTrue(client.get("/api/status").get_json()["ok"])
        self.assertTrue(any(s["loai"] == "vat" for s in client.get("/api/staff").get_json()))

        # 2. Nhập Excel (file gốc nếu có)
        if SAMPLE.exists():
            src, name = SAMPLE.open("rb"), SAMPLE.name
        else:
            src, name = small_xlsx(), "mau.xlsx"
        with src:
            r = client.post("/api/import", data={"file": (src, name)}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        imported = count(engine)

        # 3. Sửa dữ liệu, xem tổng quan
        r = client.post("/api/transfers", json={"ngay": "2026-12-20", "so_tien": 777_000, "nhan_vien": "Khach Moi"})
        self.assertEqual(r.status_code, 201)
        d = client.get("/api/dashboard?ngay=2026-12-20").get_json()
        self.assertEqual(d["hom_nay"]["ck_thuong"], 777_000)

        # 4. Xuất Excel có giao dịch vừa thêm
        r = client.get("/api/export?from=2026-12-20&to=2026-12-20")
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r.data), read_only=True, data_only=True)
        try:
            values = [v for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for v in row]
        finally:
            wb.close()
        self.assertIn(777_000, values)

        # 5. Sao lưu -> xóa -> khôi phục -> giao dịch trở lại
        saved = client.post("/api/backups").get_json()["name"]
        tid = client.get("/api/transfers?from=2026-12-20&to=2026-12-20").get_json()["items"][0]["id"]
        self.assertEqual(client.delete(f"/api/transfers/{tid}").status_code, 200)
        self.assertEqual(count(engine), imported)
        r = client.post("/api/backups/restore", json={"name": saved, "confirm": True})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        self.assertEqual(r.get_json()["outcome"], "completed")
        self.assertEqual(count(engine), imported + 1)
        self.assertTrue(client.get("/api/status").get_json()["ok"])
        d = client.get("/api/dashboard?ngay=2026-12-20").get_json()
        self.assertEqual(d["hom_nay"]["ck_thuong"], 777_000)


if __name__ == "__main__":
    unittest.main()
