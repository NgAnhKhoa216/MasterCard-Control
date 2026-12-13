# Kiểm thử trên Windows 11 (trước khi dùng thật)

GitHub Actions đã tự kiểm 3 việc trên Windows:

- Chạy toàn bộ bộ test với PostgreSQL 17.
- Build file `.exe`.
- Chạy `--self-test`: file `.exe` có đủ thư viện và tài nguyên.

Những việc dưới đây **chỉ kiểm được trên máy thật**: cửa sổ, hộp thoại, dịch vụ Windows, đường dẫn tiếng Việt. Hãy làm trên máy sẽ dùng phần mềm **trước khi** nhập dữ liệu thật, hoặc trên một máy thử.

Ghi kết quả từng dòng (Đạt / Không đạt + mô tả). Nếu không đạt, gửi kèm `%APPDATA%\QuanLyChuyenTien\logs\app.log`.

## A. Cài đặt
| # | Làm | Mong đợi |
|---|---|---|
| A1 | So mã SHA256 của `.exe` và `setup_database.ps1` với `SHA256SUMS.txt` (hướng dẫn cài đặt, bước 1) | Khớp |
| A2 | Chạy `setup_database.ps1` | Báo [OK] từng bước; có `%APPDATA%\postgresql\pgpass.conf` và `%APPDATA%\QuanLyChuyenTien\config.ini` |
| A3 | Chạy lại `setup_database.ps1` lần nữa | Không lỗi, không xóa gì, báo database đã có |
| A4 | Mở `.exe` | Cửa sổ riêng (không phải trình duyệt), tab Tổng quan, không có trang hướng dẫn |
| A5 | Chép `.exe` vào thư mục có dấu cách và chữ tiếng Việt (ví dụ `C:\Phần mềm\Quản lý`) rồi mở | Như A4 |

## B. Dữ liệu
| # | Làm | Mong đợi |
|---|---|---|
| B1 | Tab Excel: nhập file `DBT CHUYỂN KHOẢN 2026.xlsx` | Báo số dòng đã nhập; số liệu ngày cuối khớp sheet Điếm Tiền |
| B2 | Thêm, sửa, xóa một giao dịch; lưu một ngày điếm tiền | Lưu được; đóng rồi mở lại phần mềm vẫn còn |
| B3 | Xuất Excel | Hiện hộp thoại chọn nơi lưu; file mở được trong Excel |

## C. Sao lưu / khôi phục
| # | Làm | Mong đợi |
|---|---|---|
| C1 | Tab Sao lưu → Sao lưu ngay | Có bản mới trong danh sách; có file `.dump` và `.json` trong `%APPDATA%\QuanLyChuyenTien\backups` |
| C2 | Thêm 1 giao dịch, rồi khôi phục bản ở C1 | Hỏi xác nhận (có thời gian, số giao dịch); xong thì giao dịch vừa thêm biến mất; có thêm bản `truoc_khoi_phuc` |
| C3 | Bấm Khôi phục rồi chọn **Cancel** | Báo "Đã hủy, không thay đổi gì" |

## D. Sự cố
| # | Làm | Mong đợi |
|---|---|---|
| D1 | Mở `services.msc`, Stop dịch vụ `postgresql-x64-17`, rồi bấm sang tab khác trong phần mềm | Báo lỗi dễ hiểu (dịch vụ PostgreSQL đang dừng); phần mềm không tự bật dịch vụ |
| D2 | Start lại dịch vụ, bấm Thử lại | Dùng tiếp, không phải mở lại phần mềm |
| D3 | Stop dịch vụ, **đóng** phần mềm rồi mở lại | Trang hướng dẫn nêu dịch vụ đang dừng; Start dịch vụ → Thử lại → vào được |
| D4 | Đóng phần mềm khi đang sao lưu (bấm Sao lưu ngay rồi đóng cửa sổ ngay) | Phần mềm chờ sao lưu xong mới tắt; bản sao lưu dùng được (khôi phục thử) |
| D5 | Gỡ / tắt WebView2 (nếu có máy thử) | Thông báo thiếu WebView2, rồi mở bằng trình duyệt |
| D6 | Mở 2 lần `.exe` cùng lúc | Cả hai chạy (mỗi cái một cổng riêng), dữ liệu chung một database |

## E. An toàn
| # | Làm | Mong đợi |
|---|---|---|
| E1 | Từ một máy khác trong mạng LAN, mở `http://<IP máy này>:8000` | Không vào được (phần mềm chỉ nghe ở 127.0.0.1) |
| E2 | Mở `app.log` và `config.ini` | Không có mật khẩu |
