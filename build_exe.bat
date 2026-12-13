@echo off
REM Build QuanLyChuyenTien.exe (ASCII-only file to avoid CMD encoding problems)
cd /d "%~dp0"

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

echo [1/4] Creating virtual environment and installing packages...
%PYCMD% -m venv .venv
if errorlevel 1 goto fail
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto fail
python -m pip install -r requirements.txt "pyinstaller>=6.10,<7"
if errorlevel 1 goto fail

echo [2/4] Building the exe (1-3 minutes)...
REM All PyInstaller settings are in QuanLyChuyenTien.spec (same file is used by GitHub Actions)
python -m PyInstaller --noconfirm --clean QuanLyChuyenTien.spec
if errorlevel 1 goto fail

echo [3/4] Self-test of the exe (libraries and files inside the exe; no database, no window)...
del /q dist\self_test.txt >nul 2>nul
start "" /wait dist\QuanLyChuyenTien.exe --self-test dist\self_test.txt
set ST=%errorlevel%
type dist\self_test.txt
if not "%ST%"=="0" goto fail

echo [4/4] Cleaning temporary files...
rmdir /s /q build >nul 2>nul

echo.
echo DONE. File: %~dp0dist\QuanLyChuyenTien.exe
echo Data is stored in PostgreSQL (not next to the exe). Run scripts\setup_database.ps1 once before first use.
if not defined CI pause
exit /b 0

:fail
echo.
echo BUILD FAILED. Read the error message above.
if not defined CI pause
exit /b 1
