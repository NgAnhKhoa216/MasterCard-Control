# Project Brief

## Product
- Name: Quản lý chuyển khoản & điếm tiền (QuanLyChuyenTien)
- Problem it solves: Thay file Excel `DBT CHUYỂN KHOẢN … 2026.xlsx` của chi nhánh: điếm tiền, chuyển khoản, MasterCard, ứng tiền quầy, nhân viên, báo cáo, nhập/xuất Excel.
- Type: desktop (Flask backend + pywebview window)
- Target OS: Windows 10/11 x64, one machine

## Scope
- Must have: all features of source v3 with unchanged money formulas; PostgreSQL local; SQLite → PostgreSQL migration tool; backup/restore with pg_dump/pg_restore; Dashboard; a release zip (exe + bundled PostgreSQL) downloadable from the GitHub repo.
- Not now: multi-machine/LAN use, login, cloud database, Rust rewrite.

## Technical choices
- Language / framework: Python 3, Flask 3, vanilla HTML/CSS/JS, pywebview (WebView2).
- Database: PostgreSQL **17+** local (127.0.0.1 only, database `quan_ly_chuyen_tien`, locale builtin C.UTF-8, user `qlct_app`), SQLAlchemy 2.x + psycopg 3, Alembic. Password in `pgpass.conf`, never in git or logs.
  - Default (decision of 2026-12-14, like the owner's other internal apps): **embedded** PostgreSQL shipped in the release (`pgsql\`), started and stopped by the app (`app/embedded_pg.py`); data in `%LOCALAPPDATA%\QuanLyChuyenTien`, random passwords, own port. Never re-initialises or deletes an existing `pgdata`.
  - Optional: separately installed PostgreSQL service, when `config.ini` has `[database]` (`scripts/setup_database.ps1`). The app never starts or stops that service.
- External services: none at runtime.
- Packaging: PyInstaller one-folder build on Windows + `scripts/bundle_postgres.ps1`, zipped by GitHub Actions; tag `v<version>` publishes a GitHub Release.

## Commands
Run from the repository root. Commands marked (planned) arrive with the phase that adds them.

| Task | Linux | Windows |
|---|---|---|
| Setup | `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` | `py -3 -m venv .venv` then `.venv\Scripts\pip install -r requirements.txt` |
| Build | n/a | `build_exe.bat` |
| Test | `.venv/bin/python -m unittest discover -s tests -v` | `.venv\Scripts\python -m unittest discover -s tests -v` |
| Run | `.venv/bin/python launcher.py` | `.venv\Scripts\python launcher.py` |
| DB setup | none (embedded) | none (embedded); external service only: `powershell -ExecutionPolicy Bypass -File scripts\setup_database.ps1` |

## Notes
- Plan and audit: `docs/PHASE1_AUDIT.md`.
- Tests need PostgreSQL binaries (`initdb`, `pg_ctl`, `postgres`, `pg_dump`, `pg_restore`) but no configured database: `tests/pg_cluster.py` starts a throwaway cluster on 127.0.0.1 and deletes it. Set `QLCT_PG_BINDIR` if they are not found. Set `CHUYEN_TIEN_SAMPLE` to the `.xlsx` path to run the Excel tests.
- Real data lives only in `data/` (gitignored). Golden snapshot of the real DB: `data/golden/snapshot_v3_sqlite.json`.
- A Windows build must be run and checked on the Windows 11 test machine before it is called working.
