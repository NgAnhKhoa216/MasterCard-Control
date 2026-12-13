# Audit & kế hoạch chuyển SQLite → PostgreSQL (giữ Python)

- Cập nhật: 2026-12-12
- Main Developer: Claude Code · Reviewer: Antigravity
- Hướng đã chốt: **giữ Python** (Flask + SQLAlchemy 2 + psycopg 3 + PostgreSQL local + pywebview, đóng gói `.exe`). Không chuyển sang Rust.
- Trạng thái: Phase 0–9 xong phần làm được trên Linux (mục 7–16). Phase 5, 6 được Codex duyệt (APPROVED_WITH_COMMENTS); Phase 7 người dùng duyệt; Phase 8 Codex không thấy lỗi, đã sửa 3 góp ý (mục 15.1). Phase 9: Codex review lại không còn lỗi; GitHub Actions trên Windows **đạt** từ run 49132583968 (mục 16.2). **Còn lại: người dùng kiểm thử trên Windows 11 (`docs/KIEM_THU_WINDOWS.md`).**

## 1. Quyết định của người dùng (2026-12-12)

| # | Câu hỏi | Quyết định |
|---|---|---|
| 1 | Dữ liệu thật | Đã gửi `chuyen_tien.db` và một file CSV (xem mục 3) |
| 2 | Dashboard | Có: số liệu hôm nay + lũy kế đầu tháng |
| 3 | Backup tự động trước khi nhập Excel | Có |
| 4 | Mật khẩu DB | `pgpass.conf` |
| 5 | Nhiều máy | Chỉ 1 máy. Có một bản `.exe` trên repo GitHub; đổi máy thì tải về là dùng |
| 6 | WebView2 | Bộ cài nhỏ / không đóng gói WebView2 |
| 7 | Đưa source vào repo | OK (source v3 nằm ở gốc repo) |

## 2. Phase 0: đã làm

- Chép source `quan_ly_chuyen_tien_v3.zip` vào gốc repo. Chưa sửa code. `README.md` của template được thay bằng README của app.
- `.gitignore` thêm `/data/`, `*.db`, `*.dump`, `config.ini` để dữ liệu tiền thật không bao giờ vào git.
- Test mốc trên SQLite: `python -m unittest discover -s tests` → 18 test, **12 OK, 6 skip** (thiếu file `.xlsx` gốc).
- **Golden snapshot** từ DB thật, chạy bằng code cũ trên bản sao: `data/golden/snapshot_v3_sqlite.json` (không commit). File chứa báo cáo toàn kỳ, tổng từng tháng 3–12, nhân viên, toàn bộ chuyển khoản, MasterCard, ứng tiền, ngày 30/11 và sqlite_sequence. Bản PostgreSQL phải cho ra **giống hệt** snapshot này.

## 3. Dữ liệu thật đã kiểm tra (chỉ đọc)

`~/Downloads/chuyen_tien.db` (sha256 `5458b771…c4fe`, giữ nguyên):

| Bảng | Số dòng | Ghi chú |
|---|---|---|
| staff | 23 | |
| transfers | 9.963 | 2026-03-01 → 2026-12-01, tổng 16.733.802.157, id lớn nhất 9.964 (thiếu 1 id), sequence 9.964 |
| mastercard_days | 275 | tổng 5.528.707.608; phí PV 334.324.382 |
| daily_close | 269 | |
| cash_counts | 18 | 2 ngày: 24/11 (9 dòng, **toàn 0**) và 30/11 |
| advances | 4 | sequence 4 |

- Đối chiếu khớp file Excel gốc: ngày 30/11 dư **6.082**; tổng CK tháng 11 **2.098.570.138**; phí PV tháng 11 **76.561.523**.
- Không có ngày sai định dạng. 56 mã NV trong giao dịch; Python và SQLite chuẩn hóa hoa/thường giống nhau trên cả 56 mã, nên rủi ro mã viết hoa có dấu không xảy ra với dữ liệu hiện tại.
- **Ngày 24/11/2026** có đếm tiền với số tờ toàn 0, nên bị tính là "đã đếm" và báo thiếu bằng đúng số tiền mặt phải nộp. Code gốc vốn xử lý như vậy và sẽ được giữ nguyên. Người dùng nên kiểm tra lại ngày này.

File CSV `DBT CHUYỂN KHOẢN 2026(DBT-2026).csv`: **không dùng được làm dữ liệu kiểm thử**. Khi xuất CSV, các ký tự tiếng Việt đã bị thay bằng `?` (ví dụ `Trung S?n`), file chỉ có 1 sheet, số ở dạng chuỗi `" 547,200 "`. Các test import Excel vẫn cần file **`.xlsx` gốc**.

## 4. Audit source

### 4.1 Nghiệp vụ (giữ nguyên tuyệt đối)
- Tiền mặt phải nộp = Doanh thu − MasterCard − CK thường − CK sau 24h − Khách cọc − CK VAT.
- Dư/thiếu = Tổng đếm − Tiền mặt phải nộp, chỉ tính khi ngày có dòng `cash_counts`; nếu không thì = 0.
- Phân loại theo `staff.loai` của mã NV (không phân biệt hoa thường, bỏ khoảng trắng thừa). Mã chưa khai báo tính vào CK thường. Có 3 mã đặc biệt được seed sẵn.
- Tiền: `to_money` bỏ `.` `,`, làm tròn về số chẵn gần nhất (`round` của Python), không âm. Nội dung tự sinh `N456-{bill:02}-{ddmm}`. MasterCard: tổng = A + G khi tổng bỏ trống; cảnh báo khi A + G ≠ tổng.
- Import Excel thay thế 5 bảng (giữ `staff`). Export Excel ra 5 sheet.

### 4.2 Các chỗ phải sửa khi sang PostgreSQL
| Vị trí | Vấn đề | Cách sửa |
|---|---|---|
| `db.py` | `sqlite3`, `executescript`, `PRAGMA`, `INSERT OR IGNORE` | SQLAlchemy engine + Alembic |
| `services.py`, `importer.py` | ~30 placeholder `?`, `with conn:`, `sqlite3.Row` | `text()` + `:param`, `engine.begin()`, `row._mapping` |
| `services.py:220,260` | `cur.lastrowid` | `RETURNING id` |
| `importer.py:133,151` | `INSERT OR REPLACE` | `ON CONFLICT … DO UPDATE` |
| `importer.py:177` | `INSERT OR IGNORE` | `ON CONFLICT DO NOTHING` |
| `services.py:113` | `GROUP BY t.ngay, loai`: PostgreSQL hiểu `loai` là cột `s.loai`, không phải alias | Ghi rõ biểu thức `COALESCE(...)` |
| Mọi `SUM()` | Trên PostgreSQL, `SUM(bigint)` trả `Decimal`, và Flask đổi `Decimal` thành chuỗi JSON | `SUM(...)::bigint` |
| Cột `DATE` | Flask đổi ngày thành `"Tue, 01 Dec 2026 …"`, làm hỏng frontend và `exporter.py` | JSON provider trả ISO `YYYY-MM-DD`; services trả ngày dạng ISO như cũ |
| Cột tiền | `INTEGER` 32-bit, sát giới hạn 2,1 tỷ | `BIGINT` |
| `da_chuyen` | 0/1 | `BOOLEAN` |
| `web.py:26` | `init_db` chạy mỗi lần khởi động | Kiểm tra phiên bản schema; nâng cấp chỉ sau khi backup và người dùng xác nhận |

### 4.3 Test hiện có
18 test (6 Core, 5 cần file mẫu, 7 API). Chưa có test cho: CRUD ứng tiền, CRUD nhân viên, xóa MasterCard, import sheet Điếm Tiền, parse chuỗi tiền, nội dung từng ô của file export. Các test này sẽ được bổ sung.

## 5. Kế hoạch

Mỗi phase: code, chạy test, xem git diff, bàn giao Antigravity review, người dùng duyệt. Claude **không tự commit hoặc push**.

| Phase | Việc | An toàn dữ liệu |
|---|---|---|
| 1 | `config.py`: đọc host/port/db/user từ `%APPDATA%\QuanLyChuyenTien\config.ini` hoặc biến môi trường; mật khẩu từ `pgpass.conf`. `db.py`: engine SQLAlchemy (`pool_pre_ping`, `connect_timeout=5`, pool nhỏ). Che mật khẩu trong log | Không hardcode mật khẩu |
| 2 | Alembic, migration đầu tiên: 6 bảng kiểu PostgreSQL (IDENTITY, DATE, BIGINT, BOOLEAN, CHECK, index), seed mã đặc biệt bằng `ON CONFLICT DO NOTHING` | Không có `DROP` |
| 3 | Viết lại SQL trong `services.py`, `importer.py`, `exporter.py`, `web.py`; sửa JSON ngày và `Decimal` | Công thức không đổi; test so với golden snapshot |
| 4 | `migrate_sqlite.py`: đọc SQLite chỉ đọc, từ chối nếu PostgreSQL đã có dữ liệu, giữ ID, một transaction, `setval` sequence (transfers 9.964, advances 4), đối chiếu số dòng, tổng tiền từng bảng, tổng theo ngày/tháng/nhân viên với snapshot | Không sửa file SQLite; cần `--confirm` |
| 5 | Backup/restore: `pg_dump -Fc`, kiểm tra bằng `pg_restore --list`; restore tự backup trước rồi chạy `--single-transaction`; tự backup trước khi nhập Excel. Tìm `pg_dump`: cấu hình → registry → `Program Files\PostgreSQL\*\bin` → PATH; kiểm tra phiên bản | Có hướng dẫn khôi phục |
| 6 | Desktop: `launcher.py` dùng **pywebview** (WebView2) thay cho trình duyệt; Flask chạy nền ở 127.0.0.1. Kiểm tra khi khởi động (service, kết nối, DB, schema) kèm trang hướng dẫn tiếng Việt. Đóng app không đụng tới PostgreSQL | Không tự bật hay tắt service |
| 7 | Dashboard (hôm nay + lũy kế tháng) và tab Sao lưu/Khôi phục trong UI | |
| 8 | Test trên PostgreSQL thật, mỗi lần chạy tạo DB `quan_ly_chuyen_tien_test` riêng: CRUD, rollback, Excel, backup/restore, migration, mất kết nối/khởi động lại, khởi động khi DB tắt, golden snapshot | Không bao giờ chạm DB thật |
| 9 | Phát hành Windows: PyInstaller **phải build trên Windows**. Đề xuất GitHub Actions `windows-latest` build `.exe` rồi đính vào **GitHub Releases**, thay vì commit file `.exe` vào git. Hướng dẫn cài PostgreSQL (`listen_addresses='localhost'`, `pg_hba` chỉ cho 127.0.0.1/::1, user riêng không phải superuser). Người dùng kiểm thử trên máy Windows 11 | Không đóng gói PostgreSQL vào `.exe` |

## 6. Còn thiếu / cần người dùng
- Đã có file `.xlsx` gốc (`~/Downloads/Excel/DBT CHUYỂN KHOẢN 2026.xlsx`), nhưng đây là bản đang dùng hằng ngày, có dữ liệu đến 12/12. Sheet Điếm Tiền là ngày 12/12, và ngày 27/11 đã có thêm phí PV 3.175.136. ~~Vì vậy 3 test cũ (viết cho bản Excel lúc 30/11) báo sai lệch khi chạy với file này.~~ Đã xử lý: 3 test này nay đọc số kỳ vọng thẳng từ sheet (ngày trên sheet Điếm Tiền, ô K2:L5 sheet DBT), nên đúng với mọi bản file; đã chạy qua với bản đến 12/12 (kiểm lại ở Phase 8).
- Đã đồng ý phát hành qua GitHub Releases + GitHub Actions (Phase 9).
- **Không cần cài hay cấu hình database trên máy dev**: test tự chạy một PostgreSQL tạm (xem mục 7).
- **Đã chốt (2026-12-12): nguồn dữ liệu ban đầu là file `.xlsx`** (đến 12/12), nhập bằng logic import Excel sẵn có. Công cụ chuyển từ SQLite vẫn được làm theo yêu cầu, và dùng `chuyen_tien.db` để kiểm thử.

## 7. Phase 1: đã làm (2026-12-12)

| File | Nội dung |
|---|---|
| `requirements.txt` | + `SQLAlchemy>=2.0,<3`, `psycopg[binary]>=3.2,<4` |
| `app/config.py` | `DbSettings` (host/port/dbname/user, **không có mật khẩu**), `load_db_settings()` đọc `[database]` trong `config.ini` + biến môi trường `QLCT_DB_*`; từ chối host khác 127.0.0.1/localhost/::1, từ chối dòng `password` trong ini, kiểm tra cổng; `config_dir()`, `pgpass_path()` |
| `app/database.py` | `make_engine()` (pool 5+5, `pool_pre_ping`, `pool_recycle`, `connect_timeout=5`), `safe_url()`, `check_connection()` trả `DbStatus` với thông báo tiếng Việt: server không chạy, chưa có mật khẩu, sai mật khẩu, chưa có database, lỗi khác |
| `tests/pg_cluster.py` | PostgreSQL tạm: `initdb` + `pg_ctl` trong thư mục tạm, chỉ nghe 127.0.0.1 ở cổng trống, xác thực scram, UTF-8, tự xóa khi xong. Không đụng cluster hệ thống, không cần sudo |
| `tests/test_config.py` | 7 test cấu hình |
| `tests/test_database.py` | 10 test trên PostgreSQL thật: pgpass, URL không có mật khẩu, server tắt, thiếu mật khẩu, sai mật khẩu (mật khẩu không xuất hiện trong thông báo), thiếu database (cả khi thông báo không phải tiếng Anh), **tự nối lại sau khi server restart**, rollback transaction, tiếng Việt và `lower()` |

- Code app (`services`, `web`, `importer`, `exporter`) **vẫn chạy SQLite** cho đến Phase 3.
- Kết quả: `python -m unittest discover -s tests` → **35 test, 29 OK, 6 skip** (các test cần đặt `CHUYEN_TIEN_SAMPLE`).
- psycopg không trả sqlstate cho lỗi lúc kết nối, nên phân loại theo: thử TCP trước, rồi đọc thông báo libpq, cuối cùng thử vào database `postgres`. Trên Windows với locale tiếng Việt cần kiểm tra lại (Phase 9).

### Database trên máy Windows (đề xuất cho Phase 2)
PostgreSQL chỉ cài trên máy Windows dùng app (bộ cài chính thức, chạy như service). App không đóng gói PostgreSQL vào `.exe`. Thêm script chạy một lần `setup_database.ps1`: hỏi mật khẩu superuser `postgres`, tạo user `qlct_app` (không phải superuser) với mật khẩu ngẫu nhiên, tạo database `quan_ly_chuyen_tien` (UTF8), ghi `pgpass.conf` và `config.ini`, kiểm tra `listen_addresses`/`pg_hba` chỉ cho localhost. Sau đó lần chạy đầu của app tự tạo bảng (Alembic).

## 8. Phản hồi review Antigravity cho Phase 0–1 (2026-12-12)

| Điểm review | Xử lý |
|---|---|
| `builtin C.UTF-8` cần PostgreSQL 17+ | Ứng dụng và test yêu cầu **PostgreSQL 17+**. `pg_cluster.py` báo lỗi rõ ràng nếu bản thấp hơn |
| `lower()` tiếng Việt trên Windows | Đã xác nhận: locale libc `C` cho `lower('SƠN')` sai, còn `builtin C.UTF-8` cho kết quả đúng. `setup_database.ps1` tạo DB với builtin và **dừng nếu kiểm tra `lower()` thất bại** (áp dụng cả với DB đã có sẵn) |
| Thông báo pgpass ghi tên DB cụ thể | Thông báo hướng dẫn dùng `*`; script ghi `127.0.0.1:<port>:*:qlct_app:…` |
| Mất quyền CONNECT bị báo nhầm là thiếu DB | Khi không nhận ra thông báo lỗi: kiểm tra thẳng `pg_database`, không đoán. Thêm test |
| Host trong config.ini và pgpass phải khớp | Script ghi `127.0.0.1` cho cả hai |
| `config.ini` có BOM | Đọc bằng `utf-8-sig`. Script ghi `pgpass.conf`/`config.ini` **không BOM**. Thêm test |
| `config_path()` bỏ qua tham số `env` | Sửa, thêm test |
| Biến môi trường rỗng bị bỏ qua | Giữ nguyên: biến rỗng coi như không đặt |
| Import `pg_cluster` | Giữ nguyên: lệnh test chính thức là `discover -s tests` |
| IDENTITY BY DEFAULT | Đã dùng `GENERATED BY DEFAULT AS IDENTITY`; có test chèn id 9964 |
| `cash_counts` BIGINT | Đổi `menh_gia`, `so_luong` sang BIGINT (INTEGER × INTEGER tràn số sẽ báo lỗi) |
| `parse_date`/`isfinite`/ResourceWarning/README | Làm ở Phase 3 |

## 9. Phase 2: đã làm (2026-12-12)

| File | Nội dung |
|---|---|
| `requirements.txt` | + `alembic>=1.13,<2` |
| `alembic.ini`, `app/migrations/env.py`, `script.py.mako` | Alembic; kết nối lấy từ config.ini + pgpass (không ghi URL/mật khẩu trong file). Mẫu migration mới mặc định **chặn downgrade** |
| `app/migrations/versions/0001_initial_schema.py` | 6 bảng: IDENTITY BY DEFAULT, DATE, BIGINT (tiền, mệnh giá, số tờ), BOOLEAN, `CHECK so_tien > 0`, `CHECK loai`, index `ngay`; seed 3 mã đặc biệt `ON CONFLICT DO NOTHING`; downgrade bị chặn |
| `app/schema.py` | `schema_state()`: EMPTY / CURRENT / OUTDATED / NEWER / UNMANAGED. `ensure_schema()` **chỉ tự tạo bảng khi DB trống**; OUTDATED cần backup và xác nhận (Phase 5–6); NEWER/UNMANAGED không bị đụng tới |
| `scripts/setup_database.ps1` | Chạy một lần trên Windows (UTF-8 BOM, CRLF cho PowerShell 5.1): tìm PostgreSQL (registry → Program Files), kiểm tra service đang chạy (không tự bật), hỏi mật khẩu `postgres` (không lưu), kiểm tra PG 17+, tạo user `qlct_app` (không phải superuser, mật khẩu ngẫu nhiên 32 ký tự, truyền qua stdin), tạo DB UTF-8 builtin C.UTF-8 (DB có sẵn thì giữ nguyên), kiểm tra `lower()`, ghi pgpass (sao lưu file cũ) + config.ini, cảnh báo/hỏi đổi `listen_addresses`, kiểm tra `pg_hba`, thử kết nối bằng user của app |
| `tests/test_schema.py` | 11 test: tạo bảng trên DB trống, chạy lại không đổi gì, kiểu cột, ràng buộc, seed, giữ id cũ + mặc định, so khớp mã NV tiếng Việt, DB lạ/mới hơn không bị đụng, DB cũ hơn không tự nâng cấp, downgrade bị chặn |

- Kết quả: `python -m unittest discover -s tests` → **49 test, 43 OK, 6 skip**.
- `setup_database.ps1` **chưa chạy trên Windows**. Các câu SQL/psql trong script đã chạy thử trên PostgreSQL 18 (Linux), với đúng tham số script truyền. Cần chạy thật trên máy Windows 11 trước khi coi là xong (Phase 9 hoặc sớm hơn nếu người dùng muốn).

## 10. Phase 3: nghiệp vụ chạy trên PostgreSQL (2026-12-12)

| File | Thay đổi |
|---|---|
| `app/services.py` | SQL viết lại bằng `text()` + tham số đặt tên (`:ngay`…), không ghép chuỗi dữ liệu người dùng. `RETURNING id`, `ON CONFLICT`, mọi `SUM(...)::bigint`, `GROUP BY` ghi rõ biểu thức `COALESCE`. Ngày: dùng `date` khi truy vấn, trả ra `'YYYY-MM-DD'` như v3. Bỏ `with conn:` vì transaction do người gọi quản lý. **Công thức tính không đổi.** |
| `app/importer.py` | Cùng logic đọc ô; `INSERT OR REPLACE/IGNORE` đổi thành `ON CONFLICT`; chuyển khoản ghi theo lô (executemany) |
| `app/db.py` | Thay phần SQLite bằng `prepare()`: kiểm tra kết nối → `ensure_schema` → thêm mã đặc biệt nếu thiếu (như `init_db` cũ) |
| `app/web.py` | `create_app(engine, settings)`. **Mỗi request API là một transaction** (thành công thì commit, lỗi thì rollback). Database chưa sẵn sàng thì trả 503 kèm thông báo tiếng Việt và tự kiểm tra lại ở request sau. Mất kết nối giữa chừng thì 503. Thêm `/api/status` |
| `tests/test_app.py` | Viết lại cho PostgreSQL (database mẫu đã có bảng, mỗi test copy ra DB riêng). Giữ mọi test cũ; thêm: mã đặc biệt viết hoa có dấu, ngày đếm toàn 0, parse tiền + NaN/Inf, CRUD ứng tiền/nhân viên/MasterCard, số tiền > 2,1 tỷ, kiểu JSON (int, ngày ISO), nội dung file export, request lỗi không lưu gì, DB không chạy → 503, config sai → 503. Test so với Excel đọc **số Excel tự tính trong file** (sheet Điếm Tiền, ô K2:L5 của DBT-2026), nên vẫn đúng khi file được cập nhật |
| `tests/test_golden.py` | Nhập cùng file `.xlsx` vào PostgreSQL rồi so **toàn bộ** với kết quả của code v3 gốc (SQLite): thống kê import, báo cáo toàn kỳ, 12 tháng, nhân viên, 10.399 giao dịch, MasterCard, ứng tiền, ngày 12/12. Bỏ qua nếu file Excel khác sha256 trong snapshot |

### Khác biệt hành vi so với v3 (có chủ đích)
1. Danh sách nhân viên: mã chưa khai báo xuất hiện với nhiều cách viết hoa/thường (ví dụ `Hanntn3042`/`hanntn3042`) thì **hiển thị cách viết xuất hiện đầu tiên**. v3 phụ thuộc thứ tự ngẫu nhiên của `DISTINCT` (SQLite tình cờ trả theo thứ tự ghi).
2. Báo cáo nhân viên: thêm sắp xếp phụ theo mã khi tổng tiền bằng nhau (v3 không cố định thứ tự).
3. Service tự kiểm tra ngày (`parse_date`), kể cả khoảng lọc: ngày sai như `2026-02-31` báo lỗi 400. Qua API thì v3 cũng đã từ chối như vậy.
4. `to_money` từ chối NaN/Inf (400 thay vì 500).
5. Lưu điếm tiền và đọc lại tổng hợp nằm trong một transaction (v3 commit giữa hai bước).
6. `/api/meta` cần database sẵn sàng; database lỗi thì trả 503 kèm thông báo, thay vì app không khởi động được.

### Kết quả kiểm thử
- `CHUYEN_TIEN_SAMPLE=<file .xlsx> python -m unittest discover -s tests` → **67 test, tất cả OK** (PostgreSQL 18.7 tạm).
- Không đặt `CHUYEN_TIEN_SAMPLE` → 67 test, OK, 13 skip.
- Excel (12/12): doanh thu 25.425.253, MasterCard 6.119.850, CK 21.040.240, tiền mặt nộp về −1.734.837, tổng đếm 3.329.000, dư 5.063.837: khớp cả ô Excel tự tính lẫn code v3.

### Chưa làm trong Phase 3
- Chưa mở giao diện thật để bấm thử (frontend không đổi, các API giữ nguyên định dạng và đã có test). Sẽ chạy thử giao diện ở Phase 6 cùng pywebview.
- README và `build_exe.bat` vẫn mô tả bản SQLite/trình duyệt: sẽ cập nhật ở Phase 6 và 9.
- Nhập Excel vẫn **xóa và thay** 5 bảng như v3; tự backup trước khi nhập sẽ có ở Phase 5.

## 11. Phase 4: chuyển dữ liệu SQLite → PostgreSQL (2026-12-13)

Trước đó: sửa theo review Phase 3 (xem `docs/reviews/PHASE3_REVIEW.md` mục 4).

| File | Nội dung |
|---|---|
| `app/migrate_sqlite.py` | `python -m app.migrate_sqlite <chuyen_tien.db>` chỉ kiểm tra và in số dòng/tổng tiền; thêm `--confirm` mới ghi. Chi tiết bên dưới |
| `tests/test_migrate_sqlite.py` | 13 test: chạy thử không ghi; giữ id/ngày/tiền (cả số > 2,1 tỷ, mã đặc biệt viết hoa có dấu); sequence không dùng lại id đã xóa; từ chối khi PostgreSQL đã có dữ liệu (kể cả chỉ sửa mã đặc biệt); dữ liệu nguồn sai được liệt kê và không ghi gì; file không phải SQLite/không đúng mẫu/không tồn tại; file nguồn chỉ đọc (chmod 444) vẫn chuyển được; đối chiếu sai → rollback toàn bộ rồi chạy lại được; DB trống tự tạo bảng (chạy thử thì không); DB lạ bị từ chối; CLI. **Dữ liệu thật** (`data/golden/source_copy.db`, bản sao): 9.963 giao dịch, id tiếp theo 9.965 / 5, kết quả báo cáo, danh sách, ngày 30/11 và tổng 10 tháng **khớp hoàn toàn** code v3 |

Cách công cụ làm:
1. Mở SQLite bằng `mode=ro`, ghi sha256 trước và sau (đổi thì cảnh báo). Không bao giờ ghi/xóa file nguồn.
2. Đọc 6 bảng, kiểm tra từng giá trị (ngày đúng `YYYY-MM-DD` và có thật, số nguyên, `da_chuyen` 0/1, `loai` hợp lệ, `ma_key` khớp `ma`, `so_tien > 0`). Có lỗi thì liệt kê tối đa 20 lỗi và dừng, không tự sửa.
3. Kiểm tra PostgreSQL: schema phải trống hoặc đúng phiên bản; có dữ liệu thì từ chối (3 mã đặc biệt mặc định không tính là dữ liệu, mã đã sửa thì có tính).
4. Với `--confirm`, làm trong **một transaction**: `LOCK TABLE` (app đang mở không chen vào được) → kiểm tra lại DB trống → ghi với id gốc → `setval` = max(id lớn nhất, `sqlite_sequence`) + 1 → **đọc lại từng dòng và so với nguồn** → khớp hết mới commit.
5. Nguồn thiếu mã đặc biệt nào thì thêm như `init_db` của bản cũ (bản cũ cũng tự thêm lại mỗi lần mở).

### Nạp dữ liệu ban đầu từ `.xlsx`
Không viết công cụ riêng: dùng nút **Nhập Excel** sẵn có trong app trên database mới (còn trống, nên không mất gì). Việc nhập chạy trong một transaction và đã có test so khớp toàn bộ với v3 (`tests/test_golden.py`). Phase 5 thêm tự backup trước mỗi lần nhập.

### Kết quả kiểm thử
- `CHUYEN_TIEN_SAMPLE=<file .xlsx> python -m unittest discover -s tests` → **85 test, OK**.
- Không có file Excel → 85 test, OK, 13 skip. `source_copy.db` không đổi (sha256 `5458b771…`).

### Chưa làm
- Bản `.exe` chưa có cách chạy công cụ này (cần thêm lệnh hoặc nút ở Phase 6/7, ví dụ `QuanLyChuyenTien.exe --migrate-sqlite <file>`). Người dùng đã chọn `.xlsx` làm nguồn dữ liệu ban đầu nên không chặn việc phát hành.

## 12. Phase 5: sao lưu / khôi phục (2026-12-13)

Trước đó: sửa theo review Phase 4 (xem `docs/reviews/PHASE4_REVIEW.md` mục 4).

| File | Nội dung |
|---|---|
| `app/backup.py` | `create_backup`, `verify_backup`, `list_backups`, `restore_backup`, CLI `python -m app.backup list/create/verify/restore` |
| `app/config.py` | `pg_bin_dir()` (`[tools] pg_bin` / `QLCT_PG_BIN`), `backup_dir()` (`[backup] dir` / `QLCT_BACKUP_DIR`, mặc định `%APPDATA%\QuanLyChuyenTien\backups`) |
| `app/web.py` | **Nhập Excel luôn backup trước**; backup lỗi thì trả 500 và không nhập. API: `GET /api/backups`, `POST /api/backups` (backup tay), `POST /api/backups/restore` `{name, confirm: true}` (chưa có `confirm` thì 400). `/api/backups*` dùng được cả khi bảng chưa sẵn sàng (khôi phục là cách sửa DB hỏng) |
| `scripts/setup_database.ps1` | Ghi thêm `[tools] pg_bin` vào `config.ini` mới |
| `docs/SAO_LUU_KHOI_PHUC.md` | Hướng dẫn cho người dùng |
| `tests/test_backup.py` | 11 test; `tests/test_config.py` +2 |

Cách làm:
- **Backup:** mở transaction `REPEATABLE READ READ ONLY`, `pg_export_snapshot()`, đếm dòng và tổng tiền, chạy `pg_dump -Fc --snapshot` trên **cùng snapshot**. Ghi ra `.partial`, kiểm tra bằng `pg_restore --list` (đủ 6 bảng + `alembic_version`) rồi mới đổi tên. File `.json` bên cạnh ghi số dòng, tổng tiền, phiên bản schema, sha256.
- **Tìm pg_dump:** `config.ini` → registry `HKLM\SOFTWARE\PostgreSQL\Installations` → `Program Files\PostgreSQL\*\bin` (bản mới nhất trước) → `PATH`; phải cùng bản hoặc mới hơn server. Chạy với `-w`, bỏ `PGPASSWORD`, mật khẩu từ pgpass; Windows ẩn cửa sổ console (`CREATE_NO_WINDOW`).
- **Restore:** kiểm tra file (đọc được, đủ bảng, đúng sha256) → **tự backup DB hiện tại** (lỗi thì dừng) → `pg_restore --clean --if-exists --no-owner --no-privileges --single-transaction --exit-on-error` → đối chiếu số dòng và tổng tiền với `.json`.
- **Chờ khóa:** file dump tự đặt `lock_timeout = 0` (nên `PGOPTIONS` vô tác dụng; đã gặp test bị treo). Thay bằng một kết nối canh `pg_stat_activity`: pg_restore chờ khóa quá 10 giây thì `pg_cancel_backend` → rollback, báo "database đang được dùng".
- Không bao giờ tự xóa backup.

Test bao phủ: backup có `.json` đúng số liệu; khôi phục ra đúng dữ liệu cũ (báo cáo, giao dịch, nhân viên); chạy thử không đổi gì; restore bị chặn khóa → hủy, dữ liệu giữ nguyên, đã có backup trước khi khôi phục; file bị sửa 1 byte (sha256), file rác, dump của DB khác đều bị từ chối; pg_dump bản cũ → báo lỗi kèm hướng dẫn; tên file `../`; API nhập Excel tự backup và hoàn tác được bằng restore; backup lỗi thì không nhập; xem danh sách backup khi DB tắt; CLI.

### Kết quả kiểm thử
- `CHUYEN_TIEN_SAMPLE=<file .xlsx> python -m unittest discover -s tests` → **99 test, OK**.
- Không có file Excel → 99 test, OK, 13 skip. Test chỉ ghi vào thư mục tạm (`QLCT_BACKUP_DIR`, `APPDATA`, `XDG_CONFIG_HOME` trỏ vào tempdir).

### Chưa làm / cần kiểm tra trên Windows (Phase 9)
- Chưa chạy trên Windows: tìm pg_dump qua registry, `CREATE_NO_WINDOW`, đường dẫn có dấu cách/tiếng Việt, pg_dump đọc `%APPDATA%\postgresql\pgpass.conf`; `_publish_no_clobber` nhánh Windows (`os.rename` không ghi đè); backup/khôi phục thật trên Windows 11.
- Giao diện sao lưu/khôi phục: Phase 7 (API đã sẵn).
- Khôi phục backup từ **bản phần mềm cũ hơn** (schema cũ) hoặc **mới hơn**: dữ liệu được khôi phục, sau đó app báo trạng thái schema (`OUTDATED`/`NEWER`) như mọi lần khởi động. Nâng cấp schema sau backup + xác nhận thuộc Phase 6.

### 12.1 Sửa theo review Codex (2026-12-13)

Codex (review độc lập, chỉ đọc) nêu 6 điểm; phân loại và xử lý chi tiết ở `docs/reviews/PHASE5_REVIEW.md` mục 4.

| File | Thay đổi |
|---|---|
| `app/backup.py` | **Kết quả khôi phục theo bằng chứng**: `COMPLETED` / `ROLLED_BACK` (`RestoreRolledBack`) / `UNKNOWN` (`RestoreOutcomeUnknown`). Bằng chứng: OID của 7 bảng (`public`, `relkind r/p`) trước/sau, phiên pg_restore trên server đã kết thúc (chờ, quá hạn thì `pg_terminate_backend`), số dòng + tổng tiền so với `.json`. Kết nối canh + OID lấy **trước** khi chạy pg_restore; mọi ngoại lệ sau khi chạy (kể cả Ctrl+C) đều dừng (terminate → kill) và thu hồi tiến trình, đánh giá kết quả, rồi mới báo; `KeyboardInterrupt` được raise lại kèm ghi chú kết quả. **Metadata bắt buộc và đầy đủ** (`format` = 1, `sha256`, `size`, `schema`, `counts` đúng 6 bảng, `totals` đúng 5 mục, kiểu số nguyên không phải bool); thiếu `.json` chỉ được chấp nhận qua `--allow-no-metadata` (CLI); `.json` hỏng luôn bị từ chối. Ghi `.json` trước, đổi tên `.dump` sau cùng |
| `app/web.py` | Nhập Excel: `SET LOCAL lock_timeout = '5s'` + `LOCK TABLE` 6 bảng `SHARE ROW EXCLUSIVE` **trước** khi backup. Lỗi `55P03` (hết thời gian chờ khóa) và `40P01` (deadlock) ở mọi API → 503 "Database đang bận", transaction rollback, không bị coi là mất kết nối. API khôi phục trả `outcome`, `content_verified`; không bao giờ bỏ qua metadata |
| `tests/test_backup.py` | 11 → 40 test |

Kết quả: `CHUYEN_TIEN_SAMPLE=<file .xlsx> python -m unittest discover -s tests` → **128 test, OK**; không có file Excel → 128 test, OK, 13 skip.

Giới hạn còn lại: đối chiếu nội dung là số dòng + tổng tiền (không so từng dòng) và diễn ra sau commit; khôi phục bằng `--allow-no-metadata` chỉ xác nhận được "đã thay bảng"; `engine.dispose()` khi khôi phục không đóng các kết nối đang được request khác mượn (SQLAlchemy đóng khi thu gom rác); chưa chạy trên Windows.

### 12.2 Sửa theo review lần 2 của Codex (2026-12-13)
- `app/backup.py`: tên backup được giữ chỗ nguyên tử (`_reserve`: tạo `.json` bằng `O_EXCL`), file tạm riêng mỗi lần (`.<uuid>.partial`), công bố `.dump` không ghi đè (`_publish_no_clobber`); khi lỗi chỉ dọn file của chính lần đó. Tên file giữ dạng `qlct_<thời gian>_<lý do>[_n].dump`.
- `tests/test_backup.py`: test đồng thời (Barrier/Event) và test thứ tự ghi; kết nối giữ khóa trong test dùng engine riêng.
- Kết quả: 133 test OK (có file Excel); 133 OK, 13 skip (không có file Excel). Chi tiết: `docs/reviews/PHASE5_REVIEW.md` mục 4.

## 13. Phase 6: cửa sổ desktop, kiểm tra khi khởi động, nâng cấp cấu trúc (2026-12-13)

| File | Thay đổi |
|---|---|
| `launcher.py` | Viết lại. Flask chạy nền (`werkzeug.make_server`, chỉ 127.0.0.1, cổng trống từ 8000); mở cửa sổ **pywebview** (WebView2), `ALLOW_DOWNLOADS` bật để "Xuất Excel" tải được file. Không mở được cửa sổ (thiếu pywebview / WebView2 / GUI) thì mở trình duyệt và giữ một hộp thông báo "Bấm OK để tắt" (Windows) hoặc chờ Ctrl+C. `--browser` để chọn trình duyệt. Đóng cửa sổ: ngừng nhận request, **chờ thao tác dài chạy xong** (không có mốc bỏ dở; mỗi phút ghi nhật ký "đang chờ"), rồi `engine.dispose()`. Nhật ký `<thư mục cấu hình>/logs/app.log` (xoay vòng 3 × 1 MB). Không bao giờ gọi lệnh nào tới dịch vụ PostgreSQL |
| `app/database.py` | Khi không kết nối được cổng, trên Windows đọc trạng thái dịch vụ `postgresql*` (registry + `sc query`, chỉ đọc; trạng thái theo **mã số** nên không phụ thuộc ngôn ngữ Windows): đang dừng / đang khởi động / đang chạy nhưng sai cổng / chưa cài |
| `app/db.py` | `Readiness.code` (mã kết nối, `config_error`, `schema_outdated/newer/unmanaged`, `prepare_failed`), `can_upgrade`. `upgrade_schema()`: chỉ khi `OUTDATED` → sao lưu `truoc_nang_cap` (lỗi thì không nâng cấp) → mọi migration trong **một** transaction → kết quả lấy từ phiên bản đọc lại trong database: `upgraded` / `unchanged` / `unknown` (không suy ra từ việc có lỗi hay không) |
| `app/web.py` | `/api/status` trả `code`, `can_upgrade`; 503 kèm `code`. `POST /api/schema/upgrade` (cần `confirm: true`; 409 nếu không phải `OUTDATED`; giữ khóa như khôi phục). `BusyTracker`: đếm nhập Excel / sao lưu / khôi phục / nâng cấp từ đầu request tới sau commit |
| `app/static/*` | Trang "Chưa dùng được dữ liệu": thông báo, chi tiết lỗi, nút **Thử lại**, nút **Sao lưu và nâng cấp** (có hộp xác nhận) khi `can_upgrade`; ẩn các tab dữ liệu khi chưa sẵn sàng. Tách dựng giao diện (một lần) và tải dữ liệu để bấm Thử lại an toàn |
| `run.py` | Chỉ nghe 127.0.0.1 (trước đây đọc biến `HOST`) |
| `build_exe.bat` | `--windowed`, đóng gói thêm `app\migrations` (thiếu thì bản .exe không tạo/nâng cấp được bảng); chọn cố định Python 3.13 (không có thì 3.12) |
| `requirements.txt` | + `pywebview>=6.2,<7` (trên Windows kéo theo `pythonnet`) |
| `README.md` | Cài đặt, chạy, sao lưu, cấu trúc, đóng gói theo bản PostgreSQL + cửa sổ riêng |
| `tests/test_desktop.py` | 24 test (mới) |

Kết quả: `CHUYEN_TIEN_SAMPLE=<file .xlsx> python -m unittest discover -s tests` → **157 test, OK**; không có file Excel → 157 test, OK, 13 skip. Sau review Codex: 158 test (mục 13.1).
Ngoài test tự động: mở giao diện thật trong trình duyệt (PostgreSQL tạm) với 3 máy chủ: PostgreSQL tắt (trang hướng dẫn, Thử lại → "Vẫn chưa được"), cấu trúc cũ (bấm Sao lưu và nâng cấp → nâng cấp xong, giao diện chính tự mở), bình thường (dữ liệu hiện đúng); không có lỗi JavaScript.

### Đã kiểm chứng bằng test
- Toàn bộ migration chạy trong một transaction: 0002 chạy được + 0003 lỗi → cả 0002 bị rollback, phiên bản vẫn 0001.
- Không xác nhận / xác nhận sai kiểu → 400, không sao lưu; cấu trúc đúng phiên bản hoặc mới hơn → 409, không đụng tới.
- Sao lưu lỗi → không nâng cấp. Lỗi sau khi đã commit → báo đã nâng cấp. Không đọc lại được phiên bản → `unknown`.
- Đóng phần mềm chờ thao tác dài; khi chạy `main()` không có lệnh hệ thống nào được gọi.

### Chưa làm / giới hạn
- **Chưa chạy cửa sổ pywebview thật**: máy Linux không có GTK/Qt cho pywebview; cửa sổ WebView2, tải file "Xuất Excel" qua hộp lưu file, hộp thông báo khi thiếu WebView2, đọc dịch vụ bằng `sc query` cần kiểm tra trên Windows 11 (Phase 9).
- `build_exe.bat` chọn cố định Python 3.13 (không có thì 3.12). `pythonnet` 3.2.1 (pywebview trên Windows) hỗ trợ Python 3.11–3.15, nhưng bản .exe chưa được build/chạy thử trên Windows với phiên bản nào. Nếu thư mục `.venv` trên máy build đã tạo bằng Python khác thì cần xóa nó trước khi build.
- Đóng cửa sổ khi đang có thao tác dài: cửa sổ đóng ngay, tiến trình chờ chạy xong trong nền (không hiện kết quả). Chưa có hộp hỏi lại.
- Bản .exe chưa có lệnh dòng lệnh (`backup`, `migrate-sqlite`): cửa sổ `--windowed` không có console; để Phase 7 (nút trong giao diện).
- Phần "Sao lưu" trong tab Excel vẫn là chữ của bản SQLite: thay bằng tab Sao lưu/Khôi phục ở Phase 7.
- Chưa chặn mở hai cửa sổ phần mềm cùng lúc (mỗi cửa sổ một cổng, cùng database; an toàn nhờ transaction và khóa bảng).

### 13.1 Sửa theo review Codex (2026-12-13)
Codex: APPROVED_WITH_COMMENTS. Chi tiết: `docs/reviews/PHASE6_REVIEW.md` mục 4.
- `launcher.Server.stop`: bỏ mốc 30 phút; chờ thao tác dài tới khi xong, ghi nhật ký mỗi phút. Test mới: request sao lưu thật đang chạy trong luồng máy chủ, tắt phần mềm chờ qua nhiều khoảng ghi nhật ký, request chạy trọn và trả 201.
- `build_exe.bat`: chọn cố định `py -3.13`, không có thì `py -3.12`.

## 14. Phase 7: Tổng quan (Dashboard) và tab Sao lưu (2026-12-13)

| File | Thay đổi |
|---|---|
| `app/services.py` | `dashboard(conn, ngay)`: ngày đang chọn + lũy kế từ ngày 1 của tháng tới ngày đó. **Không có công thức mới**: chỉ dùng `day_summaries`, `totals`, `report`, `list_advances`; thêm một câu đếm số giao dịch. Ngày cần xem lại: đã đếm mà lệch; có doanh thu mà chưa đếm. 5 nhân viên (loại "Nhân viên") chuyển khoản nhiều nhất trong tháng |
| `app/web.py` | `GET /api/dashboard?ngay=` (mặc định hôm nay; ngày sai → 400) |
| `app/static/*` | Tab **Tổng quan** (mở đầu tiên): bảng ngày / từ đầu tháng, danh sách cần xem lại (bấm vào ngày → mở tab Điếm tiền ngày đó; hiện tối đa 8 dòng), top nhân viên. Tab **Sao lưu**: Sao lưu ngay, danh sách (thời gian, lý do, số giao dịch CK, tổng CK, dung lượng, tình trạng `.json`), Khôi phục 2 bước (kiểm tra file → hộp xác nhận có thời gian/số giao dịch → khôi phục), báo rõ 3 kết quả (đã khôi phục / không thay đổi / cần kiểm tra), sau đó kiểm tra lại database (có thể hiện trang nâng cấp). Bỏ hướng dẫn sao lưu kiểu SQLite trong tab Excel |
| `README.md`, `docs/SAO_LUU_KHOI_PHUC.md` | Thêm 2 tab; hướng dẫn khôi phục trong giao diện; bản sao lưu `truoc_nang_cap` |
| `app/schema.py` | `upgrade_to_head`: `SET LOCAL lock_timeout = '10s'` trong transaction nâng cấp. Trước đây chương trình khác giữ khóa bảng thì migration chờ mãi (giao diện treo, tắt phần mềm cũng treo vì phải chờ thao tác dài). Giờ báo lỗi, rollback, "không thay đổi" |
| `tests/test_dashboard.py` | 8 test (mới); `tests/test_desktop.py` +1 test khóa bảng khi nâng cấp |

Kết quả: `CHUYEN_TIEN_SAMPLE=<file .xlsx> python -m unittest discover -s tests` → **167 test, OK**; không có file Excel → 167 test, OK, 14 skip.
Ngoài test tự động, mở giao diện thật (PostgreSQL tạm, dữ liệu nhập từ file Excel mẫu) trong trình duyệt: Tổng quan hiện đúng; Sao lưu ngay → thêm 1 giao dịch → Khôi phục → giao dịch đó mất, có bản `truoc_khoi_phuc`, danh sách tự tải lại; nhánh "không thay đổi" và "cần kiểm tra" của giao diện thử bằng phản hồi giả lập; không có lỗi JavaScript.

### Đã kiểm chứng bằng test
- Tổng quan bằng đúng `day_summaries` (ngày) và `report(...)["totals"]` (tháng); không tính ngày tháng trước và ngày sau ngày chọn.
- Với dữ liệu thật: mọi tháng trong file, tổng quan ngày cuối tháng = tổng báo cáo cùng khoảng.

### Chưa làm / giới hạn
- Dữ liệu nhập từ Excel chỉ có số tờ của một ngày (sheet Điếm Tiền ghi đè hằng ngày), nên các ngày cũ hiện "có doanh thu nhưng chưa đếm tiền".
- Bước "chỉ kiểm tra file" của API khôi phục trả 400 (thiết kế Phase 5); trình duyệt ghi nó vào console như lỗi, không ảnh hưởng hoạt động.
- Chưa có nút xóa bản sao lưu cũ (phần mềm không bao giờ tự xóa, theo tài liệu) và chưa có nút chọn file sao lưu ở chỗ khác (phải chép vào thư mục sao lưu).
- Công cụ chuyển dữ liệu từ SQLite chưa có trong giao diện (người dùng đã chọn nhập từ `.xlsx`; vẫn chạy được bằng `python -m app.migrate_sqlite`).
- Giao diện chưa chạy trong cửa sổ WebView2 thật (Phase 9).

### 14.1 Sửa theo review Codex (2026-12-13)
Chi tiết: `docs/reviews/PHASE7_REVIEW.md` mục 4.
- `app/static/app.js`: sau khi đã gửi lệnh khôi phục / nâng cấp, lỗi mạng hoặc phản hồi không phải JSON → báo "CẦN KIỂM TRA, dữ liệu có thể đã thay đổi" và luôn kiểm tra lại trạng thái; máy chủ không trả lời → trang hướng dẫn. Đã thử trên trình duyệt thật với lỗi giả lập (chưa có test JavaScript tự động: cần thêm công cụ, chưa được duyệt).

## 15. Phase 8: kiểm thử trên PostgreSQL thật (2026-12-13)
Người dùng duyệt Phase 7 và cho phép làm tiếp các phase sau nếu Claude Code và Codex review không thấy lỗi; không thêm Playwright (giao diện tiếp tục thử bằng trình duyệt thật).

Đối chiếu với kế hoạch (mục 5, dòng 8):

| Hạng mục | Test |
|---|---|
| CRUD, rollback | `test_app.py`, `test_database.py` (có sẵn) |
| Excel | `test_app.py` (nhập/xuất, đối chiếu ô trên sheet), `test_golden.py` |
| Backup/restore | `test_backup.py` (45 test, có tranh chấp đồng thời) |
| Migration | `test_schema.py`, `test_migrate_sqlite.py`, `test_desktop.py` (nâng cấp) |
| Mất kết nối / khởi động lại | **mới** `test_resilience.py`: tắt dịch vụ trong lúc app chạy rồi bật lại; tắt kiểu mất điện (`pg_ctl -m immediate`) rồi bật; khởi động lại giữa hai request; mất điện giữa lúc nhập Excel (dữ liệu cũ còn nguyên, bản sao lưu trước khi nhập đọc được) |
| Khởi động khi DB tắt | **mới** `test_resilience.py`: app mở khi PostgreSQL tắt → 503 + `server_unreachable`, bật PostgreSQL → dùng được ngay, không phải mở lại app |
| Golden snapshot | `test_golden.py` (có sẵn) |
| Nhiều thao tác cùng lúc | **mới** qua máy chủ HTTP thật (`launcher.Server`, nhiều luồng, Barrier): 8×25 giao dịch song song đủ dòng và đủ tổng tiền; 8 lần lưu cùng một ngày điếm tiền không lẫn số tờ giữa các lần; 8 lần lưu cùng mã nhân viên chỉ ra 1 dòng; đọc tổng quan trong lúc ghi |
| Luồng người dùng | **mới** database trống → tự tạo bảng → nhập Excel (file gốc nếu có) → thêm giao dịch → tổng quan → xuất Excel → sao lưu → xóa → khôi phục → giao dịch trở lại |
| Không bao giờ chạm DB thật | **mới** `tests/pg_cluster.py` tách môi trường ngay khi import: `APPDATA`, `XDG_CONFIG_HOME`, `QLCT_BACKUP_DIR` trỏ vào thư mục tạm; `PGPASSFILE` trỏ tới file rỗng; bỏ mọi biến libpq (`PGHOST`, `PGPORT`, `PGPASSWORD`...) và `QLCT_*` của máy (trừ `QLCT_PG_BINDIR`); cluster tạm không bao giờ dùng cổng 5432. `test_isolation.py` kiểm tra các điều này |

Khác kế hoạch: thay vì một DB `quan_ly_chuyen_tien_test` trên PostgreSQL thật của máy, test chạy cluster PostgreSQL tạm riêng (initdb trong thư mục tạm, cổng ngẫu nhiên khác 5432), mỗi test một database riêng. Cách này cách ly mạnh hơn: không cần mật khẩu superuser của máy và không thể nhầm sang database thật.

Sửa lỗi test: `test_backup.py` tách đường dẫn bằng `"/"` (sai trên Windows) → `Path(...).parent`.

### Kết quả kiểm thử
- Có file Excel mẫu: 180 test OK. Không có file: 180 test OK (14 skip).
- Sau khi chạy: không còn tiến trình PostgreSQL tạm, không còn thư mục tạm, không có file nào trong thư mục cấu hình thật.

### Chưa làm / giới hạn
- Chưa có test JavaScript tự động (người dùng không muốn thêm Playwright); giao diện thử bằng trình duyệt thật.
- Chưa chạy bộ test trên Windows (Phase 9). Test tắt tín hiệu `SIGTERM` tự bỏ qua trên Windows.
- Còn 1 `ResourceWarning` có từ trước (file chưa đóng bên trong openpyxl/ElementTree khi đọc file Excel mẫu); không ảnh hưởng dữ liệu.

### 15.1 Sửa theo review Codex (2026-12-13)
Chi tiết: `docs/reviews/PHASE8_REVIEW.md` mục 4. Chỉ đổi test, không đổi code app.
- `tests/pg_cluster.py`: `is_running()` (`pg_ctl status`). `test_resilience.ensure_running()` không nuốt lỗi khi bật lại cluster nữa (+3 test).
- `test_power_loss_during_import_keeps_old_data` dùng importer thật với file `.xlsx` nhỏ; mất điện sau khi đã ghi thật. Đã thử đột biến (commit sớm → test FAIL). +1 test đối chứng.
- `test_config.py` import `pg_cluster`; `test_isolation.py` bắt buộc mọi file test import phần cách ly (+1 test).
- Kết quả: có file Excel mẫu 185 test OK; không có file 185 OK (14 skip). Không còn tiến trình PostgreSQL tạm; thư mục tạm của test được xóa hết (đã dọn 19 thư mục rỗng còn sót từ các lần chạy máy chủ thử giao diện bị dừng bằng tín hiệu, không phải từ bộ test).

## 16. Phase 9: đóng gói và phát hành Windows (2026-12-13)
Giới hạn: PyInstaller phải build trên Windows, Claude Code không được commit/push → **chưa có lần build Windows nào**. Những gì kiểm được trên Linux đã kiểm (dưới đây); phần còn lại chạy ở lần GitHub Actions đầu tiên và trên máy Windows 11 của người dùng.

| File | Thay đổi |
|---|---|
| `QuanLyChuyenTien.spec` (mới) | Thiết lập PyInstaller dùng chung cho `build_exe.bat` và GitHub Actions: onefile, không console, kèm `app/static`, `app/migrations`; hidden import `sqlalchemy.dialects.postgresql.psycopg` |
| `launcher.py` | `--self-test [FILE]`: kiểm tra bản đóng gói (file giao diện; nạp migration Alembic; dialect `postgresql+psycopg` + psycopg bản binary, libpq ≥ 17; openpyxl; pywebview, trên Windows thêm pythonnet + `webview.platforms.winforms`). Không kết nối database, không mở cửa sổ; mã thoát 0 = đạt. `main()` trả mã thoát |
| `build_exe.bat` | Dùng file `.spec`; build xong tự chạy `--self-test`, không đạt → BUILD FAILED; ghim `pyinstaller>=6.10,<7`; không `pause` khi có biến `CI` |
| `.github/workflows/windows-build.yml` (mới) | `windows-2025` (có PostgreSQL 17.12, biến `PGBIN`): cài thư viện → chạy toàn bộ test (cluster tạm) → build → `--self-test` → gom `.exe`, `setup_database.ps1`, 3 tài liệu, `SHA256SUMS.txt` → artifact. Tag `v*` → bản phát hành **nháp** (người dùng tự Publish). Quyền mặc định `contents: read`; chỉ job phát hành có `contents: write` |
| `docs/HUONG_DAN_CAI_DAT.md` (mới) | Cho người dùng: tải, kiểm SHA256, cài PostgreSQL, chạy `setup_database.ps1`, mở phần mềm, cập nhật, sao lưu, nhật ký |
| `docs/KIEM_THU_WINDOWS.md` (mới) | Danh sách kiểm thử trên Windows 11 (cài đặt, dữ liệu, sao lưu/khôi phục, sự cố dịch vụ, WebView2, an toàn) |
| `README.md` | Mục chuyển dữ liệu từ SQLite (trước đây thiếu); mục Đóng gói viết lại (trước ghi "tick Add python to PATH" trong khi script dùng `py` launcher); cấu trúc thư mục |
| `tests/test_desktop.py` | +4 test `SelfTestTests` |

### Đã kiểm chứng (Linux)
- Build thật bằng PyInstaller 6.22.3 (venv riêng ở thư mục tạm, từ bản sao sạch của mã nguồn): `--self-test` của file đóng gói ĐẠT cả 5 mục.
- Thử đột biến: build bỏ `psycopg_binary` → `--self-test` KHÔNG ĐẠT, mã thoát 1 ("psycopg đang dùng bản python"). Tức là CI sẽ chặn bản build thiếu thư viện.
- Ban đầu spec có `collect_submodules("psycopg_binary")`: PyInstaller báo không thu được gì (module này phải import sau psycopg) → bỏ; hook có sẵn đã thu đủ (self-test xác nhận).
- Workflow parse được bằng PyYAML. `.gitattributes` đổi `.bat`/`.ps1` sang CRLF khi checkout trên Windows (cmd có lỗi `goto` với file chỉ có LF).
- Bộ test: có file Excel mẫu 189 OK; không có 189 OK (14 skip). Không còn tiến trình/thư mục tạm.
- Phiên bản PostgreSQL của image `windows-2025` (17.12, `PGBIN`) lấy từ README chính thức của actions/runner-images, chưa chạy thử.
- Sự cố khi làm: chạy thử `launcher.py --self-test` lần đầu đã ghi nhật ký vào thư mục cấu hình thật `~/.config/QuanLyChuyenTien` (trước đó chưa có) → đã xóa thư mục do chính lần chạy đó tạo; các lần sau chạy với `XDG_CONFIG_HOME` tạm.

### Chưa làm / cần người dùng
- **Commit + push** (Claude Code không tự làm), rồi chạy workflow (Actions → Run workflow). Lần chạy đầu sẽ cho biết bộ test có qua trên Windows không — đây là lần đầu toàn bộ test chạy trên Windows (`_publish_no_clobber` nhánh `os.rename`, `CREATE_NO_WINDOW`, `ServiceCheckTests` gặp dịch vụ PostgreSQL thật của image ở trạng thái Disabled...). Có thể cần sửa.
- Test đối chiếu file Excel / golden snapshot không chạy trên CI (file mẫu và `data/` không có trong git — `data/` chứa dữ liệu thật, cố ý không commit).
- File `.exe` chưa ký số → Windows SmartScreen cảnh báo; hướng dẫn dùng SHA256 + "Run anyway". Ký số cần chứng chỉ (người dùng quyết định).
- Kiểm thử trên Windows 11: `docs/KIEM_THU_WINDOWS.md`.

### 16.1 Sửa theo review Codex (2026-12-13)
Chi tiết: `docs/reviews/PHASE9_REVIEW.md` mục 4.
- CI không còn bỏ qua được test cần PostgreSQL: `QLCT_REQUIRE_PG=1` → thiếu PostgreSQL là lỗi. Workflow kiểm tra đủ 4 công cụ PostgreSQL.
- `launcher.py`: bỏ `find_free_port` (thử cổng rồi mới bind). `Server.first_free()` bind thẳng từng cổng. `LocalWSGIServer` giữ cổng độc quyền trên Windows (`SO_EXCLUSIVEADDRUSE`, tắt `SO_REUSEADDR`). Lỗi cổng bận là `PortBusy`, không còn bị werkzeug biến thành `sys.exit(1)` (trước đây lần mở thứ hai có thể tự thoát im lặng).
- `tests/pg_cluster.py`: `remove_tree()` thử lại và cảnh báo khi không xóa được thư mục tạm (trước đó lỗi bị nuốt, từng để lại thư mục rỗng).
- Kết quả: 195 test OK (15 skip khi không có file Excel mẫu; 1 skip khi có).

### 16.2 Lần chạy GitHub Actions đầu tiên (2026-12-13)
- Codex review lại: không còn lỗi. Người dùng cho commit + push (giữ nguyên số liệu, repo công khai tạm thời). Đẩy nhánh `postgresql-desktop` (không commit thẳng lên `main`); workflow thêm trigger `push` mọi nhánh vì nút "Run workflow" chỉ có khi workflow nằm trên nhánh mặc định.
- Lần chạy 1 (run 49120086183): **test lỗi trên Windows, bước build bị chặn đúng như thiết kế**. 9 module lỗi ở `setUpModule`: `initdb: could not open file ...\qlct-pg-...\pw for reading: Permission denied`. Nguyên nhân: Python 3.13+ trên Windows, `tempfile.mkdtemp` gắn ACL chỉ cho SYSTEM/Administrators/chủ sở hữu (CVE-2024-4030); `initdb`/`postgres` chạy dưới tài khoản quản trị tự hạ xuống token bị giới hạn (Administrators "deny-only") nên bị chặn. Lỗi của bộ test, không phải của phần mềm (phần mềm không chạy `initdb`). Sửa: `pg_cluster.cluster_root()` trên Windows tạo thư mục thường (kế thừa quyền của TEMP).
- Tìm ra nguyên nhân các thư mục `/tmp/qlct-pg-*` rỗng bị bỏ lại (19 ở Phase 8, 9 ở mục 16.1, thêm 9 lúc 20:58): `TempCluster.start()` lỗi giữa chừng (ví dụ sandbox của reviewer chặn mở cổng — đúng 9 module dùng cluster) thì không dọn, vì `atexit` chỉ đăng ký khi bật thành công. Ghi chú cũ cho rằng do máy chủ thử giao diện là **sai**. Sửa: `start()` lỗi thì gọi `stop()` (xóa thư mục) rồi mới báo lỗi. +1 test; thử đột biến (bỏ bước dọn) → test FAIL.
- Lần chạy 2 (run 49120468443): `initdb` đã chạy được; lỗi tiếp ở `pg_ctl start`: `could not create lock file "''/.s.PGSQL...lock"`. Tham số `-c unix_socket_directories=''`: trên Linux shell bỏ cặp nháy đơn, trên Windows `pg_ctl` chạy qua `cmd` giữ nguyên `''`. Sửa: viết `unix_socket_directories=` (rỗng, không nháy); trên Linux đã kiểm: giá trị rỗng, không tạo file socket.
- Lần chạy 3 (run 49120743884): không test nào lỗi; bị **hủy** sau 40 phút vì treo ở `pg_ctl start`. Trên Windows, `postgres` do `pg_ctl` bật lên kế thừa handle stdout/stderr; bộ test đọc output qua pipe (`capture_output=True`) nên chờ pipe đóng mãi. Sửa: `TempCluster._run` ghi output ra file tạm (không pipe), mọi lệnh `initdb`/`pg_ctl` có `timeout` 180 giây; bước test trong workflow giới hạn 20 phút. Các lệnh con của phần mềm (`sc query`, `pg_dump`, `pg_restore`) không bật tiến trình nền nên không bị ảnh hưởng.
- Lần chạy 4 (run 49125183835): **cả 196 test chạy trên Windows**, 178 đạt, 17 bỏ qua đúng dự kiến (16 cần file Excel mẫu / `data/` không có trong git, 1 SIGTERM chỉ POSIX), **1 lỗi**: `tearDownModule (test_desktop)` không xóa được `app.log` vì test `main --self-test` gọi `setup_logging` thật và handler còn mở (Windows không xóa file đang mở). Lỗi của test, không phải phần mềm. Sửa: test đóng các handler nó tạo. Đã đạt trên Windows: `test_windows_server_holds_port_exclusively`, `_publish_no_clobber` (nhánh Windows), kiểm tra dịch vụ `sc query`, mất kết nối / khởi động lại PostgreSQL, nhiều request song song, sao lưu / khôi phục bằng `pg_dump`/`pg_restore` thật.
- Lần chạy 5–7: **cả 196–197 test đạt trên Windows, build `.exe` thành công**; bước `--self-test` của `.exe` không kết thúc. Thêm chẩn đoán (chờ tối đa 180 giây, in file kết quả, `app.log`, tiến trình còn sống; `faulthandler` ghi ngăn xếp sau 60 giây). Kết quả: self-test ĐẠT 5/5 và ghi xong file kết quả, rồi đứng. `sys.stdout`/`sys.stderr` lúc đầu là `None` (bản không console), sau khi import pywebview thành `open(os.devnull, "w")` mã hóa **cp1252** (`webview/http.py` làm vậy trong bản đóng gói Windows). `print` chữ tiếng Việt → `UnicodeEncodeError` không bắt → bản `.exe` không console hiện hộp thoại lỗi và chờ người bấm (ngăn xếp: "no Python frame").
  - Ảnh hưởng cả phần mềm thật: mọi chỗ ghi tiếng Việt ra stdout/stderr (ví dụ `logging` in lỗi xoay vòng `app.log` khi mở 2 lần) sẽ gây lỗi.
  - Sửa: `launcher.ensure_std_streams()` chạy đầu `main()`: luồng `None` → `nul` mã hóa UTF-8, pywebview giữ nguyên. +3 test (tái hiện lỗi với luồng cp1252; luồng UTF-8 được giữ qua đoạn code của pywebview; luồng có sẵn không bị đổi).
  - Lỗi do chính Claude Code gây ra trong lúc chẩn đoán (commit `69c552d`): đồng hồ `faulthandler` không bị hủy sau self-test, sẽ dừng bộ test Windows (~4 phút) ở giây 60. Phát hiện trước khi chạy trên Windows, đã hủy run đó; sửa + test (thử đột biến: bỏ hủy → tiến trình test bị dừng).
- Lần chạy 8 (run 49132583968, commit `93f8d73`): **đạt toàn bộ**. 200 test trên Windows OK (17 bỏ qua đúng dự kiến), build, `--self-test` của `.exe` ĐẠT 5/5, gom file + `SHA256SUMS.txt`, artifact `QuanLyChuyenTien-windows` (hết hạn 2027-03-13). Đã tải artifact về kiểm: SHA256 cả 5 file khớp; `QuanLyChuyenTien.exe` là PE32+ GUI x86-64 (~24 MB); `setup_database.ps1` CRLF + BOM UTF-8 (đúng cho Windows PowerShell 5).
- Chưa kiểm (cần máy Windows 11 có màn hình): mở cửa sổ WebView2 thật, hộp thoại lưu file khi Xuất Excel, dịch vụ PostgreSQL thật, `setup_database.ps1` — theo `docs/KIEM_THU_WINDOWS.md`.

## 17. PostgreSQL tích hợp + bản phát hành (2026-12-14)

Người dùng quyết định: app nội bộ, không cần PostgreSQL cài riêng, làm **giống các repo trước** (KPI, Chấm công: Tauri +
`postgresql_embedded`, PostgreSQL đi kèm bản cài, app tự bật/tắt) và **phát hành luôn**. Thay cho ràng buộc cũ "PostgreSQL
là dịch vụ cài riêng, app không bao giờ bật/tắt" (ràng buộc đó vẫn giữ cho chế độ cài riêng).

- `app/embedded_pg.py`: chế độ mặc định khi `config.ini` không có `[database]` và không có `QLCT_DB_*`.
  - Lần đầu: `initdb` (scram-sha-256, UTF8, builtin C.UTF-8) vào `pgdata.tmp-*` rồi đổi tên thành `pgdata`; mật khẩu
    ngẫu nhiên (superuser + `qlct_app` không phải superuser) chỉ nằm trong `pgpass.conf` (0600 trên Linux) của thư mục
    dữ liệu; `PGPASSFILE` của tiến trình trỏ vào đó. Có `pgdata` mà thiếu `pgpass.conf`: báo lỗi, KHÔNG tạo lại.
  - Cổng riêng (khác 5432), lưu trong `pgdata/qlct.conf` (include từ postgresql.conf); bị chiếm thì đổi cổng.
    `listen_addresses = '127.0.0.1'`, log xoay vòng 7 ngày trong `pgdata/log`.
  - `server.lock` (msvcrt / flock): một cửa sổ phần mềm; mở lần hai thì báo và thoát. Bị tắt ngang mà server còn chạy:
    lần sau dùng tiếp (đọc cổng từ `postmaster.pid`).
  - Đóng phần mềm: `Server.stop()` (chờ thao tác dài, dispose engine) rồi `pg_ctl stop -m fast`.
  - `python -m app.backup` / `app.migrate_sqlite`: tự bật/tắt server trong lúc chạy lệnh (phần mềm phải đang đóng).
- Đóng gói: PyInstaller dạng thư mục (bản một file phải giải nén mỗi lần mở) + `scripts/bundle_postgres.ps1` chép
  PostgreSQL 17 của máy build (bin cần thiết + DLL, lib/*.dll, share trừ locale, VC++ runtime, COPYRIGHT) vào `pgsql\`.
  CI: `--self-test` thử trọn vòng đời PostgreSQL đi kèm (tạo, bật, tạo bảng, `pg_dump`, tắt) trong thư mục tạm với
  PostgreSQL của máy build bị bỏ khỏi PATH, và kiểm không còn tiến trình nào từ thư mục phát hành. Tag `v<phiên bản>`
  (phải trùng `app/__init__.py`) → GitHub Release (zip + SHA256SUMS.txt), không còn bản nháp.
- Test mới `tests/test_embedded.py` (18): lần đầu, giữ dữ liệu + mật khẩu qua khởi động lại, cửa sổ thứ hai, phần mềm
  bị tắt ngang, cổng bị chiếm, thiếu pgpass không tạo lại (so từng file), initdb lỗi giữa chừng không để lại gì, lỗi sau
  khi bật thì tắt + nhả khóa, chọn chế độ, trang hướng dẫn, `launcher.main` bật/tắt thật, cửa sổ thứ hai qua
  `main`, self-test, CLI sao lưu. Thử đột biến: bỏ khóa → 2 test hỏng; bỏ `pg.stop()` khi đóng → test `main` hỏng.
  Các test cũ của chế độ cài riêng ghim `use_embedded=False`. Linux: 218 test OK (15 bỏ qua như cũ).
- Bản đóng gói thử trên Linux (`pgsql/bin` trỏ tới PostgreSQL 18 của máy): self-test 6/6 ĐẠT; bỏ `pgsql` → KHÔNG ĐẠT.
- Lỗi do chính Claude Code gây ra khi thử đột biến: một PostgreSQL tạm còn chạy sau test hỏng (đã tắt bằng PID).
  Sửa: test luôn `pg_ctl stop -m immediate` thư mục của nó trước khi xóa; thử lại đột biến không còn sót.
- CI run 49139818806 (commit `c760aee`): 12 test PostgreSQL tích hợp lỗi trên Windows: `initdb ... could not open file
  ...pw-*.tmp: Permission denied`. Thư mục dữ liệu của test nằm trong SANDBOX (mkdtemp → ACL chỉ-chủ-sở-hữu trên
  Python 3.13, cùng nguyên nhân CI run 1). Lỗi của test, không phải của phần mềm (`%LOCALAPPDATA%` có quyền thường;
  self-test tạo thư mục thường). Sửa: test dùng `pg_cluster.cluster_root()`.
- CI run 49140625311 (commit `f1fb202`): 218 test Windows OK, build + chép PostgreSQL 17.12 (78,7 MB) OK; self-test
  `.exe` LỖI: `password authentication failed for user "postgres"`. Nguyên nhân: image Windows của GitHub đặt
  `PGPASSWORD`; libpq ưu tiên biến này hơn passfile. Test không thấy vì pg_cluster xóa biến `PG*`. **Lỗi thật của
  phần mềm** (máy người dùng có thể có biến này). Sửa: `_ensure_database` đưa thẳng mật khẩu superuser;
  `embedded_pg.use_env` bỏ `PGPASSWORD` khỏi tiến trình (trả lại sau với CLI). Test mới tái hiện (lỗi trước khi sửa);
  thử đột biến: bỏ dòng xóa `PGPASSWORD` → test hỏng. Linux: 219 OK.
- CI run 49141734975 (commit `9368e62`): **đạt toàn bộ**. 219 test Windows OK (17 bỏ qua đúng dự kiến); self-test 6/6
  ĐẠT kể cả PostgreSQL tích hợp (PATH không có PostgreSQL của máy build); không còn tiến trình sót. Zip 56 MB; đã tải
  về kiểm SHA256 và nội dung (exe, pgsql/bin initdb/pg_ctl/postgres/pg_dump/pg_restore, VC++ runtime, lib/plpgsql.dll,
  share/postgres.bki, COPYRIGHT).
- **Phát hành v1.0.0** (tag trên commit `9368e62`, run 49142743795: build + release đều đạt):
  https://github.com/NgAnhKhoa216/MasterCard-Control/releases/tag/v1.0.0 — không phải nháp. Đã tải lại từ Releases,
  SHA256 khớp `SHA256SUMS.txt`.
- Chưa kiểm (cần Windows 11 có màn hình): `docs/KIEM_THU_WINDOWS.md`. Phần PostgreSQL tích hợp chưa qua Codex review.

