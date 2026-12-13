"""Máy chủ Flask: giao diện web và API JSON."""
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import date
from io import BytesIO
from pathlib import Path

from flask import Flask, g, jsonify, request, send_file, send_from_directory
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, OperationalError

from . import backup, config, database, db, exporter, importer, schema, services

STATIC_DIR = Path(__file__).resolve().parent / "static"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DB_LOST = "Mất kết nối database. Kiểm tra dịch vụ PostgreSQL đang chạy rồi thử lại."
DB_BUSY = "Database đang bận (thao tác khác đang chạy). Chưa lưu gì, hãy thử lại sau ít giây."
BUSY_SQLSTATES = {"55P03", "40P01"}  # lock_not_available (hết lock_timeout), deadlock_detected
IMPORT_LOCK_TIMEOUT = "5s"


def _sqlstate(err):
    return getattr(getattr(err, "orig", None), "sqlstate", None)


# Thao tác dài: khi đóng cửa sổ, launcher chờ các thao tác này chạy xong rồi mới tắt
LONG_OPERATIONS = {("POST", "/api/import"), ("POST", "/api/backups"), ("POST", "/api/backups/restore"),
                   ("POST", "/api/schema/upgrade")}


class BusyTracker:
    """Đếm số thao tác dài đang chạy (nhập Excel, sao lưu, khôi phục, nâng cấp cấu trúc)."""

    def __init__(self):
        self._count = 0
        self._cond = threading.Condition()

    def enter(self):
        with self._cond:
            self._count += 1

    def leave(self):
        with self._cond:
            self._count -= 1
            self._cond.notify_all()

    @contextmanager
    def running(self):
        self.enter()
        try:
            yield
        finally:
            self.leave()

    @property
    def count(self):
        with self._cond:
            return self._count

    def wait_idle(self, timeout=None):
        """Chờ tới khi không còn thao tác dài nào. Trả True nếu đã rảnh."""
        with self._cond:
            return self._cond.wait_for(lambda: self._count == 0, timeout)


def _ok(flag):
    if flag:
        return jsonify(ok=True)
    return jsonify(error="Không tìm thấy dữ liệu cần thao tác"), 404


def create_app(engine=None, settings=None, startup_error=None):
    """engine/settings: truyền vào khi kiểm thử; mặc định đọc config.ini + pgpass.
    startup_error: (thông báo, chi tiết) khi không bật được PostgreSQL tích hợp; giao diện hiện trang hướng dẫn."""
    app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
    state = {"ready": None}

    if startup_error is not None:
        engine = None
        state["ready"] = db.Readiness(False, startup_error[0], startup_error[1], code=db.EMBEDDED_FAILED)
    elif engine is None:
        try:
            settings = settings or config.load_db_settings()
            engine = database.make_engine(settings)
        except config.ConfigError as exc:
            state["ready"] = db.Readiness(False, str(exc), code=db.CONFIG_ERROR)
    elif settings is None:  # chỉ truyền engine: lấy host/port/db/user từ chính engine
        u = engine.url
        settings = config.DbSettings(host=u.host, port=u.port or 5432, dbname=u.database, user=u.username)
    app.config["DB_ENGINE"] = engine
    busy = app.config["BUSY"] = BusyTracker()
    lock = threading.Lock()  # Flask chạy nhiều luồng: chỉ một luồng kiểm tra/chuẩn bị database

    def ready():
        """Kiểm tra (lại) database cho tới khi sẵn sàng: PostgreSQL bật muộn vẫn dùng được."""
        with lock:
            if engine is not None and not (state["ready"] and state["ready"].ok):
                state["ready"] = db.prepare(engine, settings)
            return state["ready"]

    def db_error_response(err):
        if _sqlstate(err) in BUSY_SQLSTATES:  # chờ khóa quá lâu / deadlock: transaction bị hủy, kết nối vẫn tốt
            return jsonify(error=DB_BUSY), 503
        if err.connection_invalidated or isinstance(err, OperationalError):
            state["ready"] = None  # request sau sẽ kiểm tra lại kết nối
            return jsonify(error=DB_LOST), 503
        app.logger.exception("Lỗi database")
        return jsonify(error="Lỗi database, thao tác đã được hủy (không lưu gì).",
                       detail=str(err.orig).strip() if err.orig is not None else ""), 500

    ready()

    @app.before_request
    def mark_busy():  # đăng ký TRƯỚC open_db; kết thúc ở teardown (sau cả lúc commit)
        if (request.method, request.path) in LONG_OPERATIONS:
            busy.enter()
            g.busy = True

    # Mỗi request API = một transaction: thành công thì commit, lỗi thì rollback toàn bộ.
    @app.before_request
    def open_db():
        # /api/backups* không cần bảng sẵn sàng: khôi phục là cách sửa database hỏng / sai phiên bản
        if (not request.path.startswith("/api/") or request.path == "/api/status"
                or request.path.startswith("/api/backups") or request.path == "/api/schema/upgrade"):
            return None
        r = ready()
        if not r.ok:
            return jsonify(error=r.message, detail=r.detail, code=r.code), 503
        g.db = engine.connect()
        g.tx = g.db.begin()
        return None

    @app.after_request
    def finish_db(response):
        tx = g.pop("tx", None)
        if tx is not None and tx.is_active:
            if response.status_code >= 400:
                tx.rollback()
                return response
            try:
                tx.commit()
            except DBAPIError as err:  # lỗi ngay lúc commit (vd. mất kết nối): không lưu gì, báo rõ
                body, code = db_error_response(err)
                return app.make_response((body, code))
        return response

    @app.teardown_request
    def close_db(_exc):
        g.pop("tx", None)
        conn = g.pop("db", None)
        try:
            if conn is not None:
                conn.close()  # transaction chưa commit (do lỗi) sẽ bị rollback
        finally:
            if g.pop("busy", False):
                busy.leave()

    @app.errorhandler(services.ValidationError)
    def handle_validation(err):
        return jsonify(error=str(err)), 400

    @app.errorhandler(backup.BackupError)
    def handle_backup_error(err):
        # outcome: "rolled_back" = chắc chắn không đổi; "unknown" = cần kiểm tra; None = lỗi khác
        return jsonify(error=str(err), outcome=err.outcome), 500

    @app.errorhandler(DBAPIError)
    def handle_db_error(err):
        return db_error_response(err)

    @app.errorhandler(db.UpgradeError)
    def handle_upgrade_error(err):
        return jsonify(error=str(err), outcome=err.outcome,
                       backup=err.backup.name if err.backup else None), 500

    @app.get("/api/status")
    def status():
        r = ready()
        return jsonify(ok=r.ok, code=r.code, message=r.message, detail=r.detail, can_upgrade=r.can_upgrade)

    @app.post("/api/schema/upgrade")
    def upgrade_schema():
        """Nâng cấp cấu trúc database: chỉ khi cấu trúc cũ hơn ứng dụng, sau khi sao lưu,
        và người dùng đã xác nhận (confirm = true)."""
        need_engine()
        if body().get("confirm") is not True:
            return jsonify(error="Cần xác nhận nâng cấp (database sẽ được sao lưu trước)."), 400
        current = schema.schema_state(engine)
        if current.code != schema.OUTDATED:
            return jsonify(error=f"Không cần / không thể nâng cấp: {current.message}", outcome=db.UNCHANGED), 409
        with lock:  # không cho request khác kiểm tra/chuẩn bị database giữa chừng
            state["ready"] = None
            try:
                result = db.upgrade_schema(engine, settings)
            finally:
                state["ready"] = None  # request sau kiểm tra lại từ đầu
        return jsonify(ok=True, outcome=db.UPGRADED, before=result.before, after=result.after,
                       backup=result.backup.name)

    def body():
        return request.get_json(silent=True) or {}

    def period():
        s = request.args.get("from") or None
        e = request.args.get("to") or None
        return (services.parse_date(s) if s else None,
                services.parse_date(e) if e else None)

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/api/meta")
    def meta():
        return jsonify(
            menh_gia=config.MENH_GIA,
            loai=[{"value": k, "label": v} for k, v in config.LOAI_LABEL.items()],
            today=date.today().isoformat(),
        )

    # ----- Điếm tiền -----
    @app.get("/api/cash/<ngay>")
    def get_cash(ngay):
        return jsonify(services.get_cash(g.db, services.parse_date(ngay)))

    @app.put("/api/cash/<ngay>")
    def put_cash(ngay):
        ngay = services.parse_date(ngay)
        b = body()
        services.save_cash(g.db, ngay, b.get("counts"), b.get("doanh_thu"), b.get("ghi_chu"))
        return jsonify(services.get_cash(g.db, ngay))

    # ----- Ứng tiền quầy -----
    @app.get("/api/advances")
    def list_advances():
        s, e = period()
        return jsonify(services.list_advances(g.db, s, e))

    @app.post("/api/advances")
    def add_advance():
        return jsonify(id=services.add_advance(g.db, body())), 201

    @app.delete("/api/advances/<int:aid>")
    def del_advance(aid):
        return _ok(services.delete_advance(g.db, aid))

    # ----- Chuyển khoản -----
    @app.get("/api/transfers")
    def list_transfers():
        s, e = period()
        return jsonify(services.list_transfers(g.db, s, e, request.args.get("nhan_vien")))

    @app.post("/api/transfers")
    def add_transfer():
        return jsonify(id=services.add_transfer(g.db, body())), 201

    @app.put("/api/transfers/<int:tid>")
    def update_transfer(tid):
        return _ok(services.update_transfer(g.db, tid, body()))

    @app.delete("/api/transfers/<int:tid>")
    def delete_transfer(tid):
        return _ok(services.delete_transfer(g.db, tid))

    # ----- MasterCard -----
    @app.get("/api/mastercard")
    def list_mastercard():
        s, e = period()
        return jsonify(services.list_mastercard(g.db, s, e))

    @app.put("/api/mastercard/<ngay>")
    def put_mastercard(ngay):
        ngay = services.parse_date(ngay)
        warning = services.save_mastercard(g.db, ngay, body())
        return jsonify(ok=True, warning=warning)

    @app.delete("/api/mastercard/<ngay>")
    def delete_mastercard(ngay):
        return _ok(services.delete_mastercard(g.db, services.parse_date(ngay)))

    # ----- Nhân viên -----
    @app.get("/api/staff")
    def list_staff():
        return jsonify(services.list_staff(g.db))

    @app.put("/api/staff")
    def put_staff():
        b = body()
        services.upsert_staff(g.db, b.get("ma"), b.get("ho_ten"),
                              b.get("loai") or config.LOAI_NHAN_VIEN)
        return jsonify(ok=True)

    @app.delete("/api/staff/<path:ma_key>")
    def delete_staff(ma_key):
        return _ok(services.delete_staff(g.db, ma_key))

    # ----- Báo cáo, nhập, xuất -----
    @app.get("/api/dashboard")
    def dashboard():
        return jsonify(services.dashboard(g.db, request.args.get("ngay") or date.today()))

    @app.get("/api/report")
    def report():
        s, e = period()
        return jsonify(services.report(g.db, s, e))

    @app.post("/api/import")
    def import_file():
        f = request.files.get("file")
        if f is None or not f.filename.lower().endswith(".xlsx"):
            return jsonify(error="Hãy chọn file .xlsx"), 400
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        try:
            f.save(path)
            # Khóa ghi các bảng TRƯỚC khi backup (trong chính transaction nhập): không request nào ghi chen
            # vào giữa backup và lúc nhập xong, nên backup chứa đúng dữ liệu sắp bị thay. pg_dump chỉ cần
            # khóa ACCESS SHARE (tương thích). Chờ khóa quá lâu / deadlock -> 503 "đang bận", chưa đổi gì.
            g.db.execute(text(f"SET LOCAL lock_timeout = '{IMPORT_LOCK_TIMEOUT}'"))
            g.db.execute(text("LOCK TABLE " + ", ".join(backup.DATA_TABLES) + " IN SHARE ROW EXCLUSIVE MODE"))
            # Nhập Excel thay toàn bộ dữ liệu: luôn backup trước, backup lỗi thì không nhập
            try:
                saved = backup.create_backup(engine, settings, "truoc_nhap_excel")
            except backup.BackupError as exc:
                return jsonify(error=f"Không sao lưu được nên CHƯA nhập (dữ liệu không đổi). {exc}"), 500
            stats = importer.import_xlsx(g.db, path)
        finally:
            os.remove(path)
        return jsonify(ok=True, stats=stats, backup=saved.name)

    # ----- Sao lưu / khôi phục -----
    def need_engine():
        if engine is None:
            r = ready()
            raise backup.BackupError(r.message)

    @app.get("/api/backups")
    def list_backups():
        return jsonify(dir=str(config.backup_dir()), items=[b.to_json() for b in backup.list_backups()])

    @app.post("/api/backups")
    def create_backup():
        need_engine()
        return jsonify(backup.create_backup(engine, settings, "thu_cong").to_json()), 201

    @app.post("/api/backups/restore")
    def restore_backup():
        need_engine()
        b = body()
        path = backup.resolve_name(b.get("name"))
        if b.get("confirm") is not True:
            info = backup.restore_backup(engine, settings, path, confirm=False)
            return jsonify(error="Cần xác nhận khôi phục (database hiện tại sẽ được backup trước).",
                           backup=info.to_json()), 400
        with lock:  # không cho request khác kiểm tra/chuẩn bị database giữa chừng
            state["ready"] = None
            try:
                result = backup.restore_backup(engine, settings, path, confirm=True)
            finally:
                state["ready"] = None  # kiểm tra lại database (phiên bản bảng) ở request sau
        return jsonify(ok=True, outcome=result.outcome, restored=result.restored.name,
                       safety_backup=result.safety_backup.name, schema_state=result.schema_state,
                       content_verified=result.content_verified)

    @app.get("/api/export")
    def export():
        s, e = period()
        wb = exporter.build_workbook(g.db, s, e)
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        name = f"bao_cao_{s or 'tat_ca'}_{e or 'tat_ca'}.xlsx"
        return send_file(buf, as_attachment=True, download_name=name, mimetype=XLSX_MIME)

    return app
