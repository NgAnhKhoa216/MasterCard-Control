"""Nghiệp vụ: điếm tiền, MasterCard, chuyển khoản, ứng tiền, nhân viên, báo cáo.

`conn` là một sqlalchemy.engine.Connection đã nằm trong transaction. Các hàm ở đây không tự
commit: người gọi quyết định (web.py: một transaction cho mỗi request, lỗi thì rollback).

Ngày: database dùng kiểu DATE; dữ liệu trả ra vẫn là chuỗi 'YYYY-MM-DD' như bản SQLite.
Tiền: số nguyên VND (BIGINT). Mọi SUM() được ép ::bigint để không trả về Decimal.
"""
import math
from datetime import date

from sqlalchemy import text

from . import config


class ValidationError(ValueError):
    """Dữ liệu nhập vào không hợp lệ."""


# Loại giao dịch -> trường tổng hợp tương ứng
KEY_BY_LOAI = {
    config.LOAI_NHAN_VIEN: "ck_thuong",
    config.LOAI_VAT: "ck_vat",
    config.LOAI_COC: "ck_coc",
    config.LOAI_SAU_24H: "ck_sau24h",
}

INT_MAX = 2**31 - 1      # cột INTEGER (bill_so, số lượng ứng tiền)
BIGINT_MAX = 2**63 - 1   # cột BIGINT (tiền)
# Số tờ: giới hạn để mệnh giá × số tờ và tổng của chúng không tràn BIGINT
MAX_SO_TO = 10**12

SUM_FIELDS = [
    "doanh_thu", "mastercard", "may_a", "may_g", "phi_phuc_vu",
    "ck_thuong", "ck_sau24h", "ck_coc", "ck_vat",
    "tien_mat_nop", "tong_dem", "chenh_lech",
]


# ---------- Tiện ích ----------
def parse_date(value):
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        raise ValidationError(f"Ngày không hợp lệ: {value!r} (định dạng YYYY-MM-DD)")


def _day(value):
    """Ngày để truyền vào câu SQL (kiểu date), đã kiểm tra hợp lệ."""
    return date.fromisoformat(parse_date(value))


def _iso(value):
    """Ngày đọc từ database -> 'YYYY-MM-DD'."""
    return value.isoformat() if value is not None else None


def to_money(value, field, default=0, max_value=BIGINT_MAX):
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, bool):
        raise ValidationError(f"{field} phải là số")
    if isinstance(value, str):
        cleaned = value.strip().replace(".", "").replace(",", "")
        try:
            n = int(cleaned)
        except ValueError:
            raise ValidationError(f"{field} phải là số nguyên")
    elif isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValidationError(f"{field} phải là số")
        n = int(round(value))
    else:
        raise ValidationError(f"{field} phải là số")
    if n < 0:
        raise ValidationError(f"{field} không được âm")
    if n > max_value:
        raise ValidationError(f"{field} quá lớn (tối đa {fmt_money(max_value)})")
    return n


def fmt_money(n):
    return f"{int(n):,}".replace(",", ".")


def _txt(value):
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _truthy(value):
    return value in (True, 1, "1", "x", "X", "true", "on")


def _range(column, start, end):
    """Điều kiện lọc ngày. `column` là tên cột cố định trong code, không phải dữ liệu người dùng."""
    parts, params = [], {}
    if start:
        parts.append(f"{column} >= :start")
        params["start"] = _day(start)
    if end:
        parts.append(f"{column} <= :end")
        params["end"] = _day(end)
    return (" AND ".join(parts) or "TRUE"), params


def _rows(conn, sql, params=None):
    return conn.execute(text(sql), params or {}).mappings()


# ---------- Tổng hợp theo ngày (logic giống sheet "Điếm Tiền") ----------
def _finish(s):
    # DOANH THU - MASTER CARD - CHUYỂN KHOẢN - SAU 24H - KHÁCH CỌC - CK VAT
    s["tien_mat_nop"] = (
        s["doanh_thu"] - s["mastercard"] - s["ck_thuong"]
        - s["ck_sau24h"] - s["ck_coc"] - s["ck_vat"]
    )
    # Dương = đếm được nhiều hơn số phải nộp (dư); âm = thiếu.
    # Chỉ tính cho ngày đã có đếm tiền; ngày chưa đếm thì chênh lệch = 0.
    s["chenh_lech"] = (s["tong_dem"] - s["tien_mat_nop"]) if s.get("da_dem") else 0
    return s


def empty_summary(ngay):
    return _finish({"ngay": ngay, "da_dem": False, **{f: 0 for f in SUM_FIELDS}})


def day_summaries(conn, start=None, end=None):
    """Trả về danh sách tổng hợp theo ngày trong khoảng [start, end] (chỉ ngày có dữ liệu)."""
    days = {}

    def get(ngay):
        if ngay not in days:
            days[ngay] = empty_summary(ngay)
        return days[ngay]

    w, p = _range("t.ngay", start, end)
    for r in _rows(
        conn,
        f"""SELECT t.ngay, COALESCE(s.loai, 'nhan_vien') AS loai, SUM(t.so_tien)::bigint AS tong
            FROM transfers t
            LEFT JOIN staff s ON s.ma_key = lower(trim(t.nhan_vien))
            WHERE {w} GROUP BY t.ngay, COALESCE(s.loai, 'nhan_vien')""",
        p,
    ):
        key = KEY_BY_LOAI.get(r["loai"], "ck_thuong")
        get(_iso(r["ngay"]))[key] += r["tong"]

    w, p = _range("ngay", start, end)
    for r in _rows(conn, f"SELECT ngay, tong, may_a, may_g, phi_phuc_vu FROM mastercard_days WHERE {w}", p):
        s = get(_iso(r["ngay"]))
        s["mastercard"] += r["tong"]
        s["may_a"] += r["may_a"]
        s["may_g"] += r["may_g"]
        s["phi_phuc_vu"] += r["phi_phuc_vu"]

    for r in _rows(conn, f"SELECT ngay, doanh_thu FROM daily_close WHERE {w}", p):
        get(_iso(r["ngay"]))["doanh_thu"] += r["doanh_thu"]

    for r in _rows(
        conn,
        f"SELECT ngay, SUM(menh_gia * so_luong)::bigint AS tong FROM cash_counts WHERE {w} GROUP BY ngay",
        p,
    ):
        s = get(_iso(r["ngay"]))
        s["tong_dem"] += r["tong"]
        s["da_dem"] = True

    return [_finish(days[k]) for k in sorted(days)]


def totals(rows):
    t = {f: 0 for f in SUM_FIELDS}
    for r in rows:
        for f in SUM_FIELDS:
            t[f] += r[f]
    return t


# ---------- Điếm tiền ----------
def get_cash(conn, ngay):
    ngay = parse_date(ngay)
    counts = {m: 0 for m in config.MENH_GIA}
    for r in _rows(conn, "SELECT menh_gia, so_luong FROM cash_counts WHERE ngay = :ngay", {"ngay": _day(ngay)}):
        if r["menh_gia"] in counts:
            counts[r["menh_gia"]] = r["so_luong"]
    dc = _rows(conn, "SELECT doanh_thu, ghi_chu FROM daily_close WHERE ngay = :ngay",
               {"ngay": _day(ngay)}).first()
    rows = day_summaries(conn, ngay, ngay)
    return {
        "ngay": ngay,
        "counts": {str(k): v for k, v in counts.items()},
        "doanh_thu": dc["doanh_thu"] if dc else 0,
        "ghi_chu": (dc["ghi_chu"] or "") if dc else "",
        "summary": rows[0] if rows else empty_summary(ngay),
    }


def save_cash(conn, ngay, counts, doanh_thu, ghi_chu):
    ngay = _day(ngay)
    revenue = to_money(doanh_thu, "Doanh thu")
    counts = counts or {}
    qtys = {
        m: to_money(counts.get(str(m), counts.get(m)), f"Số tờ {fmt_money(m)}", max_value=MAX_SO_TO)
        for m in config.MENH_GIA
    }
    conn.execute(
        text("""INSERT INTO daily_close (ngay, doanh_thu, ghi_chu) VALUES (:ngay, :doanh_thu, :ghi_chu)
                ON CONFLICT (ngay) DO UPDATE SET doanh_thu = excluded.doanh_thu,
                                                 ghi_chu = excluded.ghi_chu"""),
        {"ngay": ngay, "doanh_thu": revenue, "ghi_chu": _txt(ghi_chu)},
    )
    conn.execute(
        text("""INSERT INTO cash_counts (ngay, menh_gia, so_luong) VALUES (:ngay, :menh_gia, :so_luong)
                ON CONFLICT (ngay, menh_gia) DO UPDATE SET so_luong = excluded.so_luong"""),
        [{"ngay": ngay, "menh_gia": m, "so_luong": q} for m, q in qtys.items()],
    )


# ---------- Ứng tiền quầy ----------
def list_advances(conn, start=None, end=None):
    w, p = _range("ngay", start, end)
    items = []
    for r in _rows(conn, f"""SELECT id, ngay, noi_dung, so_luong, so_tien, nguoi
                             FROM advances WHERE {w} ORDER BY ngay, id""", p):
        d = dict(r)
        d["ngay"] = _iso(d["ngay"])
        items.append(d)
    return {"items": items, "tong": sum(i["so_tien"] for i in items)}


def _clean_advance(data):
    noi = _txt(data.get("noi_dung"))
    if not noi:
        raise ValidationError("Nhập nội dung ứng tiền")
    so_tien = to_money(data.get("so_tien"), "Số tiền")
    if so_tien <= 0:
        raise ValidationError("Số tiền phải lớn hơn 0")
    return {
        "ngay": _day(data.get("ngay")),
        "noi_dung": noi,
        "so_luong": to_money(data.get("so_luong"), "Số lượng", default=None, max_value=INT_MAX),
        "so_tien": so_tien,
        "nguoi": _txt(data.get("nguoi")),
    }


def add_advance(conn, data):
    row = _clean_advance(data)
    return conn.execute(
        text("""INSERT INTO advances (ngay, noi_dung, so_luong, so_tien, nguoi)
                VALUES (:ngay, :noi_dung, :so_luong, :so_tien, :nguoi) RETURNING id"""),
        row,
    ).scalar_one()


def delete_advance(conn, aid):
    return conn.execute(text("DELETE FROM advances WHERE id = :id"), {"id": aid}).rowcount > 0


# ---------- Chuyển khoản ----------
def _clean_transfer(data):
    ngay = parse_date(data.get("ngay"))
    so_tien = to_money(data.get("so_tien"), "Số tiền")
    if so_tien <= 0:
        raise ValidationError("Số tiền phải lớn hơn 0")
    bill_so = to_money(data.get("bill_so"), "Bill số", default=None, max_value=INT_MAX)
    noi_dung = _txt(data.get("noi_dung"))
    if not noi_dung and bill_so:
        # Cùng cách đặt tên như file gốc: N456-<số bill>-<ddmm>
        noi_dung = f"N456-{bill_so:02d}-{date.fromisoformat(ngay):%d%m}"
    return {
        "ngay": date.fromisoformat(ngay),
        "bill": _txt(data.get("bill")),
        "so_tien": so_tien,
        "bill_so": bill_so,
        "noi_dung": noi_dung,
        "da_chuyen": _truthy(data.get("da_chuyen")),
        "nhan_vien": _txt(data.get("nhan_vien")),
        "ghi_chu": _txt(data.get("ghi_chu")),
    }


def add_transfer(conn, data):
    row = _clean_transfer(data)
    return conn.execute(
        text("""INSERT INTO transfers (ngay, bill, so_tien, bill_so, noi_dung, da_chuyen, nhan_vien, ghi_chu)
                VALUES (:ngay, :bill, :so_tien, :bill_so, :noi_dung, :da_chuyen, :nhan_vien, :ghi_chu)
                RETURNING id"""),
        row,
    ).scalar_one()


def update_transfer(conn, tid, data):
    row = _clean_transfer(data)
    cur = conn.execute(
        text("""UPDATE transfers SET ngay = :ngay, bill = :bill, so_tien = :so_tien, bill_so = :bill_so,
                                     noi_dung = :noi_dung, da_chuyen = :da_chuyen,
                                     nhan_vien = :nhan_vien, ghi_chu = :ghi_chu
                WHERE id = :id"""),
        {**row, "id": tid},
    )
    return cur.rowcount > 0


def delete_transfer(conn, tid):
    return conn.execute(text("DELETE FROM transfers WHERE id = :id"), {"id": tid}).rowcount > 0


def list_transfers(conn, start=None, end=None, nhan_vien=None, limit=None):
    w, p = _range("t.ngay", start, end)
    if nhan_vien and nhan_vien.strip():
        w += " AND lower(trim(t.nhan_vien)) = :nhan_vien"
        p["nhan_vien"] = nhan_vien.strip().lower()
    agg = _rows(
        conn, f"SELECT COUNT(*) AS n, COALESCE(SUM(t.so_tien), 0)::bigint AS tong FROM transfers t WHERE {w}", p
    ).one()
    sql = f"""SELECT t.id, t.ngay, t.bill, t.so_tien, t.bill_so, t.noi_dung, t.da_chuyen,
                     t.nhan_vien, t.ghi_chu,
                     COALESCE(s.ho_ten, '') AS ten_nhan_vien,
                     COALESCE(s.loai, 'nhan_vien') AS loai
              FROM transfers t
              LEFT JOIN staff s ON s.ma_key = lower(trim(t.nhan_vien))
              WHERE {w} ORDER BY t.ngay DESC, t.id DESC"""
    params = dict(p)
    if limit:
        sql += " LIMIT :limit"
        params["limit"] = int(limit)
    items = []
    for r in _rows(conn, sql, params):
        d = dict(r)
        d["ngay"] = _iso(d["ngay"])
        d["da_chuyen"] = bool(d["da_chuyen"])
        d["loai_label"] = config.LOAI_LABEL.get(d["loai"], d["loai"])
        items.append(d)
    return {"items": items, "so_luong": agg["n"], "tong": agg["tong"]}


# ---------- Nhân viên ----------
def list_staff(conn):
    rows = [dict(r) for r in _rows(conn, "SELECT ma_key, ma, ho_ten, loai FROM staff")]
    known = {r["ma_key"] for r in rows}
    # Mã xuất hiện trong giao dịch nhưng chưa khai báo: vẫn hiển thị để có thể đặt tên.
    # Cùng một mã viết hoa/thường khác nhau: hiển thị cách viết xuất hiện ĐẦU TIÊN (id nhỏ nhất).
    for r in _rows(
        conn, """SELECT trim(nhan_vien) AS ma FROM transfers
                 WHERE trim(COALESCE(nhan_vien, '')) <> ''
                 GROUP BY trim(nhan_vien) ORDER BY MIN(id)"""
    ):
        key = r["ma"].lower()
        if key not in known:
            known.add(key)
            rows.append({"ma_key": key, "ma": r["ma"], "ho_ten": "", "loai": config.LOAI_NHAN_VIEN})
    for r in rows:
        r["loai_label"] = config.LOAI_LABEL.get(r["loai"], r["loai"])
    rows.sort(key=lambda r: r["ma"].lower())
    return rows


def upsert_staff(conn, ma, ho_ten, loai):
    ma = _txt(ma)
    if not ma:
        raise ValidationError("Nhập mã nhân viên")
    if loai not in config.LOAI_LABEL:
        raise ValidationError("Loại đối tượng không hợp lệ")
    conn.execute(
        text("""INSERT INTO staff (ma_key, ma, ho_ten, loai) VALUES (:ma_key, :ma, :ho_ten, :loai)
                ON CONFLICT (ma_key) DO UPDATE SET ma = excluded.ma,
                                                   ho_ten = excluded.ho_ten,
                                                   loai = excluded.loai"""),
        {"ma_key": ma.lower(), "ma": ma, "ho_ten": _txt(ho_ten), "loai": loai},
    )


def delete_staff(conn, ma_key):
    return conn.execute(
        text("DELETE FROM staff WHERE ma_key = :ma_key"), {"ma_key": ma_key.strip().lower()}
    ).rowcount > 0


# ---------- MasterCard ----------
def list_mastercard(conn, start=None, end=None):
    w, p = _range("ngay", start, end)
    items = []
    for r in _rows(conn, f"""SELECT ngay, tong, may_a, may_g, phi_phuc_vu, ghi_chu
                             FROM mastercard_days WHERE {w} ORDER BY ngay""", p):
        d = dict(r)
        d["ngay"] = _iso(d["ngay"])
        items.append(d)
    tot = {k: sum(i[k] for i in items) for k in ("tong", "may_a", "may_g", "phi_phuc_vu")}
    return {"items": items, "tong": tot}


def save_mastercard(conn, ngay, data):
    """Lưu một ngày MasterCard. Trả về cảnh báo nếu Máy A + Máy G khác tổng."""
    ngay = _day(ngay)
    may_a = to_money(data.get("may_a"), "Máy A")
    may_g = to_money(data.get("may_g"), "Máy G")
    tong = to_money(data.get("tong"), "Tổng MasterCard")
    if tong == 0 and (may_a or may_g):
        tong = may_a + may_g
    phi = to_money(data.get("phi_phuc_vu"), "Phí phục vụ")
    conn.execute(
        text("""INSERT INTO mastercard_days (ngay, tong, may_a, may_g, phi_phuc_vu, ghi_chu)
                VALUES (:ngay, :tong, :may_a, :may_g, :phi, :ghi_chu)
                ON CONFLICT (ngay) DO UPDATE SET tong = excluded.tong, may_a = excluded.may_a,
                    may_g = excluded.may_g, phi_phuc_vu = excluded.phi_phuc_vu,
                    ghi_chu = excluded.ghi_chu"""),
        {"ngay": ngay, "tong": tong, "may_a": may_a, "may_g": may_g, "phi": phi,
         "ghi_chu": _txt(data.get("ghi_chu"))},
    )
    if (may_a or may_g) and may_a + may_g != tong:
        return f"Máy A + Máy G = {fmt_money(may_a + may_g)} khác tổng {fmt_money(tong)}"
    return None


def delete_mastercard(conn, ngay):
    return conn.execute(
        text("DELETE FROM mastercard_days WHERE ngay = :ngay"), {"ngay": _day(ngay)}
    ).rowcount > 0


# ---------- Báo cáo ----------
def report(conn, start=None, end=None):
    days = day_summaries(conn, start, end)
    w, p = _range("t.ngay", start, end)
    staff = []
    for r in _rows(
        conn,
        f"""SELECT COALESCE(MAX(s.ma), MAX(t.nhan_vien)) AS ma,
                   COALESCE(MAX(s.ho_ten), '') AS ho_ten,
                   COALESCE(MAX(s.loai), 'nhan_vien') AS loai,
                   COUNT(*) AS so_giao_dich, SUM(t.so_tien)::bigint AS tong
            FROM transfers t
            LEFT JOIN staff s ON s.ma_key = lower(trim(t.nhan_vien))
            WHERE {w}
            GROUP BY COALESCE(s.ma_key, lower(trim(t.nhan_vien)))
            ORDER BY tong DESC, ma""",  # thêm "ma" để thứ tự cố định khi tổng tiền bằng nhau
        p,
    ):
        d = dict(r)
        d["loai_label"] = config.LOAI_LABEL.get(d["loai"], d["loai"])
        staff.append(d)
    return {"from": start, "to": end, "days": days, "totals": totals(days), "staff": staff}


# ---------- Tổng quan (Dashboard): hôm nay + lũy kế từ đầu tháng ----------
def dashboard(conn, ngay):
    """Số liệu ngày `ngay` và lũy kế từ ngày 1 của tháng đến `ngay`.
    Chỉ cộng lại các số của day_summaries (cùng công thức với tab Điếm tiền / Báo cáo)."""
    day = _day(ngay)
    start = day.replace(day=1)
    days = day_summaries(conn, start, day)
    today = next((d for d in days if d["ngay"] == day.isoformat()), None) or empty_summary(day.isoformat())
    month = totals(days)
    # Ngày cần xem lại: đã đếm mà lệch, hoặc có doanh thu nhưng chưa đếm tiền
    lech = [{"ngay": d["ngay"], "chenh_lech": d["chenh_lech"]} for d in days if d["da_dem"] and d["chenh_lech"]]
    chua_dem = [d["ngay"] for d in days if d["doanh_thu"] and not d["da_dem"]]
    so_gd = _rows(conn, """SELECT COUNT(*) FILTER (WHERE ngay = :d) AS hom_nay, COUNT(*) AS thang
                           FROM transfers WHERE ngay BETWEEN :s AND :d""", {"s": start, "d": day}).one()
    staff = report(conn, start, day)["staff"]
    return {
        "ngay": day.isoformat(),
        "tu_ngay": start.isoformat(),
        "hom_nay": today,
        "thang": month,
        "so_ngay": len(days),
        "so_ngay_da_dem": sum(1 for d in days if d["da_dem"]),
        "giao_dich": {"hom_nay": so_gd["hom_nay"], "thang": so_gd["thang"]},
        "ung_tien_thang": list_advances(conn, start, day)["tong"],
        "ngay_lech": lech,
        "ngay_chua_dem": chua_dem,
        "top_nhan_vien": [s for s in staff if s["loai"] == config.LOAI_NHAN_VIEN][:5],
    }
