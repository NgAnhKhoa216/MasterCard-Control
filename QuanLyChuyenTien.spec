# PyInstaller: cách đóng gói QuanLyChuyenTien (dùng chung cho build_exe.bat và GitHub Actions).
# Chạy:  python -m PyInstaller --noconfirm --clean QuanLyChuyenTien.spec
# Kết quả: THƯ MỤC dist\QuanLyChuyenTien\ (QuanLyChuyenTien.exe + _internal\). Dạng thư mục, không phải một file
# .exe: bản một file phải giải nén toàn bộ ra thư mục tạm mỗi lần mở (chậm). PostgreSQL đi kèm được chép vào
# dist\QuanLyChuyenTien\pgsql\ bằng scripts\bundle_postgres.ps1.
# Sau đó kiểm tra:  dist\QuanLyChuyenTien\QuanLyChuyenTien.exe --self-test ketqua.txt   (mã thoát 0 = đạt)
hiddenimports = [
    # SQLAlchemy nạp dialect theo tên trong URL ("postgresql+psycopg") lúc chạy.
    # (psycopg_binary, alembic, pywebview: hook có sẵn của PyInstaller đã thu đủ — `--self-test` kiểm tra.)
    "sqlalchemy.dialects.postgresql.psycopg",
]

a = Analysis(
    ["launcher.py"],
    pathex=[],
    binaries=[],
    # Giao diện, và migration Alembic: Alembic đọc file .py trong thư mục này lúc chạy
    datas=[("app/static", "app/static"), ("app/migrations", "app/migrations")],
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="QuanLyChuyenTien",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # có cửa sổ riêng; nhật ký ở %APPDATA%\QuanLyChuyenTien\logs
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="QuanLyChuyenTien",
)
