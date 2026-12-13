# Quản lý chuyển khoản & điếm tiền chi nhánh

Phần mềm nội bộ thay thế file Excel `DBT CHUYỂN KHOẢN KHO … 2026.xlsx`. Chạy trên một máy Windows
của chi nhánh, trong cửa sổ riêng. Dữ liệu lưu trong PostgreSQL cài trên chính máy đó (chỉ 127.0.0.1).

## Chức năng

| Tab | Thay thế sheet Excel | Nội dung |
|---|---|---|
| Tổng quan | — | Số liệu ngày đang chọn và lũy kế từ đầu tháng (cùng công thức với Điếm tiền / Báo cáo), các ngày lệch hoặc chưa đếm tiền, nhân viên chuyển khoản nhiều nhất. |
| Điếm tiền | `Điếm Tiền` | Đếm số tờ từng mệnh giá, nhập doanh thu ngày, tự đối chiếu tiền mặt phải nộp và dư/thiếu. Quản lý ứng tiền quầy trong tháng. |
| Chuyển khoản | `DBT-2026` | Ghi từng giao dịch chuyển khoản (số tiền, bill số, nội dung, nhân viên, đã chuyển hay chưa). Lọc theo ngày và mã nhân viên. |
| MasterCard | `MasterCard` | Tổng MasterCard theo ngày, tách Máy A / Máy G, phí phục vụ. Cảnh báo nếu Máy A + Máy G khác tổng. |
| Báo cáo | `NV CK`, tổng hợp | Tổng hợp theo ngày và theo nhân viên trong khoảng thời gian tùy chọn. Xuất ra file Excel. |
| Nhân viên | `data`, `NV CK` | Khai báo mã, họ tên và loại đối tượng. |
| Excel | — | Nhập dữ liệu từ file gốc (tự sao lưu trước). |
| Sao lưu | — | Sao lưu ngay, danh sách bản sao lưu, khôi phục (có xác nhận, tự sao lưu trước). |

### Quy tắc tính (giống file gốc)

Với mỗi ngày:

- **Doanh thu** = tổng các giá trị doanh thu khác nhau trong ngày (giống `SUM(UNIQUE(...))`).
- **Chuyển khoản thường** = giao dịch có mã nhân viên bình thường.
- **CK sau 24h** = giao dịch có mã `CaKhuya TS-CN10`.
- **Khách cọc** = giao dịch có mã `Trung Sơn - CN10`.
- **CK VAT** = giao dịch có mã `Chuyển VAT`.
- **Tiền mặt phải nộp về** = Doanh thu − MasterCard − CK thường − CK sau 24h − Khách cọc − CK VAT.
- **Dư (+) / Thiếu (−)** = Tổng tiền đã đếm − Tiền mặt phải nộp về. Chỉ tính cho ngày đã đếm tiền.

Mã nhân viên không phân biệt hoa thường và khoảng trắng thừa (ví dụ `Ducth0236` và `ducth0236` là một người).

## Cài đặt

Người dùng: tải file zip ở GitHub Releases, giải nén, mở `QuanLyChuyenTien.exe`. Xem
`docs/HUONG_DAN_CAI_DAT.md`. Cần Microsoft Edge WebView2 Runtime (có sẵn trên Windows 10/11 cập nhật).

**PostgreSQL tích hợp (mặc định)** — `app/embedded_pg.py`, giống các phần mềm nội bộ khác: bản phát hành mang
theo PostgreSQL (thư mục `pgsql\` cạnh `.exe`), không cần cài riêng.
- Lần mở đầu: `initdb` vào thư mục tạm rồi mới đổi tên thành `pgdata` (lỗi giữa chừng không để lại dữ liệu dở),
  tạo user `qlct_app` (không phải superuser) và database `quan_ly_chuyen_tien`, mật khẩu ngẫu nhiên trong
  `pgpass.conf`. Đã có `pgdata` thì không bao giờ tạo lại hay xóa.
- Mở phần mềm: bật PostgreSQL; đóng: chờ thao tác dài xong, đóng kết nối, rồi tắt PostgreSQL (`pg_ctl stop -m fast`).
- Chỉ nghe 127.0.0.1, cổng riêng (khác 5432; cổng bị chương trình khác chiếm thì tự đổi).
- Một cửa sổ phần mềm tại một thời điểm (khóa `server.lock`; mở lần hai thì báo và thoát). Phần mềm bị tắt ngang
  mà PostgreSQL còn chạy: lần mở sau dùng tiếp server đó.
- Dữ liệu: `%LOCALAPPDATA%\QuanLyChuyenTien\` (`pgdata\`, `pgpass.conf`, `server.log`); đổi bằng `QLCT_DATA_DIR`.

**PostgreSQL cài riêng** — khi `config.ini` có mục `[database]` (hoặc có biến `QLCT_DB_*`): chạy một lần
`powershell -ExecutionPolicy Bypass -File scripts\setup_database.ps1` để tạo user, database, `pgpass.conf` và
`config.ini`. Ở chế độ này phần mềm **không** tự bật, tắt hay cài PostgreSQL.

Nếu database chưa dùng được, phần mềm hiện trang hướng dẫn tiếng Việt; sửa xong bấm **Thử lại**. Khi cấu trúc
database cũ hơn phần mềm, trang này có nút **Sao lưu và nâng cấp**: phần mềm sao lưu trước, rồi mới nâng cấp;
nâng cấp lỗi thì dữ liệu giữ nguyên.

Chạy từ mã nguồn (máy phát triển):

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python launcher.py                 # cửa sổ riêng; thêm --browser để mở bằng trình duyệt
```

Chạy từ mã nguồn cũng dùng PostgreSQL tích hợp, với PostgreSQL 17+ có sẵn trên máy (`QLCT_PG_BINDIR`, `pg_config`,
`/usr/lib/postgresql/*/bin` hoặc `C:\Program Files\PostgreSQL\*\bin`).

Chế độ cài riêng: `%APPDATA%\QuanLyChuyenTien\config.ini` (host, port, database, user; **không** có mật khẩu) và
`%APPDATA%\postgresql\pgpass.conf` (mật khẩu). Nhật ký: `%APPDATA%\QuanLyChuyenTien\logs\app.log`.

## Chuyển dữ liệu từ file Excel hiện tại

1. Mở tab **Excel**, chọn file `.xlsx` gốc, bấm **Nhập dữ liệu**.
2. Phần mềm đọc giá trị đã tính sẵn trong file, nên không cần Excel để tính lại.
3. Việc nhập **thay thế** dữ liệu chuyển khoản, MasterCard, doanh thu, điếm tiền và ứng tiền
   đang có. Nhân viên đã khai báo được giữ nguyên.

Đã kiểm chứng với file mẫu: ngày 30/11/2026 cho ra đúng các số của sheet `Điếm Tiền`
(doanh thu 71.051.652; tiền mặt phải nộp 14.693.918; tổng đếm 14.700.000; dư 6.082), và tổng
chuyển khoản cả tháng 11 = 2.098.570.138, phí phục vụ = 76.561.523, đúng như các dòng tổng kết trong file.

## Chuyển dữ liệu từ bản cũ (SQLite)

Bản cũ lưu dữ liệu trong file `chuyen_tien.db`. Chuyển **một lần**, **trước khi** nhập liệu mới (database đã
có dữ liệu thì công cụ từ chối, không ghi đè). Cần mã nguồn và Python (như mục "Chạy từ mã nguồn" ở trên).
Với PostgreSQL tích hợp: **đóng phần mềm trước**; công cụ tự bật PostgreSQL trong lúc chạy rồi tắt (công cụ sao
lưu `python -m app.backup` cũng vậy).

```bash
python -m app.migrate_sqlite "D:\duong dan\chuyen_tien.db"             # chỉ kiểm tra, không ghi gì
python -m app.migrate_sqlite "D:\duong dan\chuyen_tien.db" --confirm   # chuyển thật
```

File `.db` chỉ được đọc, không bị sửa. Tất cả nằm trong một transaction: đọc lại từng dòng đã ghi so với
file gốc, khớp hết mới lưu; sai một dòng thì không lưu gì.

## Sao lưu

Xem `docs/SAO_LUU_KHOI_PHUC.md`. Phần mềm tự sao lưu trước khi nhập Excel, trước khi khôi phục và trước khi
nâng cấp cấu trúc database.

## Kiểm thử

```bash
python -m unittest discover -s tests -v
```

Test tự chạy một PostgreSQL tạm (cần `initdb`, `pg_ctl`, `postgres`, `pg_dump`, `pg_restore` bản 17+; chọn bản
bằng `QLCT_PG_BINDIR`) trên một cổng trống khác 5432, rồi xóa khi xong. Khi chạy test, các đường dẫn cấu hình,
`pgpass`, thư mục sao lưu, dữ liệu PostgreSQL tích hợp đều trỏ vào thư mục tạm và các biến `PG*` / `QLCT_*` của máy bị bỏ qua, nên test không bao giờ chạm cấu hình,
mật khẩu, bản sao lưu hay database thật. Các test đối chiếu với file Excel mẫu chỉ chạy khi có biến
`CHUYEN_TIEN_SAMPLE`. Không tìm thấy PostgreSQL thì các test cần database bị bỏ qua; đặt `QLCT_REQUIRE_PG=1`
(CI luôn đặt) để khi đó test báo lỗi thay vì bỏ qua.

## Lưu ý khi triển khai

- Phần mềm **không có đăng nhập** và chỉ nghe ở 127.0.0.1: chỉ dùng trên chính máy cài đặt.
- Mã đặc biệt (`Chuyển VAT`, `Trung Sơn - CN10`, `CaKhuya TS-CN10`) quyết định cách tính tiền mặt.
  Nếu đổi tên các mã này trong quy trình thực tế, cần cập nhật trong tab **Nhân viên** (cùng loại).

## Cấu trúc thư mục

```
launcher.py            điểm chạy cho người dùng (cửa sổ pywebview + máy chủ nội bộ)
run.py                 máy chủ để phát triển
app/
  config.py            cấu hình kết nối, mệnh giá, loại đối tượng, mã đặc biệt
  database.py          kết nối PostgreSQL, kiểm tra kết nối/dịch vụ
  embedded_pg.py       PostgreSQL tích hợp: tạo dữ liệu lần đầu, bật/tắt cùng phần mềm
  schema.py, migrations/  cấu trúc database (Alembic)
  db.py                chuẩn bị database khi khởi động, nâng cấp sau khi sao lưu
  backup.py            sao lưu / khôi phục (pg_dump / pg_restore)
  migrate_sqlite.py    chuyển dữ liệu từ bản SQLite cũ
  services.py          nghiệp vụ: tính điếm tiền, báo cáo, CRUD
  importer.py          nhập từ file Excel gốc
  exporter.py          xuất báo cáo Excel
  web.py               máy chủ Flask + API JSON
  static/              giao diện (index.html, app.js, style.css)
scripts/setup_database.ps1  chế độ PostgreSQL cài riêng: tạo user/database lần đầu
scripts/bundle_postgres.ps1 chép PostgreSQL vào bản phát hành
tests/                 kiểm thử
QuanLyChuyenTien.spec  thiết lập PyInstaller (đóng gói dạng thư mục)
build_exe.bat          build bản phát hành trên máy Windows
.github/workflows/windows-build.yml  test + build + phát hành trên GitHub
docs/HUONG_DAN_CAI_DAT.md  hướng dẫn cài cho người dùng
docs/KIEM_THU_WINDOWS.md   danh sách kiểm thử trên Windows 11
```

## Đóng gói bản phát hành (Windows)

PyInstaller phải build trên Windows. Mọi thiết lập nằm trong `QuanLyChuyenTien.spec` (dạng **thư mục**:
`QuanLyChuyenTien.exe` + `_internal\`; bản một file phải giải nén ra thư mục tạm mỗi lần mở nên chậm). Sau đó
`scripts\bundle_postgres.ps1` chép PostgreSQL 17+ của máy build vào `pgsql\` (chỉ phần cần chạy server, tạo dữ
liệu, sao lưu/khôi phục; kèm thư viện Visual C++ và giấy phép PostgreSQL).

**Cách 1: GitHub Actions (khuyên dùng)** — `.github/workflows/windows-build.yml`, chạy trên `windows-2025`:
chạy toàn bộ test với PostgreSQL 17, build, chép PostgreSQL vào, chạy `QuanLyChuyenTien.exe --self-test` (thử
trọn vòng đời PostgreSQL đi kèm, với PostgreSQL của máy build bị bỏ khỏi PATH), rồi nén
`QuanLyChuyenTien-<phiên bản>-windows-x64.zip` + `SHA256SUMS.txt`.
- Mỗi lần push một nhánh (hoặc chạy tay: tab **Actions** → **Windows build** → **Run workflow**): tải file ở mục **Artifacts**.
- Phát hành: sửa `__version__` trong `app/__init__.py`, rồi đẩy tag trùng phiên bản, ví dụ
  `git tag v1.0.0 && git push origin v1.0.0` → bản phát hành trên GitHub Releases (tag khác phiên bản thì dừng).

**Cách 2: trên máy Windows**
1. Cài Python 3.13 (hoặc 3.12) từ python.org, chọn cài kèm **py launcher**; cài PostgreSQL 17+ (chỉ để lấy file
   chép vào bản phát hành; chọn khác bằng `set QLCT_PG_HOME=<thư mục cài>`).
2. Nhấp đúp `build_exe.bat`. Chờ 1–3 phút. Script build xong sẽ tự chạy `--self-test`; không đạt thì báo BUILD FAILED.
3. Lấy cả thư mục `dist\QuanLyChuyenTien`.

Hướng dẫn cài cho người dùng: `docs/HUONG_DAN_CAI_DAT.md`. Đóng cửa sổ là tắt phần mềm (nếu đang nhập
Excel / sao lưu / khôi phục thì chờ xong mới tắt hẳn), rồi tắt PostgreSQL tích hợp. Nếu máy thiếu WebView2,
phần mềm mở bằng trình duyệt và hiện một hộp thông báo; bấm OK ở hộp đó để tắt.
