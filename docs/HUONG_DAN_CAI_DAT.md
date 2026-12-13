# Hướng dẫn cài đặt (Windows 10/11)

Phần mềm mang theo **PostgreSQL riêng** (nơi lưu dữ liệu): **không cần cài PostgreSQL**, không cần chạy
script nào. Mở phần mềm là dùng được.

- Lần mở đầu tiên: phần mềm tự tạo dữ liệu, mất khoảng 10–30 giây.
- Mỗi lần mở: phần mềm tự bật PostgreSQL. Đóng phần mềm: PostgreSQL tự tắt.
- PostgreSQL chỉ nhận kết nối từ chính máy này (127.0.0.1), mật khẩu do phần mềm tự tạo ngẫu nhiên.

## 1. Tải về

Từ trang GitHub Releases của dự án, tải 2 file của cùng một phiên bản:

- `QuanLyChuyenTien-<phiên bản>-windows-x64.zip`
- `SHA256SUMS.txt`

Kiểm tra file tải về không bị hỏng hay bị sửa. Mở PowerShell trong thư mục chứa file và chạy:

```powershell
Get-FileHash .\QuanLyChuyenTien-*-windows-x64.zip -Algorithm SHA256
```

Mã in ra (không phân biệt chữ hoa/thường) phải giống dòng trong `SHA256SUMS.txt`. Nếu khác: **không dùng**, hãy tải lại.

## 2. Giải nén

Chuột phải file zip → **Extract All...** → chọn nơi giải nén, ví dụ `D:\` hoặc `C:\Users\<tên>\Documents`.
Được thư mục `QuanLyChuyenTien` gồm:

- `QuanLyChuyenTien.exe`: phần mềm.
- `_internal\`, `pgsql\`: thư viện và PostgreSQL đi kèm. **Không xóa, không di chuyển riêng**; muốn chuyển chỗ thì
  chuyển cả thư mục `QuanLyChuyenTien`.
- Các file hướng dẫn `.md`.

Không giải nén vào `C:\Program Files` (cần quyền quản trị để ghi).

## 3. Mở phần mềm

Mở `QuanLyChuyenTien.exe`. Muốn mở nhanh, tạo shortcut ra Desktop (chuột phải → Send to → Desktop).

- Windows có thể cảnh báo "Windows protected your PC" vì phần mềm chưa được ký số. Nếu mã SHA256 ở bước 1 đã khớp,
  bấm **More info → Run anyway**.
- Phần mềm mở trong cửa sổ riêng, dùng **Microsoft Edge WebView2** (có sẵn trên Windows 10/11 cập nhật). Nếu máy
  thiếu WebView2, phần mềm báo rồi mở bằng trình duyệt. Cài WebView2 Runtime từ trang của Microsoft là hết.
- Chỉ mở được **một** cửa sổ phần mềm cùng lúc. Mở lần thứ hai thì phần mềm báo "đang mở ở một cửa sổ khác".
- Có dữ liệu Excel cũ: vào tab **Excel** để nhập.

## 4. Dữ liệu nằm ở đâu

Dữ liệu **không** nằm trong thư mục giải nén, mà ở `%LOCALAPPDATA%\QuanLyChuyenTien` (dán dòng này vào thanh địa
chỉ của File Explorer để mở):

- `pgdata\`: dữ liệu PostgreSQL. **Không sửa, không xóa** thư mục này.
- `pgpass.conf`: mật khẩu PostgreSQL do phần mềm tạo. Mất file này thì phần mềm không vào được dữ liệu, nên hãy
  sao lưu đều đặn (mục 6).

Bản sao lưu và nhật ký nằm ở `%APPDATA%\QuanLyChuyenTien` (thư mục `backups` và `logs`).

## 5. Cập nhật lên bản mới

1. Đóng phần mềm.
2. Tải và kiểm tra bản mới như bước 1.
3. Xóa thư mục `QuanLyChuyenTien` cũ (chỉ thư mục chương trình; dữ liệu ở mục 4 không bị ảnh hưởng), rồi giải nén
   bản mới vào cùng chỗ.
4. Mở lại. Nếu bản mới cần đổi cấu trúc database, phần mềm hiện nút **Sao lưu và nâng cấp**: phần mềm sao lưu
   trước rồi mới nâng cấp.

## 6. Sao lưu

Xem `SAO_LUU_KHOI_PHUC.md`. Phần mềm tự sao lưu trước khi nhập Excel, trước khi khôi phục và trước khi nâng cấp.
Ngoài ra nên bấm **Sao lưu ngay** (tab Sao lưu) mỗi ngày, rồi chép thư mục sao lưu sang USB hoặc ổ khác.

## 7. Khi có lỗi

- Nếu PostgreSQL đi kèm không bật được, phần mềm hiện trang hướng dẫn kèm lý do. Thử đóng phần mềm rồi mở lại;
  vẫn lỗi thì khởi động lại máy.
- Nhật ký của phần mềm: `%APPDATA%\QuanLyChuyenTien\logs\app.log`. Nhật ký của PostgreSQL:
  `%LOCALAPPDATA%\QuanLyChuyenTien\server.log` và thư mục `pgdata\log`. Không file nào chứa mật khẩu. Khi báo lỗi,
  gửi kèm các file này.

## Nâng cao: dùng PostgreSQL cài riêng

Nếu muốn dùng một PostgreSQL 17+ cài riêng (dịch vụ Windows) thay cho PostgreSQL đi kèm, chạy
`scripts\setup_database.ps1` trong mã nguồn của dự án. Script ghi mục `[database]` vào
`%APPDATA%\QuanLyChuyenTien\config.ini`; có mục này thì phần mềm dùng PostgreSQL cài riêng và không bao giờ tự
bật/tắt dịch vụ đó. Dữ liệu của hai cách là riêng biệt.
