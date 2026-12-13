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

Cần có: PostgreSQL 17 trở lên (bộ cài chính thức, chạy như dịch vụ Windows) và Microsoft Edge WebView2
Runtime (có sẵn trên Windows 10/11 cập nhật).

1. Cài PostgreSQL. Phần mềm **không** tự bật, tắt hay cài PostgreSQL.
2. Chạy một lần để tạo user, database, `pgpass.conf` và `config.ini`:
   `powershell -ExecutionPolicy Bypass -File scripts\setup_database.ps1`
3. Mở `QuanLyChuyenTien.exe` (hoặc `python launcher.py` khi chạy từ mã nguồn). Lần đầu, phần mềm tự tạo bảng.

Nếu database chưa dùng được (dịch vụ PostgreSQL đang dừng, sai mật khẩu, chưa có database…), phần mềm
hiện trang hướng dẫn tiếng Việt; sửa xong bấm **Thử lại**. Khi cấu trúc database cũ hơn phần mềm, trang
này có nút **Sao lưu và nâng cấp**: phần mềm sao lưu trước, rồi mới nâng cấp; nâng cấp lỗi thì dữ liệu giữ nguyên.

Chạy từ mã nguồn (máy phát triển):

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python launcher.py                 # cửa sổ riêng; thêm --browser để mở bằng trình duyệt
```

Cấu hình kết nối: `%APPDATA%\QuanLyChuyenTien\config.ini` (host, port, database, user; **không** có mật khẩu)
và `%APPDATA%\postgresql\pgpass.conf` (mật khẩu). Nhật ký: `%APPDATA%\QuanLyChuyenTien\logs\app.log`.

## Chuyển dữ liệu từ file Excel hiện tại

1. Mở tab **Excel**, chọn file `.xlsx` gốc, bấm **Nhập dữ liệu**.
2. Phần mềm đọc giá trị đã tính sẵn trong file, nên không cần Excel để tính lại.
3. Việc nhập **thay thế** dữ liệu chuyển khoản, MasterCard, doanh thu, điếm tiền và ứng tiền
   đang có. Nhân viên đã khai báo được giữ nguyên.

Đã kiểm chứng với file mẫu: ngày 30/11/2026 cho ra đúng các số của sheet `Điếm Tiền`
(doanh thu 71.051.652; tiền mặt phải nộp 14.693.918; tổng đếm 14.700.000; dư 6.082), và tổng
chuyển khoản cả tháng 11 = 2.098.570.138, phí phục vụ = 76.561.523, đúng như các dòng tổng kết trong file.

## Chuyển dữ liệu từ bản cũ (SQLite)

Bản cũ lưu dữ liệu trong file `chuyen_tien.db`. Chuyển **một lần**, trên máy đã cài PostgreSQL và chạy
`setup_database.ps1`, **trước khi** nhập liệu mới (database đã có dữ liệu thì công cụ từ chối, không ghi đè).
Cần mã nguồn và Python (như mục "Chạy từ mã nguồn" ở trên):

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

Test tự chạy một PostgreSQL tạm (cần `initdb`, `pg_ctl` bản 17+; chọn bản bằng `QLCT_PG_BINDIR`) trên một
cổng trống khác 5432, rồi xóa khi xong. Khi chạy test, các đường dẫn cấu hình, `pgpass`, thư mục sao lưu đều
trỏ vào thư mục tạm và các biến `PG*` / `QLCT_*` của máy bị bỏ qua, nên test không bao giờ chạm cấu hình,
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
  schema.py, migrations/  cấu trúc database (Alembic)
  db.py                chuẩn bị database khi khởi động, nâng cấp sau khi sao lưu
  backup.py            sao lưu / khôi phục (pg_dump / pg_restore)
  migrate_sqlite.py    chuyển dữ liệu từ bản SQLite cũ
  services.py          nghiệp vụ: tính điếm tiền, báo cáo, CRUD
  importer.py          nhập từ file Excel gốc
  exporter.py          xuất báo cáo Excel
  web.py               máy chủ Flask + API JSON
  static/              giao diện (index.html, app.js, style.css)
scripts/setup_database.ps1  tạo user/database lần đầu
tests/                 kiểm thử
QuanLyChuyenTien.spec  thiết lập PyInstaller (đóng gói .exe)
build_exe.bat          build .exe trên máy Windows
.github/workflows/windows-build.yml  build .exe + phát hành nháp trên GitHub
docs/HUONG_DAN_CAI_DAT.md  hướng dẫn cài cho người dùng
docs/KIEM_THU_WINDOWS.md   danh sách kiểm thử trên Windows 11
```

## Đóng gói thành file .exe (Windows)

PyInstaller phải build trên Windows. Mọi thiết lập nằm trong `QuanLyChuyenTien.spec`, dùng chung cho hai cách:

**Cách 1: GitHub Actions (khuyên dùng)** — `.github/workflows/windows-build.yml`, chạy trên `windows-2025`:
chạy toàn bộ test với PostgreSQL 17, build `.exe`, chạy `QuanLyChuyenTien.exe --self-test`, rồi gom
`.exe` + `setup_database.ps1` + hướng dẫn + `SHA256SUMS.txt`.
- Mỗi lần push một nhánh (hoặc chạy tay: tab **Actions** → **Windows build** → **Run workflow**): tải file ở mục **Artifacts**.
- Phát hành: đẩy tag, ví dụ `git tag v1.0.0 && git push origin v1.0.0` → tạo bản **nháp** trên GitHub
  Releases; kiểm tra (`docs/KIEM_THU_WINDOWS.md`) rồi mới bấm **Publish**.

**Cách 2: trên máy Windows**
1. Cài Python 3.13 (hoặc 3.12) từ python.org, chọn cài kèm **py launcher**.
2. Nhấp đúp `build_exe.bat`. Chờ 1–3 phút. Script build xong sẽ tự chạy `--self-test`; không đạt thì báo BUILD FAILED.
3. Lấy file `dist\QuanLyChuyenTien.exe`.

Hướng dẫn cài cho người dùng: `docs/HUONG_DAN_CAI_DAT.md`. Đóng cửa sổ là tắt phần mềm (nếu đang nhập
Excel / sao lưu / khôi phục thì chờ xong mới tắt hẳn); PostgreSQL vẫn chạy bình thường. Nếu máy thiếu
WebView2, phần mềm mở bằng trình duyệt và hiện một hộp thông báo; bấm OK ở hộp đó để tắt.
