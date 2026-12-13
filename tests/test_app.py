"""Kiểm thử: logic tính tiền, nhập file gốc, và API — trên PostgreSQL thật (cluster tạm).

Chạy:  python -m unittest discover -s tests -v
Test đối chiếu với file Excel gốc chạy khi có biến CHUYEN_TIEN_SAMPLE (đường dẫn file .xlsx).
Số kỳ vọng được đọc từ các ô Excel đã tự tính (sheet "Điếm Tiền", ô tổng ở sheet "DBT-2026"),
nên test vẫn đúng khi file được cập nhật thêm ngày mới.
"""
import io
import itertools
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
from sqlalchemy.exc import OperationalError

from app import config, database, db, exporter, importer, services
from app.web import create_app
from pg_cluster import TempCluster, free_port

SAMPLE = Path(os.environ.get("CHUYEN_TIEN_SAMPLE", "/khong/co/file/mau.xlsx"))
APP_USER = "qlct_app"
APP_PASSWORD = "qlct-test-app"
TEMPLATE_DB = "qlct_template"

cluster = None
_tmp = None
_env = None
_counter = itertools.count(1)


def setUpModule():
    """Một cluster cho cả file; database mẫu đã có bảng + mã đặc biệt; mỗi test copy ra DB riêng."""
    global cluster, _tmp, _env
    cluster = TempCluster().start()
    cluster.admin(f"CREATE ROLE {APP_USER} LOGIN CREATEDB PASSWORD '{APP_PASSWORD}'")
    _tmp = tempfile.TemporaryDirectory()
    pgpass = cluster.write_pgpass(APP_USER, APP_PASSWORD, Path(_tmp.name) / "pgpass")
    _env = mock.patch.dict(os.environ, {
        "PGPASSFILE": str(pgpass),
        "QLCT_PG_BIN": str(cluster.bindir),                      # pg_dump/pg_restore cùng bản với cluster
        "QLCT_BACKUP_DIR": str(Path(_tmp.name) / "backups"),    # không ghi vào thư mục thật
        "XDG_CONFIG_HOME": str(Path(_tmp.name) / "config"),     # không đọc config.ini thật
        "APPDATA": str(Path(_tmp.name) / "config"),
    })
    _env.start()
    cluster.admin(f"CREATE DATABASE {TEMPLATE_DB} OWNER {APP_USER} ENCODING 'UTF8'")
    settings = config.DbSettings(port=cluster.port, dbname=TEMPLATE_DB, user=APP_USER)
    engine = database.make_engine(settings)
    try:
        ready = db.prepare(engine, settings)
        assert ready.ok, ready
    finally:
        engine.dispose()  # CREATE DATABASE ... TEMPLATE cần database mẫu không còn kết nối


def tearDownModule():
    _env.stop()
    cluster.stop()
    _tmp.cleanup()


def new_database():
    """Database mới, sạch, đã có bảng. Trả về (engine, settings)."""
    name = f"qlct_t{next(_counter)}"
    cluster.admin(f"CREATE DATABASE {name} TEMPLATE {TEMPLATE_DB} OWNER {APP_USER}")
    settings = config.DbSettings(port=cluster.port, dbname=name, user=APP_USER)
    return database.make_engine(settings), settings


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.engine, _ = new_database()
        self.conn = self.engine.connect()
        self.tx = self.conn.begin()

    def tearDown(self):
        self.tx.rollback()
        self.conn.close()
        self.engine.dispose()

    def test_daily_cash_formula_matches_excel_logic(self):
        c = self.conn
        services.add_transfer(c, {"ngay": "2026-11-30", "so_tien": 1000, "nhan_vien": "Ducth0236"})
        services.add_transfer(c, {"ngay": "2026-11-30", "so_tien": 300, "nhan_vien": "Chuyển VAT"})
        services.add_transfer(c, {"ngay": "2026-11-30", "so_tien": 200, "nhan_vien": "Trung Sơn - CN10"})
        services.add_transfer(c, {"ngay": "2026-11-30", "so_tien": 400, "nhan_vien": "CaKhuya TS-CN10"})
        services.save_mastercard(c, "2026-11-30", {"tong": 500, "may_a": 300, "may_g": 200, "phi_phuc_vu": 15})
        services.save_cash(c, "2026-11-30", {"1000": 1}, 3000, "")

        s = services.get_cash(c, "2026-11-30")["summary"]
        self.assertEqual(s["ck_thuong"], 1000)
        self.assertEqual(s["ck_vat"], 300)
        self.assertEqual(s["ck_coc"], 200)
        self.assertEqual(s["ck_sau24h"], 400)
        # 3000 - 500 - 1000 - 400 - 200 - 300 = 600
        self.assertEqual(s["tien_mat_nop"], 600)
        self.assertEqual(s["tong_dem"], 1000)
        self.assertEqual(s["chenh_lech"], 400)  # dư

    def test_special_codes_match_regardless_of_case(self):
        # Mã đặc biệt viết hoa toàn bộ (có chữ Ơ) vẫn được nhận đúng loại "khách cọc"
        services.add_transfer(self.conn, {"ngay": "2026-11-30", "so_tien": 700, "nhan_vien": " TRUNG SƠN - CN10 "})
        s = services.day_summaries(self.conn, "2026-11-30", "2026-11-30")[0]
        self.assertEqual((s["ck_coc"], s["ck_thuong"]), (700, 0))

    def test_uncounted_day_has_no_difference(self):
        c = self.conn
        services.add_transfer(c, {"ngay": "2026-10-05", "so_tien": 5000, "nhan_vien": "A1"})
        services.save_mastercard(c, "2026-10-05", {"tong": 1000})
        s = services.day_summaries(c, "2026-10-05", "2026-10-05")[0]
        self.assertFalse(s["da_dem"])
        self.assertEqual(s["chenh_lech"], 0)
        # Doanh thu 0 - MasterCard 1000 - CK 5000 = -6000 (công thức vẫn chạy, chỉ không tính chênh lệch)
        self.assertEqual(s["tien_mat_nop"], -6000)

    def test_counted_day_with_all_zero_is_still_counted(self):
        # Giữ đúng hành vi gốc: đã lưu điếm tiền (dù toàn 0) thì ngày được tính là đã đếm
        services.save_cash(self.conn, "2026-11-24", {}, 1000, "")
        s = services.get_cash(self.conn, "2026-11-24")["summary"]
        self.assertTrue(s["da_dem"])
        self.assertEqual(s["chenh_lech"], -1000)

    def test_staff_codes_are_case_insensitive(self):
        c = self.conn
        services.add_transfer(c, {"ngay": "2026-11-01", "so_tien": 100, "nhan_vien": "Ducth0236"})
        services.add_transfer(c, {"ngay": "2026-11-02", "so_tien": 50, "nhan_vien": "DUCTH0236 "})
        rep = services.report(c)
        ducth = [s for s in rep["staff"] if s["ma"].lower() == "ducth0236"]
        self.assertEqual(len(ducth), 1)
        self.assertEqual(ducth[0]["tong"], 150)
        self.assertEqual(ducth[0]["so_giao_dich"], 2)

    def test_noi_dung_auto_from_bill_number(self):
        c = self.conn
        tid = services.add_transfer(c, {"ngay": "2026-03-01", "so_tien": 5, "bill_so": 1})
        row = services.list_transfers(c)["items"][0]
        self.assertEqual(row["noi_dung"], "N456-01-0103")
        self.assertEqual(tid, row["id"])

    def test_validation(self):
        with self.assertRaises(services.ValidationError):
            services.add_transfer(self.conn, {"ngay": "2026-13-01", "so_tien": 5})
        with self.assertRaises(services.ValidationError):
            services.add_transfer(self.conn, {"ngay": "2026-01-01", "so_tien": 0})
        with self.assertRaises(services.ValidationError):
            services.save_cash(self.conn, "2026-01-01", {"1000": -1}, 0, "")
        with self.assertRaises(services.ValidationError):
            services.save_cash(self.conn, "khong-phai-ngay", {}, 0, "")
        with self.assertRaises(services.ValidationError):
            services.delete_mastercard(self.conn, "2026-02-30")

    def test_money_parsing(self):
        self.assertEqual(services.to_money("1.234.567", "x"), 1234567)
        self.assertEqual(services.to_money("1,234", "x"), 1234)
        self.assertEqual(services.to_money(2.5, "x"), 2)    # làm tròn về số chẵn như round() của Python
        self.assertEqual(services.to_money(3.5, "x"), 4)
        self.assertEqual(services.to_money("", "x", default=None), None)
        for bad in (math.nan, math.inf, True, "12a", -1, [1], 2**63):
            with self.assertRaises(services.ValidationError, msg=repr(bad)):
                services.to_money(bad, "x")

    def test_values_too_large_for_columns_are_rejected(self):
        # Vượt INTEGER/BIGINT: báo lỗi nhập liệu (400) thay vì lỗi database (500)
        with self.assertRaises(services.ValidationError):
            services.add_transfer(self.conn, {"ngay": "2026-12-01", "so_tien": 5, "bill_so": 2**31})
        with self.assertRaises(services.ValidationError):
            services.add_advance(self.conn, {"ngay": "2026-12-01", "noi_dung": "x", "so_tien": 1,
                                             "so_luong": 2**31})
        with self.assertRaises(services.ValidationError):
            services.save_cash(self.conn, "2026-12-01", {"500000": 10**13}, 0, "")
        services.add_transfer(self.conn, {"ngay": "2026-12-01", "so_tien": 5, "bill_so": 2**31 - 1})

    def test_mastercard_warning_when_machines_mismatch(self):
        w = services.save_mastercard(self.conn, "2026-05-01", {"tong": 100, "may_a": 60, "may_g": 30})
        self.assertIsNotNone(w)
        w = services.save_mastercard(self.conn, "2026-05-02", {"may_a": 60, "may_g": 40})
        self.assertIsNone(w)
        self.assertEqual(services.list_mastercard(self.conn)["items"][1]["tong"], 100)

    def test_mastercard_update_and_delete(self):
        services.save_mastercard(self.conn, "2026-05-01", {"tong": 100, "phi_phuc_vu": 3})
        services.save_mastercard(self.conn, "2026-05-01", {"tong": 200, "phi_phuc_vu": 6, "ghi_chu": " sửa "})
        items = services.list_mastercard(self.conn)["items"]
        self.assertEqual(items, [{"ngay": "2026-05-01", "tong": 200, "may_a": 0, "may_g": 0,
                                  "phi_phuc_vu": 6, "ghi_chu": "sửa"}])
        self.assertTrue(services.delete_mastercard(self.conn, "2026-05-01"))
        self.assertFalse(services.delete_mastercard(self.conn, "2026-05-01"))

    def test_advances_crud(self):
        c = self.conn
        aid = services.add_advance(c, {"ngay": "2026-12-01", "noi_dung": "Mua đá", "so_luong": 2,
                                       "so_tien": "150.000", "nguoi": "An"})
        services.add_advance(c, {"ngay": "2026-12-03", "noi_dung": "Gas", "so_tien": 50000})
        d = services.list_advances(c, "2026-12-01", "2026-12-02")
        self.assertEqual(d["tong"], 150000)
        self.assertEqual(d["items"], [{"id": aid, "ngay": "2026-12-01", "noi_dung": "Mua đá", "so_luong": 2,
                                       "so_tien": 150000, "nguoi": "An"}])
        with self.assertRaises(services.ValidationError):
            services.add_advance(c, {"ngay": "2026-12-01", "noi_dung": " ", "so_tien": 1})
        self.assertTrue(services.delete_advance(c, aid))
        self.assertFalse(services.delete_advance(c, aid))

    def test_staff_crud_and_unknown_codes(self):
        c = self.conn
        services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 10, "nhan_vien": "Moi001"})
        staff = {s["ma_key"]: s for s in services.list_staff(c)}
        self.assertEqual(staff["moi001"]["ho_ten"], "")          # mã chưa khai báo vẫn hiện ra
        services.upsert_staff(c, "MOI001", "Nguyễn Văn Mới", config.LOAI_VAT)
        staff = {s["ma_key"]: s for s in services.list_staff(c)}
        self.assertEqual((staff["moi001"]["ma"], staff["moi001"]["loai_label"]), ("MOI001", "Chuyển khoản VAT"))
        self.assertEqual(services.day_summaries(c)[0]["ck_vat"], 10)
        with self.assertRaises(services.ValidationError):
            services.upsert_staff(c, "X", "", "khong_hop_le")
        self.assertTrue(services.delete_staff(c, " MOI001 "))
        self.assertEqual(services.list_transfers(c)["so_luong"], 1)  # giao dịch cũ vẫn giữ

    def test_transfer_filters_and_types(self):
        c = self.conn
        services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 3_000_000_000, "nhan_vien": "Big",
                                  "da_chuyen": "x"})
        services.add_transfer(c, {"ngay": "2026-12-02", "so_tien": 5, "nhan_vien": "Other"})
        d = services.list_transfers(c, "2026-12-01", "2026-12-01", nhan_vien=" big ")
        self.assertEqual((d["so_luong"], d["tong"]), (1, 3_000_000_000))  # vượt giới hạn INTEGER 32-bit
        item = d["items"][0]
        self.assertIs(item["da_chuyen"], True)
        self.assertEqual(item["ngay"], "2026-12-01")
        self.assertIsInstance(d["tong"], int)
        self.assertEqual(len(services.list_transfers(c, limit=1)["items"]), 1)

    def test_export_contents(self):
        c = self.conn
        services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 1000, "nhan_vien": "X1", "da_chuyen": True})
        services.save_cash(c, "2026-12-01", {"1000": 3}, 5000, "")
        wb = exporter.build_workbook(c, "2026-12-01", "2026-12-31")
        ws = wb["Tổng hợp ngày"]
        self.assertEqual(ws.cell(2, 2).value, 5000)    # doanh thu
        self.assertEqual(ws.cell(2, 8).value, 4000)    # tiền mặt nộp = 5000 - 1000
        self.assertEqual(ws.cell(2, 10).value, -1000)  # 3000 - 4000
        self.assertEqual(wb["Chuyển khoản"].cell(2, 6).value, "Có")


@unittest.skipUnless(SAMPLE.exists(), "Không có file Excel mẫu (đặt CHUYEN_TIEN_SAMPLE)")
class SampleFileTests(unittest.TestCase):
    """Đối chiếu với các giá trị Excel đã tự tính trong file gốc."""

    @classmethod
    def setUpClass(cls):
        cls.engine, _ = new_database()
        with cls.engine.begin() as conn:
            cls.stats = importer.import_xlsx(conn, str(SAMPLE))
        wb = openpyxl.load_workbook(SAMPLE, read_only=True, data_only=True)
        try:
            cls.sheet = [list(r) for r in wb["Điếm Tiền"].iter_rows(min_row=1, max_row=40, max_col=3,
                                                                       values_only=True)]
            cls.dbt = [list(r) for r in wb["DBT-2026"].iter_rows(min_row=1, max_row=6, min_col=11, max_col=12,
                                                                    values_only=True)]
        finally:
            wb.close()
        cls.ngay = cls.sheet[0][2].date().isoformat()  # C1: ngày điếm tiền

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def sheet_value(self, label):
        for row in self.sheet:
            if isinstance(row[0], str) and row[0].strip().upper() == label.upper():
                return round(row[2] or 0)
        raise AssertionError(f"Không thấy dòng {label!r} trong sheet Điếm Tiền")

    def test_import_counts(self):
        self.assertGreater(self.stats["chuyen_khoan"], 9000)
        self.assertGreater(self.stats["mastercard"], 200)
        self.assertEqual(self.stats["dem_tien"], 9)

    def test_cash_day_matches_original_sheet(self):
        with self.engine.connect() as c:
            s = services.get_cash(c, self.ngay)["summary"]
        expected = {
            "doanh_thu": self.sheet_value("DOANH THU"),
            "mastercard": self.sheet_value("MASTER CARD"),
            "ck_thuong": self.sheet_value("CHUYỂN KHOẢN"),
            "ck_sau24h": self.sheet_value("CHUYỂN KHOẢN SAU 24H"),
            "ck_coc": self.sheet_value("KHÁCH CỌC CTY"),
            "ck_vat": self.sheet_value("CHUYỂN KHOẢN VAT"),
            "tien_mat_nop": self.sheet_value("TIỀN MẶT NỘP VỀ"),
            "chenh_lech": self.sheet_value("THIẾU ĐỦ"),
            "phi_phuc_vu": self.sheet_value("Phí Phục Vụ 3%"),
        }
        for key, value in expected.items():
            self.assertEqual(s[key], value, key)

    def test_denominations_imported_for_sheet_day(self):
        with self.engine.connect() as c:
            cash = services.get_cash(c, self.ngay)
        for row in self.sheet[3:12]:  # A4:B12
            self.assertEqual(cash["counts"][str(row[0])], row[1] or 0, row[0])
        total = sum(row[0] * (row[1] or 0) for row in self.sheet[3:12])
        self.assertEqual(cash["summary"]["tong_dem"], total)

    def test_day_totals_match_dbt_summary_cells(self):
        # K2 = ngày, L2 = tổng CK ngày đó, L3 = doanh thu, L4 = MasterCard, L5 = còn lại
        ngay = self.dbt[1][0].date().isoformat()
        with self.engine.connect() as c:
            s = services.day_summaries(c, ngay, ngay)[0]
        ck = s["ck_thuong"] + s["ck_sau24h"] + s["ck_coc"] + s["ck_vat"]
        self.assertEqual(ck, round(self.dbt[1][1]))
        self.assertEqual(s["doanh_thu"], round(self.dbt[2][1]))
        self.assertEqual(s["mastercard"], round(self.dbt[3][1]))
        self.assertEqual(s["tien_mat_nop"], round(self.dbt[4][1]))

    def test_export_workbook_has_all_sheets(self):
        with self.engine.connect() as c:
            wb = exporter.build_workbook(c, "2026-11-01", "2026-11-30")
        self.assertEqual(wb.sheetnames, ["Tổng hợp ngày", "Chuyển khoản", "MasterCard", "Nhân viên", "Ứng tiền"])
        buf = io.BytesIO()
        wb.save(buf)
        self.assertTrue(buf.getvalue()[:2] == b"PK")  # file .xlsx là file zip


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.settings = new_database()
        self.app = create_app(self.engine, self.settings)
        self.client = self.app.test_client()

    def tearDown(self):
        self.engine.dispose()

    def test_cash_roundtrip(self):
        r = self.client.put("/api/cash/2026-12-01", json={
            "counts": {"500000": 2, "1000": 4}, "doanh_thu": 1500000, "ghi_chu": "test"})
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["summary"]["tong_dem"], 2 * 500000 + 4 * 1000)
        g = self.client.get("/api/cash/2026-12-01").get_json()
        self.assertEqual(g["doanh_thu"], 1500000)
        self.assertEqual(g["counts"]["500000"], 2)
        self.assertEqual(g["summary"]["ngay"], "2026-12-01")

    def test_transfer_crud_and_filter(self):
        r = self.client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 250000,
                                                      "bill_so": 3, "nhan_vien": "Hanntn3041"})
        self.assertEqual(r.status_code, 201)
        tid = r.get_json()["id"]
        d = self.client.get("/api/transfers?from=2026-12-01&to=2026-12-01&nhan_vien=hanntn3041").get_json()
        self.assertEqual(d["so_luong"], 1)
        self.assertEqual(d["tong"], 250000)
        self.assertEqual(d["items"][0]["ngay"], "2026-12-01")  # không phải "Tue, 01 Dec 2026 ..."
        r = self.client.put(f"/api/transfers/{tid}", json={"ngay": "2026-12-01", "so_tien": 300000,
                                                           "nhan_vien": "Hanntn3041"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/transfers").get_json()["tong"], 300000)
        self.assertEqual(self.client.delete(f"/api/transfers/{tid}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/transfers/{tid}").status_code, 404)

    def test_bad_input_returns_400(self):
        r = self.client.post("/api/transfers", json={"ngay": "abc", "so_tien": 10})
        self.assertEqual(r.status_code, 400)
        self.assertIn("error", r.get_json())
        r = self.client.post("/api/transfers", data='{"ngay": "2026-12-01", "so_tien": NaN}',
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_failed_request_saves_nothing(self):
        # Lỗi giữa request -> rollback toàn bộ: phần đã ghi trước lỗi cũng không được lưu
        with mock.patch.object(services, "get_cash", side_effect=services.ValidationError("lỗi giả")):
            r = self.client.put("/api/cash/2026-12-01", json={"counts": {"1000": 1}, "doanh_thu": 10})
        self.assertEqual(r.status_code, 400)
        with self.engine.connect() as c:
            self.assertEqual(c.exec_driver_sql("SELECT count(*) FROM cash_counts").scalar(), 0)

    def test_report_and_export(self):
        self.client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 1000, "nhan_vien": "X1"})
        rep = self.client.get("/api/report?from=2026-12-01&to=2026-12-31").get_json()
        self.assertEqual(rep["totals"]["ck_thuong"], 1000)
        self.assertIsInstance(rep["staff"][0]["tong"], int)  # không phải chuỗi Decimal
        r = self.client.get("/api/export?from=2026-12-01&to=2026-12-31")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data[:2] == b"PK")

    def test_index_and_meta(self):
        with self.client.get("/") as r:
            self.assertEqual(r.status_code, 200)
        meta = self.client.get("/api/meta").get_json()
        self.assertEqual(meta["menh_gia"][0], 500000)
        self.assertTrue(self.client.get("/api/status").get_json()["ok"])

    @unittest.skipUnless(SAMPLE.exists(), "Không có file Excel mẫu (đặt CHUYEN_TIEN_SAMPLE)")
    def test_upload_import(self):
        with open(SAMPLE, "rb") as fh:
            r = self.client.post("/api/import", data={"file": (fh, "mau.xlsx")},
                                 content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        self.assertGreater(r.get_json()["stats"]["chuyen_khoan"], 9000)

    def test_import_rejects_wrong_file_and_keeps_data(self):
        self.client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 1000})
        wb = openpyxl.Workbook()
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        r = self.client.post("/api/import", data={"file": (buf, "sai.xlsx")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.get("/api/transfers").get_json()["so_luong"], 1)


class DatabaseUnavailableTests(unittest.TestCase):
    def test_api_returns_503_while_server_is_down(self):
        # PostgreSQL chưa chạy (cổng không có ai nghe): không crash, trả thông báo dễ hiểu
        down = config.DbSettings(port=free_port(), dbname="khong_co", user=APP_USER)
        app = create_app(database.make_engine(down), down)
        client = app.test_client()
        r = client.get("/api/meta")
        self.assertEqual(r.status_code, 503)
        self.assertIn("PostgreSQL", r.get_json()["error"])
        st = client.get("/api/status").get_json()
        self.assertFalse(st["ok"])
        with client.get("/") as page:  # giao diện vẫn mở được để hiện thông báo
            self.assertEqual(page.status_code, 200)

    def test_recovers_when_database_appears_later(self):
        # Mở app khi database chưa có -> 503; tạo database xong -> request sau dùng được, không cần mở lại app
        name = f"qlct_late{next(_counter)}"
        settings = config.DbSettings(port=cluster.port, dbname=name, user=APP_USER)
        engine = database.make_engine(settings)
        try:
            client = create_app(engine, settings).test_client()
            r = client.get("/api/meta")
            self.assertEqual(r.status_code, 503)
            self.assertFalse(client.get("/api/status").get_json()["ok"])
            cluster.admin(f"CREATE DATABASE {name} OWNER {APP_USER} ENCODING 'UTF8'")
            self.assertTrue(client.get("/api/status").get_json()["ok"])
            self.assertEqual(client.get("/api/meta").status_code, 200)
            r = client.post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 10})
            self.assertEqual(r.status_code, 201)  # bảng đã được tạo tự động
        finally:
            engine.dispose()

    def test_reconnects_after_connections_are_killed(self):
        # Kết nối trong pool bị cắt (vd. PostgreSQL khởi động lại): request sau tự nối lại
        engine, settings = new_database()
        try:
            client = create_app(engine, settings).test_client()
            self.assertEqual(client.get("/api/transfers").status_code, 200)
            cluster.admin("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                          f"WHERE datname = '{engine.url.database}' AND pid <> pg_backend_pid()")
            r = client.get("/api/transfers")
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])
        finally:
            engine.dispose()

    def test_commit_failure_returns_503_and_saves_nothing(self):
        engine, settings = new_database()
        try:
            app = create_app(engine, settings)
            lost = OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))
            with mock.patch("sqlalchemy.engine.base.RootTransaction.commit", side_effect=lost):
                r = app.test_client().post("/api/transfers", json={"ngay": "2026-12-01", "so_tien": 10})
            self.assertEqual(r.status_code, 503)
            self.assertIn("Mất kết nối", r.get_json()["error"])
            with engine.connect() as c:
                self.assertEqual(c.exec_driver_sql("SELECT count(*) FROM transfers").scalar(), 0)
        finally:
            engine.dispose()

    def test_engine_without_settings(self):
        engine, _ = new_database()
        try:
            client = create_app(engine).test_client()
            self.assertTrue(client.get("/api/status").get_json()["ok"])
        finally:
            engine.dispose()

    def test_bad_config_returns_503(self):
        with mock.patch.object(config, "load_db_settings", side_effect=config.ConfigError("cấu hình sai")):
            app = create_app()
        r = app.test_client().get("/api/meta")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.get_json()["error"], "cấu hình sai")


if __name__ == "__main__":
    unittest.main()
