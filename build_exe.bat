@echo off
REM Build the release folder dist\QuanLyChuyenTien (exe + bundled PostgreSQL). ASCII-only file (CMD encoding).
REM Needs PostgreSQL 17+ installed on THIS machine: its files are copied into the release.
REM Default source: newest C:\Program Files\PostgreSQL\<version>. Override: set QLCT_PG_HOME=<install folder>
cd /d "%~dp0"

if not defined QLCT_PG_HOME (
  for /d %%D in ("%ProgramFiles%\PostgreSQL\*") do if exist "%%D\bin\initdb.exe" set "QLCT_PG_HOME=%%D"
)
if not defined QLCT_PG_HOME (
  echo PostgreSQL 17 or newer was not found. Install it, or set QLCT_PG_HOME to its install folder.
  if not defined CI pause
  exit /b 1
)
echo PostgreSQL to bundle: %QLCT_PG_HOME%

REM Pinned interpreter: build with Python 3.13 (else 3.12). Other versions are not verified for the exe.
set PYCMD=
py -3.13 --version >nul 2>nul && set PYCMD=py -3.13
if not defined PYCMD (
  py -3.12 --version >nul 2>nul && set PYCMD=py -3.12
)
if not defined PYCMD (
  echo Python 3.13 or 3.12 was not found. Install Python 3.13 from python.org with the "py launcher" option.
  pause
  exit /b 1
)
echo Using: %PYCMD%

echo [1/5] Creating virtual environment and installing packages...
%PYCMD% -m venv .venv
if errorlevel 1 goto fail
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto fail
python -m pip install -r requirements.txt "pyinstaller>=6.10,<7"
if errorlevel 1 goto fail

echo [2/5] Building (1-3 minutes)...
REM All PyInstaller settings are in QuanLyChuyenTien.spec (same file is used by GitHub Actions)
python -m PyInstaller --noconfirm --clean QuanLyChuyenTien.spec
if errorlevel 1 goto fail

echo [3/5] Copying PostgreSQL into the release...
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bundle_postgres.ps1 -Source "%QLCT_PG_HOME%" -Dest dist\QuanLyChuyenTien\pgsql
if errorlevel 1 goto fail

echo [4/5] Self-test (libraries, files, and the bundled PostgreSQL in a temporary folder; no window)...
del /q dist\self_test.txt >nul 2>nul
start "" /wait dist\QuanLyChuyenTien\QuanLyChuyenTien.exe --self-test dist\self_test.txt
set ST=%errorlevel%
type dist\self_test.txt
if not "%ST%"=="0" goto fail

echo [5/5] Cleaning temporary files...
rmdir /s /q build >nul 2>nul

echo.
echo DONE. Folder: %~dp0dist\QuanLyChuyenTien  (copy the whole folder; run QuanLyChuyenTien.exe)
echo Data is stored in %%LOCALAPPDATA%%\QuanLyChuyenTien, not in this folder.
if not defined CI pause
exit /b 0

:fail
echo.
echo BUILD FAILED. Read the error message above.
if not defined CI pause
exit /b 1
