"""Phase 7: tổng quan (hôm nay + lũy kế từ đầu tháng) và giao diện sao lưu.

Số liệu tổng quan phải bằng đúng số của day_summaries / report (cùng công thức với tab Điếm tiền,
Báo cáo); test không đưa ra công thức mới.
"""
import unittest
from datetime import date

from sqlalchemy import text

from app import importer, services
from app.web import create_app

import test_app  # dùng chung cluster tạm
from test_app import SAMPLE, new_database


def setUpModule():
    test_app.setUpModule()


def tearDownModule():
    test_app.tearDownModule()


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.engine, self.settings = new_database()
        self.addCleanup(self.engine.dispose)
        self.conn = self.engine.connect()
        self.addCleanup(self.conn.close)
        c = self.conn
        # Tháng trước: không được tính vào lũy kế tháng 12
        services.add_transfer(c, {"ngay": "2026-11-30", "so_tien": 999_999, "nhan_vien": "A1"})
        services.save_cash(c, "2026-11-30", {"1000": 1}, 5_000_000, "")
        # 01/12: đã đếm, lệch
        services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 1000, "nhan_vien": "A1"})
        services.add_transfer(c, {"ngay": "2026-12-01", "so_tien": 300, "nhan_vien": "Chuyển VAT"})
        services.save_mastercard(c, "2026-12-01", {"tong": 500, "may_a": 300, "may_g": 200, "phi_phuc_vu": 15})
        services.save_cash(c, "2026-12-01", {"1000": 1}, 3000, "")          # nộp 1200, đếm 1000 -> thiếu 200
        # 02/12: có doanh thu nhưng chưa đếm (như ngày nhập từ Excel chưa có số tờ;
        # "Lưu ngày" trên giao diện luôn ghi số tờ nên ngày đó được tính là đã đếm)
        c.execute(text("INSERT INTO daily_close (ngay, doanh_thu) VALUES ('2026-12-02', 800)"))
        services.add_transfer(c, {"ngay": "2026-12-02", "so_tien": 200, "nhan_vien": "B2"})
        # 03/12 (ngày xem): đã đếm, khớp
        services.add_transfer(c, {"ngay": "2026-12-03", "so_tien": 400, "nhan_vien": "A1"})
        services.add_transfer(c, {"ngay": "2026-12-03", "so_tien": 100, "nhan_vien": "CaKhuya TS-CN10"})
        services.save_cash(c, "2026-12-03", {"1000": 1}, 1500, "")          # nộp 1000, đếm 1000 -> khớp
        services.add_advance(c, {"ngay": "2026-12-02", "noi_dung": "x", "so_luong": 1, "so_tien": 70})
        # Sau ngày xem: không được tính
        services.add_transfer(c, {"ngay": "2026-12-04", "so_tien": 7777, "nhan_vien": "A1"})

    def test_today_matches_day_summary(self):
        d = services.dashboard(self.conn, "2026-12-03")
        self.assertEqual(d["hom_nay"], services.day_summaries(self.conn, "2026-12-03", "2026-12-03")[0])
        self.assertEqual((d["hom_nay"]["tien_mat_nop"], d["hom_nay"]["chenh_lech"]), (1000, 0))
        self.assertEqual(d["giao_dich"]["hom_nay"], 2)

    def test_month_to_date_matches_report_totals(self):
        d = services.dashboard(self.conn, "2026-12-03")
        self.assertEqual((d["tu_ngay"], d["ngay"]), ("2026-12-01", "2026-12-03"))
        self.assertEqual(d["thang"], services.report(self.conn, "2026-12-01", "2026-12-03")["totals"])
        self.assertEqual(d["thang"]["ck_thuong"], 1000 + 200 + 400)       # không có 30/11 và 04/12
        self.assertEqual(d["thang"]["doanh_thu"], 3000 + 800 + 1500)
        self.assertEqual(d["giao_dich"]["thang"], 5)
        self.assertEqual(d["ung_tien_thang"], 70)
        self.assertEqual((d["so_ngay"], d["so_ngay_da_dem"]), (3, 2))

    def test_days_to_review(self):
        d = services.dashboard(self.conn, "2026-12-03")
        self.assertEqual(d["ngay_lech"], [{"ngay": "2026-12-01", "chenh_lech": -200}])
        self.assertEqual(d["ngay_chua_dem"], ["2026-12-02"])

    def test_top_staff_only_regular_staff(self):
        d = services.dashboard(self.conn, "2026-12-03")
        self.assertEqual([(s["ma"], s["tong"]) for s in d["top_nhan_vien"]], [("A1", 1400), ("B2", 200)])

    def test_day_without_data(self):
        d = services.dashboard(self.conn, "2026-12-20")
        self.assertFalse(d["hom_nay"]["da_dem"])
        self.assertEqual(d["hom_nay"]["doanh_thu"], 0)
        self.assertEqual(d["giao_dich"]["hom_nay"], 0)
        self.assertEqual(d["thang"]["ck_thuong"], 1000 + 200 + 400 + 7777)  # lũy kế tới 20/12 có cả 04/12

    def test_api(self):
        self.conn.commit()
        client = create_app(self.engine, self.settings).test_client()
        r = client.get("/api/dashboard?ngay=2026-12-03")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["thang"]["ck_thuong"], 1600)
        today = client.get("/api/dashboard").get_json()
        self.assertEqual(today["ngay"], date.today().isoformat())
        self.assertEqual(client.get("/api/dashboard?ngay=31-12-2026").status_code, 400)


@unittest.skipUnless(SAMPLE.exists(), "cần CHUYEN_TIEN_SAMPLE (file Excel gốc)")
class DashboardSampleTests(unittest.TestCase):
    """Với dữ liệu thật: tổng quan của từng tháng bằng đúng tổng của báo cáo cùng khoảng."""

    @classmethod
    def setUpClass(cls):
        cls.engine, _ = new_database()
        with cls.engine.begin() as conn:
            importer.import_xlsx(conn, str(SAMPLE))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def test_each_month_matches_report(self):
        with self.engine.connect() as c:
            months = [r[0] for r in c.exec_driver_sql(
                "SELECT DISTINCT date_trunc('month', ngay)::date FROM transfers ORDER BY 1")]
            self.assertTrue(months)
            for m in months:
                last = services.day_summaries(c, m, None)
                end = max(d["ngay"] for d in last if d["ngay"][:7] == m.isoformat()[:7])
                d = services.dashboard(c, end)
                self.assertEqual(d["thang"], services.report(c, m, end)["totals"], m)
                self.assertEqual(d["hom_nay"], services.day_summaries(c, end, end)[0], end)


class UiTests(unittest.TestCase):
    def test_tabs_present(self):
        engine, settings = new_database()
        try:
            client = create_app(engine, settings).test_client()
            with client.get("/") as page:
                html = page.get_data(as_text=True)
            for marker in ('data-tab="dashboard" class="active"', 'id="tab-dashboard"', 'id="tab-backup"',
                           'id="bk-create"', 'id="bk-table"'):
                self.assertIn(marker, html)
            self.assertNotIn("SQLite", html)   # hướng dẫn sao lưu cũ của bản SQLite đã bỏ
            with client.get("/static/app.js") as js:
                text = js.get_data(as_text=True)
            for marker in ("/api/dashboard", "/api/backups/restore", "confirm: true"):
                self.assertIn(marker, text)
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
