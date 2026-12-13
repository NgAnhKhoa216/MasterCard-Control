# Chép PostgreSQL vào bản phát hành (thư mục pgsql cạnh QuanLyChuyenTien.exe).
#
# Chỉ chép phần cần để: chạy server (postgres, pg_ctl), tạo dữ liệu lần đầu (initdb), sao lưu / khôi phục
# (pg_dump, pg_restore) và psql để người quản trị tra cứu khi cần. Kèm thư viện Visual C++ (vcruntime, msvcp)
# để chạy được cả trên máy chưa cài "Microsoft Visual C++ Redistributable".
#
# Dùng:  powershell -ExecutionPolicy Bypass -File scripts\bundle_postgres.ps1 `
#            -Source "C:\Program Files\PostgreSQL\17" -Dest dist\QuanLyChuyenTien\pgsql
param(
    [Parameter(Mandatory = $true)] [string]$Source,   # thư mục cài PostgreSQL 17+ (có bin, lib, share)
    [Parameter(Mandatory = $true)] [string]$Dest
)
$ErrorActionPreference = "Stop"

foreach ($sub in "bin", "lib", "share") {
    if (-not (Test-Path (Join-Path $Source $sub))) { throw "Không thấy $Source\$sub (cần thư mục cài PostgreSQL)" }
}
if (Test-Path $Dest) { Remove-Item $Dest -Recurse -Force }
New-Item -ItemType Directory -Force "$Dest\bin", "$Dest\lib" | Out-Null

foreach ($exe in "postgres", "pg_ctl", "initdb", "pg_dump", "pg_restore", "psql") {
    Copy-Item "$Source\bin\$exe.exe" "$Dest\bin\"
}
Copy-Item "$Source\bin\*.dll" "$Dest\bin\"              # libpq, OpenSSL, ICU, zlib, lz4, zstd, libxml...
Copy-Item "$Source\lib\*.dll" "$Dest\lib\"              # plpgsql, dict_snowball (initdb cần), các extension
Copy-Item "$Source\share" "$Dest\share" -Recurse        # postgres.bki, timezone, tsearch_data, extension
Remove-Item "$Dest\share\locale" -Recurse -Force -ErrorAction SilentlyContinue   # bản dịch thông báo: không cần

foreach ($dll in "vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll") {
    if (-not (Test-Path "$Dest\bin\$dll")) { Copy-Item (Join-Path $env:SystemRoot "System32\$dll") "$Dest\bin\" }
}

# Giấy phép PostgreSQL (bắt buộc giữ kèm khi phân phối lại)
$version = (& "$Dest\bin\postgres.exe" --version)
if ($version -notmatch '\(PostgreSQL\)\s+(\d+)') { throw "Không đọc được phiên bản: $version" }
$major = [int]$Matches[1]
if ($major -lt 17) { throw "Cần PostgreSQL 17 trở lên, đang có: $version" }
Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/postgres/postgres/REL_${major}_STABLE/COPYRIGHT" `
    -OutFile "$Dest\COPYRIGHT.txt"
"$version`r`nChép từ: $Source" | Out-File -FilePath "$Dest\VERSION.txt" -Encoding utf8

$size = (Get-ChildItem $Dest -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
"Đã chép $version vào $Dest ($([math]::Round($size, 1)) MB)"
