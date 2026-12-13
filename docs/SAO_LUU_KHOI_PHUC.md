# Sao lưu và khôi phục dữ liệu

## File backup nằm ở đâu
- Mặc định: `%APPDATA%\QuanLyChuyenTien\backups\` (dán đường dẫn này vào thanh địa chỉ của File Explorer).
  Đường dẫn đầy đủ hiện ở tab **Sao lưu** của phần mềm.
- Đổi chỗ lưu: thêm vào `%APPDATA%\QuanLyChuyenTien\config.ini`:
  ```
  [backup]
  dir = D:\SaoLuu\QuanLyChuyenTien
  ```
- Mỗi backup gồm 2 file cùng tên: `.dump` (dữ liệu) và `.json` (số dòng, tổng tiền, mã kiểm tra). **Giữ cả hai,
  chép cả hai**: thiếu hoặc hỏng file `.json` thì phần mềm không khôi phục file đó.
- Phần mềm **không bao giờ tự xóa** backup. Muốn dọn bớt thì tự xóa các file cũ.
- Nên chép thư mục backup sang USB / ổ khác định kỳ: hỏng ổ cứng thì backup trên cùng ổ cũng mất.

## Khi nào phần mềm tự backup
- Trước mỗi lần **Nhập Excel** (tên file có `truoc_nhap_excel`). Không backup được thì không nhập.
- Trước mỗi lần **khôi phục** (tên file có `truoc_khoi_phuc`): khôi phục nhầm vẫn quay lại được.
- Trước khi **nâng cấp cấu trúc database** (tên file có `truoc_nang_cap`). Không backup được thì không nâng cấp.

Sao lưu thủ công: tab **Sao lưu** → **Sao lưu ngay** (tên file có `thu_cong`).

## Khôi phục
Đóng các cửa sổ khác đang mở dữ liệu (pgAdmin...). Trong lúc khôi phục, không thao tác trên phần mềm.

Trong phần mềm: tab **Sao lưu** → bấm **Khôi phục** ở dòng muốn dùng. Phần mềm kiểm tra file trước, hiện
thời gian và số giao dịch của bản đó để bạn xác nhận, rồi mới khôi phục. Muốn dùng một bản đã cất ở ổ khác:
chép **cả hai** file `.dump` và `.json` vào thư mục sao lưu, bấm **Làm mới**.
Nếu sau khi khôi phục cấu trúc database cũ hơn phần mềm (bản sao lưu từ phiên bản cũ), phần mềm hiện trang
hướng dẫn có nút **Sao lưu và nâng cấp**.

Từ dòng lệnh (khi có Python):
```
python -m app.backup list
python -m app.backup restore <file .dump>             # chỉ kiểm tra file
python -m app.backup restore <file .dump> --confirm   # khôi phục thật
```

Phần mềm sẽ:
1. Kiểm tra file `.json` đủ thông tin, file `.dump` đúng kích thước và mã kiểm tra (sha256), đọc được, đủ bảng.
2. Backup dữ liệu hiện tại (`truoc_khoi_phuc`).
3. Khôi phục trong **một lần duy nhất**.
4. Xác định kết quả bằng cách kiểm tra lại database, rồi báo **một trong ba**:

| Thông báo | Nghĩa | Làm gì |
|---|---|---|
| **ĐÃ KHÔI PHỤC** | Dữ liệu đã thay bằng bản backup; số dòng và tổng tiền khớp file `.json` | Không cần làm gì |
| **Database KHÔNG thay đổi (đã kiểm tra)** | Khôi phục không thành công, dữ liệu y như trước | Đọc lý do. "Database đang được dùng": đóng chương trình khác đang mở dữ liệu rồi thử lại |
| **KHÔNG xác định được kết quả / CẦN KIỂM TRA** | Không đủ bằng chứng để biết dữ liệu đã đổi hay chưa, hoặc đã đổi nhưng không khớp file backup | Mở phần mềm kiểm tra số liệu. Nếu sai: khôi phục lại bản `truoc_khoi_phuc` được nêu trong thông báo |

Phần mềm chỉ báo "không thay đổi" khi đã kiểm tra được trong database, không đoán.

### File `.dump` không có `.json` (ngoại lệ, chỉ dòng lệnh)
Ví dụ file chỉ chép mỗi `.dump`, hoặc tạo bằng pgAdmin. Mặc định bị từ chối. Nếu chắc chắn muốn dùng:
```
python -m app.backup restore <file .dump> --confirm --allow-no-metadata
```
Khi đó **không kiểm tra được** sha256, số dòng và tổng tiền: tự kiểm tra dữ liệu sau khi khôi phục.
File `.json` bị hỏng thì vẫn bị từ chối (xóa hẳn file `.json` nếu thật sự muốn dùng cách trên).
Giao diện phần mềm không có lựa chọn này.

## Nhập Excel khi đang có thao tác khác
Trong lúc backup và nhập Excel, phần mềm khóa ghi các bảng để không thao tác nào chen vào (backup chứa đúng dữ liệu
sắp bị thay). Nếu thao tác khác đang ghi quá 5 giây: báo "Database đang bận", chưa nhập gì; thử lại sau.

## Giới hạn đã biết
- "Khớp" nghĩa là khớp số dòng từng bảng và tổng tiền (giao dịch, ứng tiền, doanh thu, MasterCard, phí phục vụ);
  nội dung file `.dump` được bảo đảm bằng sha256.
- Việc đối chiếu số liệu diễn ra **sau** khi khôi phục xong; nếu không khớp, dữ liệu đã đổi và phần mềm báo
  "CẦN KIỂM TRA" kèm tên bản `truoc_khoi_phuc` để quay lại.
- Chưa chạy thử trên Windows (sẽ kiểm tra trước khi phát hành).

## Lỗi "Không tìm thấy pg_dump/pg_restore"
Ghi thư mục `bin` của PostgreSQL vào `config.ini` (script cài đặt đã tự ghi):
```
[tools]
pg_bin = C:\Program Files\PostgreSQL\18\bin
```
pg_dump phải cùng bản hoặc mới hơn PostgreSQL đang chạy.
