"""So sánh với bản v3 (SQLite): cùng một file Excel phải cho ra kết quả y hệt.

Kết quả chuẩn `data/golden/snapshot_v3_xlsx.json` được tạo bằng code v3 gốc (SQLite) từ file Excel
có mã sha256 ghi trong snapshot. Test chạy khi có CHUYEN_TIEN_SAMPLE trỏ đúng file đó; nếu file đã
được cập nhật (khác sha256) thì bỏ qua — cần tạo lại snapshot bằng code v3.
"""
import calendar
import hashlib
import json
import os
import unittest
from pathlib import Path

from app import importer, services

import test_app  # dùng chung cluster tạm và database mẫu
from test_app import new_database

SAMPLE = Path(os.environ.get("CHUYEN_TIEN_SAMPLE", "/khong/co/file/mau.xlsx"))
SNAPSHOT = Path(__file__).resolve().parent.parent / "data" / "golden" / "snapshot_v3_xlsx.json"


def setUpModule():
    test_app.setUpModule()


def tearDownModule():
    test_app.tearDownModule()


def _skip_reason():
    if not SAMPLE.exists():
        return "Không có file Excel mẫu (đặt CHUYEN_TIEN_SAMPLE)"
    if not SNAPSHOT.exists():
        return f"Không có kết quả chuẩn {SNAPSHOT}"
    return None


def _normalize(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def _staff_order(rows):
    # Bản v3 không cố định thứ tự khi tổng tiền bằng nhau; bản mới sắp thêm theo mã.
    return sorted(rows, key=lambda r: (-r["tong"], r["ma"] or ""))


@unittest.skipIf(_skip_reason(), _skip_reason() or "")
class GoldenXlsxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        digest = hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
        if digest != cls.expected["xlsx_sha256"]:
            raise unittest.SkipTest("File Excel đã thay đổi so với lúc tạo kết quả chuẩn")
        cls.engine, _ = new_database()
        with cls.engine.begin() as conn:
            cls.stats = importer.import_xlsx(conn, str(SAMPLE))
        cls.conn = cls.engine.connect()

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.engine.dispose()

    def check(self, key, actual):
        self.assertEqual(_normalize(actual), self.expected[key], key)

    def check_report(self, key, rep):
        exp = self.expected[key]
        got = _normalize(rep)
        self.assertEqual(got["days"], exp["days"], key)
        self.assertEqual(got["totals"], exp["totals"], key)
        self.assertEqual(_staff_order(got["staff"]), _staff_order(exp["staff"]), key)

    def test_import_stats(self):
        self.check("import_stats", self.stats)

    def test_report_all(self):
        self.check_report("report_all", services.report(self.conn))

    def test_reports_by_month(self):
        for m in range(1, 13):
            last = calendar.monthrange(2026, m)[1]  # snapshot v3 dùng "-31" (SQLite so chuỗi); kết quả như nhau
            rep = services.report(self.conn, f"2026-{m:02d}-01", f"2026-{m:02d}-{last:02d}")
            exp = self.expected["months"][str(m)]
            got = _normalize(rep)
            self.assertEqual(got["totals"], exp["totals"], f"tháng {m}")
            self.assertEqual(got["days"], exp["days"], f"tháng {m}")
            self.assertEqual(_staff_order(got["staff"]), _staff_order(exp["staff"]), f"tháng {m}")

    def test_staff(self):
        self.check("staff", services.list_staff(self.conn))

    def test_transfers(self):
        self.check("transfers", services.list_transfers(self.conn))
        self.check("transfers_ducth", services.list_transfers(self.conn, nhan_vien="ducth0236"))

    def test_mastercard_and_advances(self):
        self.check("mastercard", services.list_mastercard(self.conn))
        self.check("advances", services.list_advances(self.conn))

    def test_cash_day(self):
        self.check("cash_2026_12_12", services.get_cash(self.conn, "2026-12-12"))


if __name__ == "__main__":
    unittest.main()
