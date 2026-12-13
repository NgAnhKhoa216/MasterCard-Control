"""Xuất báo cáo ra file Excel (để lưu hoặc gửi cho người khác)."""
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import services

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(bold=True, color="FFFFFF")
MONEY_FORMAT = "#,##0"
DATE_FORMAT = "dd/mm/yyyy"


def _write_table(ws, headers, rows, money_cols=(), date_cols=(), total_row=None):
    ws.append(headers)
    for cell in ws[1]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in rows:
        ws.append(row)
    if total_row:
        ws.append(total_row)
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
    for r in range(2, ws.max_row + 1):
        for c in money_cols:
            ws.cell(r, c).number_format = MONEY_FORMAT
        for c in date_cols:
            ws.cell(r, c).number_format = DATE_FORMAT
    for idx, header in enumerate(headers, start=1):
        width = max(12, min(40, len(str(header)) + 4))
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"


def build_workbook(conn, start=None, end=None):
    wb = Workbook()

    # 1. Tổng hợp theo ngày
    days = services.day_summaries(conn, start, end)
    cols = [
        ("Ngày", "ngay"), ("Doanh thu", "doanh_thu"), ("MasterCard", "mastercard"),
        ("CK thường", "ck_thuong"), ("CK sau 24h", "ck_sau24h"), ("Khách cọc", "ck_coc"),
        ("CK VAT", "ck_vat"), ("Tiền mặt nộp về", "tien_mat_nop"), ("Tổng đếm", "tong_dem"),
        ("Dư (+) / Thiếu (-)", "chenh_lech"), ("Phí phục vụ", "phi_phuc_vu"),
    ]
    rows = []
    for d in days:
        row = []
        for _, k in cols:
            if k == "ngay":
                row.append(date.fromisoformat(d["ngay"]))
            elif k == "chenh_lech" and not d["da_dem"]:
                row.append(None)  # chưa đếm tiền ngày này
            else:
                row.append(d[k])
        rows.append(row)
    tot = services.totals(days)
    ws = wb.active
    ws.title = "Tổng hợp ngày"
    _write_table(
        ws, [c[0] for c in cols], rows,
        money_cols=range(2, len(cols) + 1), date_cols=(1,),
        total_row=["TỔNG"] + [tot[k] for _, k in cols[1:]],
    )

    # 2. Chuyển khoản chi tiết
    trs = services.list_transfers(conn, start, end)["items"]
    trs.sort(key=lambda t: (t["ngay"], t["id"]))
    ws = wb.create_sheet("Chuyển khoản")
    _write_table(
        ws,
        ["Ngày", "Bill", "Số tiền", "Bill số", "Nội dung", "Đã chuyển",
         "Mã NV", "Tên NV", "Loại", "Ghi chú"],
        [[date.fromisoformat(t["ngay"]), t["bill"], t["so_tien"], t["bill_so"], t["noi_dung"],
          "Có" if t["da_chuyen"] else "Không", t["nhan_vien"], t["ten_nhan_vien"],
          t["loai_label"], t["ghi_chu"]] for t in trs],
        money_cols=(3,), date_cols=(1,),
    )

    # 3. MasterCard
    mcs = services.list_mastercard(conn, start, end)["items"]
    ws = wb.create_sheet("MasterCard")
    _write_table(
        ws, ["Ngày", "Tổng", "Máy A", "Máy G", "Phí phục vụ", "Ghi chú"],
        [[date.fromisoformat(m["ngay"]), m["tong"], m["may_a"], m["may_g"],
          m["phi_phuc_vu"], m["ghi_chu"]] for m in mcs],
        money_cols=(2, 3, 4, 5), date_cols=(1,),
    )

    # 4. Tổng theo nhân viên
    staff = services.report(conn, start, end)["staff"]
    ws = wb.create_sheet("Nhân viên")
    _write_table(
        ws, ["Mã NV", "Tên", "Loại", "Số giao dịch", "Tổng tiền"],
        [[s["ma"], s["ho_ten"], s["loai_label"], s["so_giao_dich"], s["tong"]] for s in staff],
        money_cols=(5,),
    )

    # 5. Ứng tiền quầy
    advs = services.list_advances(conn, start, end)["items"]
    ws = wb.create_sheet("Ứng tiền")
    _write_table(
        ws, ["Ngày", "Nội dung", "Số lượng", "Số tiền", "Người"],
        [[date.fromisoformat(a["ngay"]), a["noi_dung"], a["so_luong"], a["so_tien"], a["nguoi"]]
         for a in advs],
        money_cols=(4,), date_cols=(1,),
    )
    return wb
