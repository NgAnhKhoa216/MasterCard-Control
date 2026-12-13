<#
.SYNOPSIS
    Tạo database cho phần mềm Quản lý chuyển tiền (chạy MỘT LẦN trên máy Windows dùng phần mềm).

.DESCRIPTION
    Yêu cầu: đã cài PostgreSQL 17 trở lên (bộ cài chính thức, chạy như Windows Service).
    Chạy bằng chính tài khoản Windows sẽ dùng phần mềm (file mật khẩu nằm trong %APPDATA% của tài khoản đó).

    Script sẽ:
      1. Tìm PostgreSQL và kiểm tra service đang chạy (không tự bật/tắt service).
      2. Hỏi mật khẩu user "postgres" (đặt lúc cài PostgreSQL). Mật khẩu này không được lưu lại.
      3. Tạo user riêng cho phần mềm (không phải superuser) với mật khẩu ngẫu nhiên.
      4. Tạo database UTF-8 với locale "builtin C.UTF-8" để lower() đúng với chữ tiếng Việt.
         Database đã có thì giữ nguyên, chỉ kiểm tra.
      5. Ghi mật khẩu vào %APPDATA%\postgresql\pgpass.conf (sao lưu file cũ) và tạo
         %APPDATA%\QuanLyChuyenTien\config.ini nếu chưa có.
      6. Kiểm tra PostgreSQL chỉ nhận kết nối từ máy này.
    Script không xóa database, bảng hay dữ liệu nào.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\setup_database.ps1
    powershell -ExecutionPolicy Bypass -File scripts\setup_database.ps1 -Port 5433 -PgBin "D:\PostgreSQL\18\bin"
#>
param(
    [int]$Port = 5432,
    [string]$PgBin = "",
    [string]$DbName = "quan_ly_chuyen_tien",
    [string]$AppUser = "qlct_app",
    [string]$SuperUser = "postgres"
)

$ErrorActionPreference = "Stop"
$DbHost = "127.0.0.1"      # phải giống host trong config.ini để libpq tìm đúng dòng trong pgpass.conf
$MinVersion = 17
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)   # libpq không đọc được file có BOM

function Say([string]$msg) { Write-Host $msg }
function Ok([string]$msg) { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Warn([string]$msg) { Write-Host "  [CẢNH BÁO] $msg" -ForegroundColor Yellow }

foreach ($name in @($DbName, $AppUser, $SuperUser)) {
    if ($name -notmatch '^[a-z_][a-z0-9_]*$') { throw "Tên không hợp lệ: '$name' (chỉ chữ thường, số, dấu _)." }
}

function Get-PsqlVersion([string]$bin) {
    $text = (& (Join-Path $bin "psql.exe") --version) | Out-String
    if ($text -match '\(PostgreSQL\)\s+(\d+)') { return [int]$Matches[1] }
    return 0
}

function Find-PgBin {
    if ($PgBin) {
        if (-not (Test-Path (Join-Path $PgBin "psql.exe"))) { throw "Không thấy psql.exe trong $PgBin" }
        return $PgBin
    }
    $dirs = @()
    foreach ($key in (Get-ChildItem "HKLM:\SOFTWARE\PostgreSQL\Installations" -ErrorAction SilentlyContinue)) {
        $base = (Get-ItemProperty $key.PSPath -ErrorAction SilentlyContinue)."Base Directory"
        if ($base) { $dirs += (Join-Path $base "bin") }
    }
    $dirs += Get-ChildItem "$env:ProgramFiles\PostgreSQL\*\bin" -Directory -ErrorAction SilentlyContinue |
        ForEach-Object { $_.FullName }
    $found = $dirs | Where-Object { Test-Path (Join-Path $_ "psql.exe") } | Select-Object -Unique |
        Sort-Object { Get-PsqlVersion $_ } -Descending
    if (-not $found) {
        throw ("Chưa cài PostgreSQL. Tải bộ cài PostgreSQL $MinVersion trở lên cho Windows tại " +
               "https://www.postgresql.org/download/windows/ , cài với cổng 5432, ghi nhớ mật khẩu user postgres, rồi chạy lại script.")
    }
    return @($found)[0]
}

# Chạy psql bằng superuser. $StdinSql dùng cho câu lệnh có mật khẩu (không đưa mật khẩu lên dòng lệnh).
function Invoke-Psql([string]$Sql, [string]$Db = "postgres", [string]$StdinSql = $null, [string]$User = $SuperUser) {
    $psqlArgs = @("-h", $DbHost, "-p", "$Port", "-U", $User, "-d", $Db, "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1")
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"   # PowerShell 5.1 coi stderr của chương trình ngoài là lỗi
    try {
        if ($StdinSql) { $out = $StdinSql | & $script:Psql @psqlArgs -f - 2>&1 }
        else { $out = & $script:Psql @psqlArgs -c $Sql 2>&1 }
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $prev }
    $text = ($out | Out-String).Trim()
    if ($code -ne 0) { throw "psql báo lỗi: $text" }
    return $text
}

function New-RandomPassword([int]$Length = 32) {
    $chars = [char[]]'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'   # không có ':' '\' để pgpass khỏi cần escape
    $bytes = New-Object byte[] $Length
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}

function Write-PgPass([string]$Password) {
    $dir = Join-Path $env:APPDATA "postgresql"
    $path = Join-Path $dir "pgpass.conf"
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $lines = @()
    if (Test-Path $path) {
        $backup = "$path.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
        Copy-Item $path $backup
        Say "  Đã sao lưu pgpass.conf cũ: $backup"
        # Bỏ các dòng cũ của user này (bất kể host/port/database; không đụng dòng của user khác): libpq dùng dòng khớp ĐẦU TIÊN,
        # dòng cũ còn sót có thể che mật khẩu mới.
        $lines = @(Get-Content $path | Where-Object {
            $f = $_ -split ':'
            -not ($f.Count -ge 5 -and $f[3] -eq $AppUser)
        })
    }
    # Dòng mới đặt ở đầu file để luôn được ưu tiên.
    $lines = @("${DbHost}:${Port}:*:${AppUser}:$Password") + $lines
    [System.IO.File]::WriteAllLines($path, [string[]]$lines, $Utf8NoBom)
    Ok "Đã lưu mật khẩu user $AppUser vào $path"
}

function Write-ConfigIni([string]$BinDir) {
    $dir = Join-Path $env:APPDATA "QuanLyChuyenTien"
    $path = Join-Path $dir "config.ini"
    if (Test-Path $path) { Ok "Giữ nguyên file cấu hình đã có: $path"; return }
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    # [tools] pg_bin: nơi phần mềm tìm pg_dump/pg_restore để sao lưu và khôi phục
    $text = "[database]`r`nhost = $DbHost`r`nport = $Port`r`ndbname = $DbName`r`nuser = $AppUser`r`n" +
            "`r`n[tools]`r`npg_bin = $BinDir`r`n"
    [System.IO.File]::WriteAllText($path, $text, $Utf8NoBom)
    Ok "Đã tạo file cấu hình $path"
}

# lower() phải đổi đúng chữ có dấu (Ơ -> ơ) để mã nhân viên khớp không phân biệt hoa/thường.
$LowerCheckSql = "SELECT lower(U&'TRUNG S\01A0N - CN10') = U&'trung s\01A1n - cn10'"

$exitCode = 0
try {
    Say "== Tạo database cho phần mềm Quản lý chuyển tiền =="

    # 1. PostgreSQL đã cài và đang chạy?
    $bin = Find-PgBin
    $script:Psql = Join-Path $bin "psql.exe"
    $clientVersion = Get-PsqlVersion $bin
    Ok "PostgreSQL: $bin (psql $clientVersion)"
    $services = @(Get-Service -Name "postgresql*" -ErrorAction SilentlyContinue)
    if ($services.Count -eq 0) { Warn "Không thấy Windows Service tên postgresql*. Kiểm tra lại cách cài PostgreSQL." }
    elseif (-not ($services | Where-Object { $_.Status -eq "Running" })) {
        throw ("Service PostgreSQL chưa chạy (" + (($services | ForEach-Object { $_.Name }) -join ", ") +
               "). Mở Services (services.msc), chọn service postgresql, bấm Start, đặt Startup type = Automatic, rồi chạy lại script.")
    } else { Ok ("Service đang chạy: " + (($services | Where-Object { $_.Status -eq "Running" } | ForEach-Object { $_.Name }) -join ", ")) }

    # 2. Mật khẩu superuser (chỉ dùng trong lần chạy này)
    $secure = Read-Host -AsSecureString "Nhập mật khẩu user $SuperUser của PostgreSQL (đặt lúc cài)"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }

    $serverVersion = [int](Invoke-Psql "SHOW server_version_num")
    if ($serverVersion -lt $MinVersion * 10000) {
        throw "Cần PostgreSQL $MinVersion trở lên, máy đang chạy bản $([math]::Floor($serverVersion / 10000)). Hãy cài bản mới hơn."
    }
    Ok "Đăng nhập $SuperUser thành công, PostgreSQL $([math]::Floor($serverVersion / 10000))"

    # 3. User riêng cho phần mềm
    $appPassword = New-RandomPassword
    $roleExists = (Invoke-Psql "SELECT count(*) FROM pg_roles WHERE rolname = '$AppUser'") -eq "1"
    if ($roleExists) {
        Invoke-Psql -StdinSql "ALTER ROLE $AppUser WITH LOGIN PASSWORD '$appPassword';" | Out-Null
        Ok "User $AppUser đã có: đặt lại mật khẩu mới"
    } else {
        Invoke-Psql -StdinSql "CREATE ROLE $AppUser WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '$appPassword';" | Out-Null
        Ok "Đã tạo user $AppUser (không phải superuser)"
    }

    # 4. Database
    $dbExists = (Invoke-Psql "SELECT count(*) FROM pg_database WHERE datname = '$DbName'") -eq "1"
    if ($dbExists) {
        $owner = Invoke-Psql "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '$DbName'"
        Ok "Database $DbName đã có (chủ sở hữu: $owner): giữ nguyên dữ liệu"
        if ($owner -ne $AppUser) { Warn "Chủ sở hữu không phải $AppUser. Phần mềm có thể không tạo được bảng." }
    } else {
        Invoke-Psql ("CREATE DATABASE $DbName OWNER $AppUser ENCODING 'UTF8' LOCALE 'C' " +
                     "LOCALE_PROVIDER builtin BUILTIN_LOCALE 'C.UTF-8' TEMPLATE template0") | Out-Null
        Invoke-Psql "REVOKE ALL ON DATABASE $DbName FROM PUBLIC" | Out-Null
        Ok "Đã tạo database $DbName (UTF-8, locale builtin C.UTF-8)"
    }
    if ((Invoke-Psql $LowerCheckSql -Db $DbName) -ne "t") {
        throw ("Database $DbName không đổi đúng chữ hoa/thường tiếng Việt (lower). Mã nhân viên sẽ khớp sai. " +
               "Cần tạo lại database với locale builtin C.UTF-8 (liên hệ người phát triển, KHÔNG tự xóa database đang có dữ liệu).")
    }
    Ok "Kiểm tra chữ tiếng Việt (lower) đúng"

    # 5. Lưu mật khẩu cho phần mềm và pg_dump/pg_restore
    Write-PgPass $appPassword
    Write-ConfigIni $bin

    # 6. Chỉ nhận kết nối từ máy này
    $listen = Invoke-Psql "SHOW listen_addresses"
    $remoteHba = Invoke-Psql ("SELECT string_agg(coalesce(address, '?') || '/' || coalesce(netmask, ''), ', ') FROM pg_hba_file_rules " +
                              "WHERE type LIKE 'host%' AND coalesce(address, 'all') NOT IN ('127.0.0.1', '::1')")
    if ($listen -notin @("localhost", "127.0.0.1", "127.0.0.1,::1", "localhost,127.0.0.1")) {
        Warn "PostgreSQL đang nghe ở '$listen' (có thể nhận kết nối từ máy khác)."
        $answer = Read-Host "  Đổi thành chỉ nhận kết nối từ máy này (listen_addresses = 'localhost')? [Y/N]"
        if ($answer -match '^[Yy]') {
            Invoke-Psql "ALTER SYSTEM SET listen_addresses = 'localhost'" | Out-Null
            Ok "Đã đổi. Cần khởi động lại service PostgreSQL (services.msc > postgresql > Restart) để có hiệu lực."
        }
    } else { Ok "listen_addresses = $listen" }
    if ($remoteHba) { Warn "pg_hba.conf có quy tắc cho địa chỉ khác máy này: $remoteHba. Nên chỉ giữ 127.0.0.1/32 và ::1/128." }
    else { Ok "pg_hba.conf chỉ cho phép kết nối từ máy này" }

    # 7. Thử kết nối bằng user của phần mềm (mật khẩu đọc từ pgpass.conf)
    Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
    if ((Invoke-Psql "SELECT 1" -Db $DbName -User $AppUser) -ne "1") { throw "Không kết nối được bằng user $AppUser." }
    Ok "Phần mềm kết nối được database. Hoàn tất."
    Say "Lần chạy đầu tiên, phần mềm sẽ tự tạo các bảng."
}
catch {
    Write-Host "LỖI: $($_.Exception.Message)" -ForegroundColor Red
    $exitCode = 1
}
finally {
    Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
    $appPassword = $null
}
exit $exitCode
