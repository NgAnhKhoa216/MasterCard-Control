# PyInstaller: cách đóng gói QuanLyChuyenTien.exe (dùng chung cho build_exe.bat và GitHub Actions).
# Chạy:  python -m PyInstaller --noconfirm --clean QuanLyChuyenTien.spec
# Sau khi build, kiểm tra:  dist\QuanLyChuyenTien.exe --self-test ketqua.txt   (mã thoát 0 = đạt)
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
    a.binaries,
    a.datas,
    [],
    name="QuanLyChuyenTien",
    debug=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,  # có cửa sổ riêng; nhật ký ở %APPDATA%\QuanLyChuyenTien\logs
)
