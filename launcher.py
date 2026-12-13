"""Điểm khởi động cho người dùng: chạy máy chủ nội bộ (127.0.0.1) và mở cửa sổ phần mềm.

Chạy trực tiếp:  python launcher.py            (cửa sổ riêng, dùng pywebview / Microsoft Edge WebView2)
                 python launcher.py --browser  (mở bằng trình duyệt thay cho cửa sổ riêng)
Đóng gói .exe:   build_exe.bat
Tự kiểm tra:     QuanLyChuyenTien.exe --self-test [file_kết_quả]   (dùng sau khi build: file .exe có đủ
                 thư viện và tài nguyên không; bản phát hành thì thử luôn PostgreSQL đi kèm trong một thư mục
                 tạm; không đụng dữ liệu thật, không mở cửa sổ)

- Mặc định dùng PostgreSQL TÍCH HỢP (app/embedded_pg.py): bật khi mở phần mềm, tắt khi đóng. Chỉ một cửa sổ
  phần mềm được mở cùng lúc.
- Nếu config.ini có mục [database] (PostgreSQL cài riêng): phần mềm KHÔNG bao giờ bật, tắt hay khởi động lại
  dịch vụ PostgreSQL đó. Database chưa sẵn sàng thì giao diện hiện trang hướng dẫn.
- Đóng cửa sổ: nếu đang nhập Excel / sao lưu / khôi phục / nâng cấp thì CHỜ thao tác đó chạy xong
  (không giới hạn thời gian: không bỏ dở pg_restore / migration giữa chừng), rồi mới tắt hẳn và đóng
  các kết nối database của chính phần mềm. Mỗi thao tác đều tự có giới hạn thời gian riêng.
- Nhật ký: <thư mục cấu hình>/logs/app.log (không bao giờ có mật khẩu).
"""
import argparse
import logging
import os
import socket
import sys
import threading
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from werkzeug.serving import ThreadedWSGIServer

from app import config, embedded_pg
from app.web import create_app

HOST = "127.0.0.1"
START_PORT = int(os.environ.get("PORT", "8000"))
TITLE = "Quản lý chuyển khoản & điếm tiền"
SELF_TEST_WATCHDOG = 150  # giây: --self-test còn chạy sau khoảng này thì ghi ngăn xếp rồi thoát (chẩn đoán treo)
BUSY_LOG_EVERY = 60  # giây: khi tắt mà còn thao tác dài, cứ mỗi khoảng này ghi nhật ký "đang chờ"

log = logging.getLogger("qlct")


class PortBusy(Exception):
    """Cổng đã có chương trình khác dùng. Cố ý KHÔNG phải OSError: werkzeug gặp OSError lúc bind thì gọi
    sys.exit(1) (bản .exe không có console -> phần mềm tự thoát im lặng)."""


class LocalWSGIServer(ThreadedWSGIServer):
    """Máy chủ giữ cổng ĐỘC QUYỀN.

    werkzeug (qua http.server) bật SO_REUSEADDR. Trên Linux cờ này chỉ cho dùng lại cổng đang TIME_WAIT,
    nhưng trên Windows nó cho socket khác bind TRÙNG cổng đang nghe: hai lần mở phần mềm (hay một chương
    trình khác) có thể cùng nghe một cổng và nhận nhầm request. Trên Windows: tắt SO_REUSEADDR và dùng
    SO_EXCLUSIVEADDRUSE để bind cổng đang có người dùng luôn báo lỗi.
    """

    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            super().server_bind()
        except OSError as err:
            raise PortBusy(f"{self.server_address}: {err}") from err

    def server_activate(self):
        try:
            super().server_activate()
        except OSError as err:
            raise PortBusy(f"{self.server_address}: {err}") from err


def ensure_std_streams():
    """Bản .exe không có console: sys.stdout/sys.stderr là None.

    pywebview (webview/http.py) khi được import trong bản đóng gói Windows tự thay chúng bằng
    open(os.devnull, "w") với mã hóa mặc định của Windows (cp1252): ghi chữ tiếng Việt ra đó gây
    UnicodeEncodeError (ví dụ logging in lỗi ra stderr, hoặc print), lỗi không bắt được thì bản .exe hiện
    hộp thoại và đứng chờ. Gán trước luồng "nul" UTF-8 để pywebview giữ nguyên.
    """
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8", errors="replace"))


def setup_logging():
    """Ghi nhật ký ra file (bản .exe không có cửa sổ console) và ra màn hình nếu có."""
    handlers = []
    try:
        log_dir = config.config_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(log_dir / "app.log", maxBytes=1_000_000, backupCount=3,
                                            encoding="utf-8"))
    except OSError:
        pass
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class Server:
    """Máy chủ Flask chạy nền, chỉ nghe 127.0.0.1."""

    def __init__(self, app, port):
        self.app = app
        self._server = LocalWSGIServer(HOST, port, app)   # bind ngay: cổng có người dùng -> PortBusy
        self.port = self._server.server_address[1]
        self.url = f"http://{HOST}:{self.port}/"
        self._thread = threading.Thread(target=self._server.serve_forever, name="flask", daemon=True)

    @classmethod
    def first_free(cls, app, start, tries=20):
        """Bind lần lượt start, start+1, ...: cổng nào bind được thì giữ luôn (không thử trước rồi bind sau,
        vì giữa hai bước một tiến trình khác có thể chiếm cổng)."""
        for port in range(start, start + tries):
            try:
                return cls(app, port)
            except PortBusy:
                continue
        raise RuntimeError(f"Không tìm được cổng trống từ {start} đến {start + tries - 1}")

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        """Ngừng nhận request mới, chờ thao tác dài đang chạy xong, rồi đóng kết nối database của ứng dụng.
        Không đụng tới dịch vụ PostgreSQL.

        Request chạy trong luồng daemon (werkzeug: daemon_threads = True, nên server_close() KHÔNG chờ
        chúng): thao tác dài được chờ bằng BusyTracker; request ngắn còn dở bị bỏ khi tiến trình thoát,
        transaction chưa commit thì PostgreSQL tự rollback (chưa trả "đã lưu" cho giao diện)."""
        self._server.shutdown()
        self._thread.join(timeout=10)
        busy = self.app.config["BUSY"]
        while not busy.wait_idle(BUSY_LOG_EVERY):
            log.warning("Đang chờ %d thao tác (nhập Excel / sao lưu / khôi phục / nâng cấp) chạy xong "
                        "trước khi tắt phần mềm...", busy.count)
        self._server.server_close()
        engine = self.app.config.get("DB_ENGINE")
        if engine is not None:
            engine.dispose()


def open_window(url):
    """Mở cửa sổ riêng và chờ tới khi người dùng đóng. Trả False nếu máy không mở được cửa sổ
    (thiếu pywebview, thiếu Microsoft Edge WebView2 Runtime, hoặc không có GUI)."""
    try:
        import webview
    except ImportError as exc:
        log.warning("Không có pywebview: %s", exc)
        return False
    webview.settings["ALLOW_DOWNLOADS"] = True  # nút "Xuất Excel" tải file về
    try:
        webview.create_window(TITLE, url, width=1360, height=860, min_size=(960, 640), text_select=True)
        webview.start()
    except Exception as exc:  # noqa: BLE001 - mọi lỗi mở cửa sổ đều chuyển sang trình duyệt
        log.warning("Không mở được cửa sổ phần mềm: %s", exc)
        return False
    return True


def show_message(message):
    """Hộp thông báo (bản .exe không có console); ngoài Windows thì in ra màn hình."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x40)  # MB_ICONINFORMATION; chờ tới khi bấm OK
    elif sys.stdout is not None:
        print(message, flush=True)


def start_embedded():
    """Bật PostgreSQL tích hợp. Trả (server, lỗi): lỗi = (thông báo, chi tiết) để hiện trên trang hướng dẫn.
    AlreadyRunning (phần mềm đang mở ở cửa sổ khác) được ném tiếp cho main()."""
    server = embedded_pg.EmbeddedServer()
    try:
        server.start()
    except embedded_pg.AlreadyRunning:
        raise
    except embedded_pg.EmbeddedError as exc:
        log.error("Không bật được PostgreSQL tích hợp: %s", exc)
        return None, ("Không bật được PostgreSQL tích hợp của phần mềm. Đóng phần mềm rồi mở lại; nếu vẫn lỗi, "
                      "khởi động lại máy rồi thử lại, và gửi kèm các file nhật ký bên dưới khi báo lỗi.",
                      f"{exc}\n\nNhật ký: {config.config_dir() / 'logs' / 'app.log'}, {server.log}")
    embedded_pg.use_env(server)
    log.info("PostgreSQL tích hợp: %s, cổng %s, dữ liệu %s", server.bindir, server.port, server.data)
    return server, None


def wait_in_browser(url, reason=""):
    """Chế độ trình duyệt: mở trình duyệt và giữ máy chủ chạy tới khi người dùng muốn tắt."""
    webbrowser.open(url)
    message = (f"{reason}\n\n" if reason else "") + (
        f"Phần mềm đang chạy trong trình duyệt tại {url}\n\n"
        "Bấm OK để TẮT phần mềm (lưu xong mọi thao tác trước khi bấm).")
    if os.name == "nt":
        show_message(message)   # chờ tới khi bấm OK
        return
    print(message.replace("Bấm OK", "Bấm Ctrl+C"), flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass


def check_embedded(bindir):
    """Thử trọn vòng đời PostgreSQL tích hợp với chương trình trong `bindir`, trong một thư mục TẠM (không đụng dữ
    liệu thật): tạo dữ liệu, bật, tạo bảng, sao lưu bằng pg_dump đi kèm, tắt, rồi xóa thư mục tạm."""
    import shutil
    import tempfile
    import uuid
    from app import backup, database, db
    # mkdir thường, không dùng mkdtemp: Python 3.13 trên Windows gắn ACL riêng mà postgres (chạy bằng token
    # bị giới hạn khi người dùng là quản trị) không đọc được
    root = Path(tempfile.gettempdir()) / f"qlct-selftest-{uuid.uuid4().hex[:12]}"
    root.mkdir()
    saved = {k: os.environ.get(k) for k in embedded_pg.ENV_KEYS}
    pg = embedded_pg.EmbeddedServer(bindir=bindir, root=root / "data")
    try:
        pg.start()
        embedded_pg.use_env(pg)
        os.environ["QLCT_PG_BIN"] = str(bindir)    # thử đúng pg_dump đi kèm, kể cả khi config.ini chỉ định bản khác
        engine = database.make_engine(pg.settings)
        try:
            ready = db.prepare(engine, pg.settings)
            if not ready.ok:
                raise RuntimeError(f"{ready.message} {ready.detail}")
            backup.create_backup(engine, pg.settings, "self_test", root / "backups")
        finally:
            engine.dispose()
        pg.stop()
        if pg.running():
            raise RuntimeError("PostgreSQL vẫn chạy sau khi tắt")
    finally:
        try:
            pg.stop()
        finally:
            embedded_pg.restore_env(saved)
            shutil.rmtree(root, ignore_errors=True)


def self_test():
    """Kiểm tra bản đóng gói (PyInstaller hay bỏ sót module nạp động và file dữ liệu).

    Trả danh sách (tên, lỗi hoặc None). Không đụng dữ liệu thật, không mở cửa sổ. PostgreSQL đi kèm (pgsql\bin
    cạnh .exe) được thử trong thư mục tạm; bản .exe mà thiếu thư mục này là LỖI.
    """
    import importlib

    def static_files():
        from app.web import STATIC_DIR
        missing = [n for n in ("index.html", "app.js", "style.css") if not (STATIC_DIR / n).is_file()]
        if missing:
            raise FileNotFoundError(f"thiếu {missing} trong {STATIC_DIR}")

    def migrations():
        from app import schema
        head = schema.head_revision()      # nạp các file migration (alembic.op, dialect postgresql)
        if not head:
            raise RuntimeError(f"không đọc được migration trong {schema.MIGRATIONS_DIR}")

    def postgres_driver():
        import psycopg
        from sqlalchemy import create_engine
        from app.database import make_url
        engine = create_engine(make_url(config.DbSettings()))   # nạp dialect postgresql+psycopg (chưa kết nối)
        engine.dispose()
        if psycopg.pq.__impl__ not in ("binary", "c"):
            raise RuntimeError(f"psycopg đang dùng bản {psycopg.pq.__impl__}, cần bản binary (có libpq)")
        if psycopg.pq.version() < 170000:
            raise RuntimeError(f"libpq quá cũ: {psycopg.pq.version()}")

    def excel():
        import io
        import openpyxl
        buf = io.BytesIO()
        openpyxl.Workbook().save(buf)

    def window():
        importlib.import_module("webview")
        if os.name == "nt":
            importlib.import_module("clr")                       # pythonnet: cầu nối tới WebView2
            importlib.import_module("webview.platforms.winforms")

    def bundled_postgres():
        bindir = embedded_pg.bundled_bindir()
        if not bindir.is_dir():
            raise FileNotFoundError(f"thiếu thư mục {bindir}")
        check_embedded(bindir)

    checks = [("Giao diện (static)", static_files), ("Migration (Alembic)", migrations),
              ("Thư viện PostgreSQL", postgres_driver), ("Excel", excel), ("Cửa sổ (pywebview)", window)]
    if getattr(sys, "frozen", False) or embedded_pg.bundled_bindir().is_dir():
        checks.append(("PostgreSQL tích hợp", bundled_postgres))
    results = []
    for name, check in checks:
        try:
            check()
            results.append((name, None))
        except Exception as err:  # noqa: BLE001 - báo đủ mọi lỗi để biết bản build thiếu gì
            results.append((name, f"{type(err).__name__}: {err}"))
    return results


def run_self_test(report=None):
    stack_file = None
    if report:
        # Chẩn đoán treo: còn chạy sau 60 giây thì ghi ngăn xếp mọi luồng ra <report>.stack.txt rồi thoát
        import faulthandler
        stack_file = open(f"{report}.stack.txt", "w", encoding="utf-8")
        faulthandler.dump_traceback_later(SELF_TEST_WATCHDOG, exit=True, file=stack_file)
    results = self_test()
    lines = [f"{'OK ' if err is None else 'LỖI'} {name}" + ("" if err is None else f": {err}") for name, err in results]
    ok = all(err is None for _, err in results)
    lines.append("KẾT QUẢ: " + ("ĐẠT" if ok else "KHÔNG ĐẠT"))
    for line in lines:
        (log.info if ok else log.error)("self-test %s", line)
    if report:
        Path(report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if sys.stdout is not None:   # bản --windowed không có console
        print("\n".join(lines))
    log.info("self-test xong, thoát với mã %d", 0 if ok else 1)
    if stack_file is not None:
        import faulthandler
        faulthandler.cancel_dump_traceback_later()   # không để đồng hồ chạy tiếp (ví dụ trong bộ test)
        stack_file.close()
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--browser", action="store_true", help="mở bằng trình duyệt thay cho cửa sổ riêng")
    parser.add_argument("--self-test", nargs="?", const="", default=None, metavar="FILE",
                        help="kiểm tra bản đóng gói rồi thoát (mã 0 = đạt); ghi kết quả ra FILE nếu có")
    ensure_std_streams()          # trước argparse/logging/pywebview: các phần này có thể ghi ra stdout/stderr
    args = parser.parse_args(argv)
    setup_logging()
    if args.self_test is not None:
        return run_self_test(args.self_test or None)
    pg, startup_error, settings = None, None, None
    if config.use_embedded():
        try:
            pg, startup_error = start_embedded()
        except embedded_pg.AlreadyRunning as exc:
            log.info("%s", exc)
            show_message(str(exc))
            return 0
        settings = pg.settings if pg else None
    try:
        app = create_app(settings=settings, startup_error=startup_error)
        server = Server.first_free(app, START_PORT).start()
        log.info("Máy chủ nội bộ: %s", server.url)
        try:
            if args.browser or os.environ.get("NO_WINDOW"):
                wait_in_browser(server.url)
            elif not open_window(server.url):
                wait_in_browser(server.url, "Không mở được cửa sổ phần mềm (cần Microsoft Edge WebView2 Runtime). "
                                            "Phần mềm chuyển sang mở bằng trình duyệt.")
        finally:
            server.stop()     # chờ thao tác dài xong, đóng kết nối database
    finally:
        if pg is not None:
            try:
                pg.stop()
                log.info("Đã tắt PostgreSQL tích hợp.")
            except embedded_pg.EmbeddedError as exc:
                log.error("Không tắt được PostgreSQL tích hợp: %s", exc)
    log.info("Đã tắt phần mềm.")


if __name__ == "__main__":
    code = main()
    log.info("Tiến trình kết thúc (mã %s)", code or 0)
    sys.exit(code)
