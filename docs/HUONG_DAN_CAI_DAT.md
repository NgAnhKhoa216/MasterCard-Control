# Hướng dẫn cài đặt (Windows 10/11)

Phần mềm gồm 2 phần cài riêng:

- **PostgreSQL**: nơi lưu dữ liệu, chạy như một dịch vụ của Windows. Cài một lần.
- **QuanLyChuyenTien.exe**: phần mềm. Chỉ là một file, không cần cài.

Dữ liệu nằm trong PostgreSQL, **không** nằm cạnh file `.exe`. Vì vậy thay bản `.exe` mới không làm mất dữ liệu.

## 1. Tải về

Từ trang GitHub Releases của dự án, tải các file của cùng một phiên bản vào **cùng một thư mục**, ví dụ `C:\QuanLyChuyenTien`:

- `QuanLyChuyenTien.exe`
- `setup_database.ps1`
- `SHA256SUMS.txt`
- `HUONG_DAN_CAI_DAT.md` (file này)
- `SAO_LUU_KHOI_PHUC.md`
- `KIEM_THU_WINDOWS.md`

Kiểm tra file tải về không bị hỏng hay bị sửa. Mở PowerShell trong thư mục đó và chạy:

```powershell
Get-FileHash .\QuanLyChuyenTien.exe -Algorithm SHA256
Get-FileHash .\setup_database.ps1 -Algorithm SHA256
```

Mã in ra (không phân biệt chữ hoa/thường) phải giống dòng tương ứng trong `SHA256SUMS.txt`. Nếu khác: **không chạy**, hãy tải lại.

Windows có thể cảnh báo "Windows protected your PC" vì file `.exe` chưa được ký số. Nếu mã SHA256 đã khớp, bấm **More info → Run anyway**.

## 2. Cài PostgreSQL (một lần)

1. Tải bộ cài **PostgreSQL 17 hoặc mới hơn** cho Windows từ trang chính thức postgresql.org (mục Download → Windows; bộ cài do EDB cung cấp).
2. Chạy bộ cài và giữ các lựa chọn mặc định:
   - Cổng (port): **5432**.
   - Mật khẩu cho user `postgres`: tự đặt và **ghi lại cẩn thận**. Chỉ cần dùng ở bước 3; phần mềm không lưu mật khẩu này.
   - Có thể bỏ chọn *Stack Builder*.
3. Sau khi cài xong, PostgreSQL tự chạy như dịch vụ `postgresql-x64-17` và tự bật cùng Windows.

## 3. Tạo database cho phần mềm (một lần)

Đăng nhập **đúng tài khoản Windows sẽ dùng phần mềm**, mở PowerShell trong thư mục ở bước 1 và chạy:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_database.ps1
```

Script hỏi mật khẩu `postgres` (đặt ở bước 2), rồi làm các việc sau:

- Tạo user riêng `qlct_app` (không có quyền quản trị) với mật khẩu ngẫu nhiên.
- Tạo database `quan_ly_chuyen_tien`.
- Lưu mật khẩu của `qlct_app` vào `%APPDATA%\postgresql\pgpass.conf`. Phần mềm chỉ đọc mật khẩu từ file này.
- Tạo file cấu hình `%APPDATA%\QuanLyChuyenTien\config.ini`.
- Kiểm tra PostgreSQL chỉ nhận kết nối từ chính máy này. Nếu chưa đúng, script hỏi trước khi sửa.

Chạy lại script không xóa gì: database đã có thì giữ nguyên.

## 4. Mở phần mềm

Mở `QuanLyChuyenTien.exe`. Lần đầu, phần mềm tự tạo bảng. Muốn mở nhanh, tạo shortcut ra Desktop (chuột phải → Send to → Desktop).

- Phần mềm mở trong cửa sổ riêng, dùng **Microsoft Edge WebView2** (có sẵn trên Windows 10/11 cập nhật). Nếu máy thiếu WebView2, phần mềm báo rồi mở bằng trình duyệt. Cài WebView2 Runtime từ trang của Microsoft là hết.
- Nếu database chưa dùng được, phần mềm hiện trang hướng dẫn kèm lý do, ví dụ: dịch vụ PostgreSQL đang dừng, sai mật khẩu, chưa chạy bước 3. Sửa xong bấm **Thử lại**.
- Có dữ liệu Excel cũ: vào tab **Excel** để nhập.
- Có dữ liệu từ bản cũ dùng SQLite (`chuyen_tien.db`): phải chuyển **trước khi** nhập liệu mới, bằng công cụ chạy từ mã nguồn. Xem `README.md` của dự án, mục "Chuyển dữ liệu từ bản cũ (SQLite)".

## 5. Cập nhật lên bản mới

1. Đóng phần mềm.
2. Thay file `QuanLyChuyenTien.exe` bằng bản mới (kiểm tra SHA256 như bước 1).
3. Mở lại. Nếu bản mới cần đổi cấu trúc database, phần mềm hiện nút **Sao lưu và nâng cấp**: phần mềm sao lưu trước rồi mới nâng cấp.

## 6. Sao lưu

Xem `SAO_LUU_KHOI_PHUC.md`. Phần mềm tự sao lưu trước khi nhập Excel, trước khi khôi phục và trước khi nâng cấp. Ngoài ra nên bấm **Sao lưu ngay** (tab Sao lưu) mỗi ngày, rồi chép thư mục sao lưu sang USB hoặc ổ khác.

## 7. Nhật ký lỗi

`%APPDATA%\QuanLyChuyenTien\logs\app.log`. Nhật ký không bao giờ chứa mật khẩu. Khi báo lỗi, gửi kèm file này.
