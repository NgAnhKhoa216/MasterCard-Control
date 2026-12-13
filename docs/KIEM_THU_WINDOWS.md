# Kiểm thử trên Windows 11 (trước khi dùng thật)

GitHub Actions đã tự kiểm trên Windows:

- Chạy toàn bộ bộ test với PostgreSQL 17, gồm cả PostgreSQL tích hợp (tạo dữ liệu, bật/tắt, chỉ một cửa sổ,
  phần mềm bị tắt ngang, cổng bị chiếm).
- Build bản phát hành và chép PostgreSQL vào.
- Chạy `--self-test` với PostgreSQL của máy build bị bỏ khỏi PATH: bản phát hành có đủ thư viện, và PostgreSQL đi
  kèm tạo được dữ liệu, bật, tạo bảng, sao lưu, tắt.

Những việc dưới đây **chỉ kiểm được trên máy thật**: cửa sổ, hộp thoại, máy chưa từng cài PostgreSQL, đường dẫn
tiếng Việt. Hãy làm trên máy sẽ dùng phần mềm **trước khi** nhập dữ liệu thật, hoặc trên một máy thử.

Ghi kết quả từng dòng (Đạt / Không đạt + mô tả). Nếu không đạt, gửi kèm `%APPDATA%\QuanLyChuyenTien\logs\app.log`
và `%LOCALAPPDATA%\QuanLyChuyenTien\server.log`.

## A. Cài đặt
| # | Làm | Mong đợi |
|---|---|---|
| A1 | So mã SHA256 của file zip với `SHA256SUMS.txt` (hướng dẫn cài đặt, bước 1) | Khớp |
| A2 | Giải nén, mở `QuanLyChuyenTien.exe` lần đầu | Sau khoảng 10–30 giây: cửa sổ riêng (không phải trình duyệt), tab Tổng quan, không có trang hướng dẫn |
| A3 | Mở `%LOCALAPPDATA%\QuanLyChuyenTien` | Có `pgdata`, `pgpass.conf`, `server.log` |
| A4 | Đóng rồi mở lại phần mềm | Mở nhanh hơn lần đầu (không tạo lại dữ liệu) |
| A5 | Chuyển cả thư mục `QuanLyChuyenTien` vào thư mục có dấu cách và chữ tiếng Việt (ví dụ `D:\Phần mềm\Quản lý`) rồi mở | Như A2, dữ liệu vẫn còn |

## B. Dữ liệu
| # | Làm | Mong đợi |
|---|---|---|
| B1 | Tab Excel: nhập file `DBT CHUYỂN KHOẢN 2026.xlsx` | Báo số dòng đã nhập; số liệu ngày cuối khớp sheet Điếm Tiền |
| B2 | Thêm, sửa, xóa một giao dịch; lưu một ngày điếm tiền | Lưu được; đóng rồi mở lại phần mềm vẫn còn |
| B3 | Xuất Excel | Hiện hộp thoại chọn nơi lưu; file mở được trong Excel |
| B4 | Khởi động lại máy, mở phần mềm | Dữ liệu vẫn còn |

## C. Sao lưu / khôi phục
| # | Làm | Mong đợi |
|---|---|---|
| C1 | Tab Sao lưu → Sao lưu ngay | Có bản mới trong danh sách; có file `.dump` và `.json` trong `%APPDATA%\QuanLyChuyenTien\backups` |
| C2 | Thêm 1 giao dịch, rồi khôi phục bản ở C1 | Hỏi xác nhận (có thời gian, số giao dịch); xong thì giao dịch vừa thêm biến mất; có thêm bản `truoc_khoi_phuc` |
| C3 | Bấm Khôi phục rồi chọn **Cancel** | Báo "Đã hủy, không thay đổi gì" |

## D. Sự cố
| # | Làm | Mong đợi |
|---|---|---|
| D1 | Mở `.exe` lần thứ hai khi phần mềm đang mở | Thông báo "đang mở ở một cửa sổ khác"; cửa sổ đang mở vẫn dùng bình thường |
| D2 | Đóng phần mềm, mở Task Manager → tab Details | Không còn tiến trình `postgres.exe` nào thuộc thư mục `QuanLyChuyenTien` (sau vài giây) |
| D3 | Đang mở phần mềm, dùng Task Manager **End task** `QuanLyChuyenTien.exe` (như bị tắt ngang), rồi mở lại | Mở được, dữ liệu đã lưu vẫn còn |
| D4 | Đóng phần mềm khi đang sao lưu (bấm Sao lưu ngay rồi đóng cửa sổ ngay) | Phần mềm chờ sao lưu xong mới tắt; bản sao lưu dùng được (khôi phục thử) |
| D5 | Gỡ / tắt WebView2 (nếu có máy thử) | Thông báo thiếu WebView2, rồi mở bằng trình duyệt |
| D6 | Máy đã cài sẵn một PostgreSQL khác (nếu có) | Phần mềm vẫn mở được, không đụng PostgreSQL đó (dùng cổng riêng, dữ liệu riêng) |

## E. An toàn
| # | Làm | Mong đợi |
|---|---|---|
| E1 | Từ một máy khác trong mạng LAN, mở `http://<IP máy này>:8000` | Không vào được (phần mềm chỉ nghe ở 127.0.0.1) |
| E2 | Mở `app.log` và `server.log` | Không có mật khẩu |
| E3 | Windows Firewall | Không hỏi cho phép `postgres.exe` hay `QuanLyChuyenTien.exe` truy cập mạng |
