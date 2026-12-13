"""Nhập dữ liệu từ file Excel gốc (DBT CHUYỂN KHOẢN KHO ...xlsx).

Đọc giá trị đã tính sẵn (cached) của các công thức, nên không cần Excel để tính lại.
Lưu ý: khi nhập, dữ liệu chuyển khoản, MasterCard, doanh thu, điếm tiền và ứng tiền
hiện có sẽ được THAY THẾ bằng nội dung file.

`conn` phải nằm trong một transaction do người gọi quản lý: lỗi giữa chừng thì người gọi
rollback, dữ liệu cũ còn nguyên (web.py làm việc này cho mỗi request).
"""
import math
from collections import defaultdict
from datetime import date, datetime

import openpyxl
from sqlalchemy import text

from . import config
from .services import ValidationError

REQUIRED_SHEETS = ["DBT-2026", "MasterCard"]


def _day(v):
    """Ô ngày trong Excel -> date (None nếu không phải ngày)."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return None


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return v
    return None


def _int(v):
    n = _num(v)
    return int(round(n)) if n is not None else None


def _txt(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _pad(row, n):
    row = list(row)
    return row + [None] * (n - len(row))


def _cell(rows, r, c):
    """Đọc ô theo chỉ số 1-based (dòng r, cột c)."""
    if r - 1 < len(rows):
        return rows[r - 1][c - 1]
    return None


def import_xlsx(conn, path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        missing = [s for s in REQUIRED_SHEETS if s not in wb.sheetnames]
        if missing:
            raise ValidationError("File không đúng mẫu, thiếu sheet: " + ", ".join(missing))

        stats = {
            "chuyen_khoan": 0, "bo_qua": 0, "mastercard": 0,
            "ngay_doanh_thu": 0, "dem_tien": 0, "ung_tien": 0, "nhan_vien": 0,
        }
        for table in ("transfers", "mastercard_days", "daily_close", "cash_counts", "advances"):
            conn.execute(text(f"DELETE FROM {table}"))

        revenue = defaultdict(set)
        _import_transfers(conn, wb["DBT-2026"], stats, revenue)
        if revenue:
            conn.execute(
                text("INSERT INTO daily_close (ngay, doanh_thu) VALUES (:ngay, :doanh_thu)"),
                [{"ngay": ngay, "doanh_thu": round(sum(vals))} for ngay, vals in revenue.items()],
            )
        stats["ngay_doanh_thu"] = len(revenue)

        _import_mastercard(conn, wb["MasterCard"], stats)

        if "Điếm Tiền" in wb.sheetnames:
            _import_cash_sheet(conn, wb["Điếm Tiền"], stats)

        _import_staff(conn, wb, stats)
        return stats
    finally:
        wb.close()


def _import_transfers(conn, ws, stats, revenue):
    # Cột: B ngày, C bill, D doanh thu, E tiền CK, F bill số, G nội dung,
    #      H đã chuyển ('x'), I nhân viên, J ghi chú
    rows = []
    for row in ws.iter_rows(min_row=3, max_col=10, values_only=True):
        _, b, c, d, e, f, g, h, i, j = _pad(row, 10)
        ngay = _day(b)
        dv = _num(d)
        if ngay and dv is not None:
            revenue[ngay].add(dv)
        ev = _num(e)
        if ev is None or ev <= 0:
            continue
        if not ngay:
            stats["bo_qua"] += 1
            continue
        rows.append({
            "ngay": ngay, "bill": _txt(c), "so_tien": round(ev), "bill_so": _int(f), "noi_dung": _txt(g),
            "da_chuyen": (_txt(h) or "").lower() == "x", "nhan_vien": _txt(i), "ghi_chu": _txt(j),
        })
    if rows:
        conn.execute(
            text("""INSERT INTO transfers (ngay, bill, so_tien, bill_so, noi_dung, da_chuyen, nhan_vien, ghi_chu)
                    VALUES (:ngay, :bill, :so_tien, :bill_so, :noi_dung, :da_chuyen, :nhan_vien, :ghi_chu)"""),
            rows,
        )
    stats["chuyen_khoan"] += len(rows)


def _import_mastercard(conn, ws, stats):
    # Cột: A ngày, B tổng, C máy A, D máy G, E phí phục vụ, F ghi chú
    upsert = text("""INSERT INTO mastercard_days (ngay, tong, may_a, may_g, phi_phuc_vu, ghi_chu)
                     VALUES (:ngay, :tong, :may_a, :may_g, :phi, :ghi_chu)
                     ON CONFLICT (ngay) DO UPDATE SET tong = excluded.tong, may_a = excluded.may_a,
                         may_g = excluded.may_g, phi_phuc_vu = excluded.phi_phuc_vu,
                         ghi_chu = excluded.ghi_chu""")
    for row in ws.iter_rows(min_row=3, max_row=3000, max_col=6, values_only=True):
        a, b, c, d, e, f = _pad(row, 6)
        ngay = _day(a)
        tong = _num(b)
        if not ngay or tong is None:
            continue
        # Từng dòng một: ngày trùng thì dòng sau ghi đè dòng trước (như INSERT OR REPLACE cũ)
        conn.execute(upsert, {
            "ngay": ngay, "tong": round(tong), "may_a": round(_num(c) or 0), "may_g": round(_num(d) or 0),
            "phi": round(_num(e) or 0), "ghi_chu": _txt(f),
        })
        stats["mastercard"] += 1


def _import_cash_sheet(conn, ws, stats):
    rows = [_pad(r, 14) for r in ws.iter_rows(min_row=1, max_row=40, max_col=14, values_only=True)]
    ngay_dem = _day(_cell(rows, 1, 3))  # C1: ngày điếm tiền
    if not ngay_dem:
        return
    # A4:A12 mệnh giá, B4:B12 số lượng
    for r in range(4, 13):
        menh = _int(_cell(rows, r, 1))
        if menh in config.MENH_GIA:
            conn.execute(
                text("""INSERT INTO cash_counts (ngay, menh_gia, so_luong) VALUES (:ngay, :menh_gia, :so_luong)
                        ON CONFLICT (ngay, menh_gia) DO UPDATE SET so_luong = excluded.so_luong"""),
                {"ngay": ngay_dem, "menh_gia": menh, "so_luong": _int(_cell(rows, r, 2)) or 0},
            )
            stats["dem_tien"] += 1
    # I7:M.. ứng tiền quầy: I nội dung, J số lượng, K số tiền, L ngày, M người
    for r in range(7, 25):
        noi = _txt(_cell(rows, r, 9))
        tien = _num(_cell(rows, r, 11))
        if not noi or tien is None or "tổng" in noi.lower():
            continue
        conn.execute(
            text("""INSERT INTO advances (ngay, noi_dung, so_luong, so_tien, nguoi)
                    VALUES (:ngay, :noi_dung, :so_luong, :so_tien, :nguoi)"""),
            {"ngay": _day(_cell(rows, r, 12)) or ngay_dem, "noi_dung": noi,
             "so_luong": _int(_cell(rows, r, 10)), "so_tien": round(tien), "nguoi": _txt(_cell(rows, r, 13))},
        )
        stats["ung_tien"] += 1


def _import_staff(conn, wb, stats):
    special = {ma.lower(): loai for ma, loai, _ in config.MA_DAC_BIET}
    insert = text("""INSERT INTO staff (ma_key, ma, ho_ten, loai) VALUES (:ma_key, :ma, :ho_ten, :loai)
                     ON CONFLICT (ma_key) DO NOTHING""")

    def add(ma, ho_ten):
        key = _txt(ma)
        if not key:
            return
        cur = conn.execute(insert, {
            "ma_key": key.lower(), "ma": key, "ho_ten": _txt(ho_ten),
            "loai": special.get(key.lower(), config.LOAI_NHAN_VIEN),
        })
        stats["nhan_vien"] += cur.rowcount

    if "data" in wb.sheetnames:  # sheet ẩn: danh sách nhân viên (A,B) và (G,H)
        for row in wb["data"].iter_rows(min_row=2, max_row=200, max_col=8, values_only=True):
            a, b, *_, g, h = _pad(row, 8)
            add(a, b)
            add(g, h)
    if "NV CK" in wb.sheetnames:
        for row in wb["NV CK"].iter_rows(min_row=2, max_row=60, max_col=2, values_only=True):
            a, b = _pad(row, 2)
            add(a, b)
