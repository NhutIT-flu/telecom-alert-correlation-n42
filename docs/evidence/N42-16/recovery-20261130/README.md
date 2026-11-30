# N42-16: bằng chứng lỗi DDL và khôi phục

Run thành công mới nhất: 30/11/2026 09:31:19..09:31:33 UTC (16:31 giờ Việt Nam).
Code nền thực: `447fe94d95339bef2e7c69f387057ea7c55f3fe1`; thay đổi tên bảng và script chuyển đổi là working tree chưa commit.
Không ghi SHA nền thành commit chứa bản sửa. `result.json` ghi working tree, SHA-256 DDL và runner thực sự đã chạy.

## Tệp bằng chứng

- [result.json](result.json): PASS, timestamp, image digest, phiên bản DB và hash nguồn.
- [transcript.txt](transcript.txt): lệnh, SQL, stdout/stderr, exit code và EXPLAIN thực tế; bản lưu bỏ khoảng trắng cuối dòng để tránh lỗi định dạng Git, không thay nội dung kết quả.
- [quality.txt](quality.txt): stdout/stderr và exit code của Flake8, Black và security scan.
- SQL gây lỗi đã nằm trong transcript và được runner sinh lại khi chạy; không lưu thêm bản sao SQL hoặc báo cáo XML trùng thông tin trong hồ sơ commit.

## Ca N42-16-DDL-RECOVERY-01

Truy vết FR-06/AC-07, bổ sung review TL; BE2 thực thi, QA/TL review evidence. Không tự renumber TC-DB chính thức.

Điều kiện: Docker chạy, image TimescaleDB pinned như Compose, không dùng dữ liệu production. Runner tự tạo container tên ngẫu nhiên `n42-16-recovery-*`, network none, không publish port, PGDATA tmpfs. Trust auth chỉ trong container cô lập, không mở server dùng chung. Readiness dùng TCP để tránh PostgreSQL tạm của entrypoint.

Input: DDL hiện hành `docker/init-db.sql`; chèn `CREATE UNIQUE INDEX n42_fault_unique_id ON events (id);` ngay trước tạo alerts. Không sửa DDL gốc và không bọc toàn script trong transaction vì có CREATE DATABASE.

Expected và actual (PASS):

1. psql `-X -v ON_ERROR_STOP=1` áp bản lỗi thoát **3**, báo unique index thiếu partition column `event_timestamp`.
2. Bước trước lỗi đã commit: `events` tồn tại, `alerts` và `alert_events` chưa tồn tại (`t|t|t`). Đây là lỗi giữa bootstrap thực, không phải chỉ một câu SQL lỗi sau khi schema đã hoàn chỉnh.
3. Khôi phục: kết nối psql mới, áp lại nguyên bản DDL gốc vào chính DB dở dang. Exit **0**. Kiểm tra ba bảng, hypertable, PK `(id, event_timestamp)`, tám index tường minh; index gây lỗi không tồn tại; compression=false và zero jobs của events.
4. Áp lại DDL gốc lần nữa exit **0**; public schema dump trước/sau giống nhau sau khi bỏ token ngẫu nhiên `\restrict`/`\unrestrict` của pg_dump. Không thay schema hoặc thêm policy.
5. Ghi synthetic event; ca trùng PK bị từ chối SQLSTATE **23505**, severity=8 bị từ chối **23514**, source_ip=NULL bị từ chối **23502**. Kết nối mới tiếp tục ghi/đọc bình thường sau các lỗi.
6. Cùng id ở hai ngày: truy vấn id trả **2**, cặp locator đúng trả **1**, sai timestamp trả **0**. EXPLAIN ANALYZE BUFFERS được ghi nguyên văn; planner trên fixture nhỏ có thể chọn time index thay PK, không ép enable_seqscan hoặc tuyên bố đo hiệu năng AC-03.
7. Chuyển đổi tên: tạo một alert và hai liên kết, dựng ba tên cũ trên chính fixture riêng, rồi áp `docker/rename-n42-16-tables.sql`. Ba bảng sau đổi có cùng OID như trước, số dòng **2 events / 1 alert / 2 liên kết**, hypertable `events` tồn tại và FK vẫn trỏ `alerts` với CASCADE.
8. Áp script rename lần hai không đổi public schema. Tạm đổi tên bảng nối để mô phỏng mixed schema: script từ chối bằng exit **3**, dữ liệu hai liên kết còn nguyên. Khôi phục tên trong fixture, kiểm tra xóa alert cascade liên kết nhưng giữ event rồi rollback; bootstrap mới sau rename không đổi schema.

Môi trường thực: PostgreSQL **16.15**, TimescaleDB **2.31.0**, image digest trong result.json. Không đụng container/volume n42-db; runner dọn container lab của chính nó bằng tên đã tạo và volume riêng sau run, log dọn nằm cuối transcript.

Giới hạn: reapply chỉ chứng minh phục hồi bootstrap với lỗi được tiêm nêu trên, không tự sửa schema có cột/constraint sai sẵn, không phải migration rollback/backup restore production. Khi entrypoint lỗi trên volume dở dang, chỉ restart container không đảm bảo chạy lại init scripts: cần chủ động áp lại script như ca này. Không chạy `docker compose down -v` trên stack dùng chung.

## Chạy lại

```powershell
python tools/verify_n42_16_recovery.py --output reports/n42-16-recovery
$env:N42_RUN_DDL_RECOVERY='1'
python -m pytest tests/test_database_schema.py tests/test_database_recovery.py -v -p no:cacheprovider
Remove-Item Env:N42_RUN_DDL_RECOVERY
```

Mặc định test Docker skip nếu không bật cờ; 12 test cũ chỉ là static/SQLite. Lần kiểm tra có cờ, gồm nâng cấp tên bảng, đạt **13 passed**, không có skip. Tên cột/index/constraint giữ nguyên; không áp đổi tên lên n42-db dùng chung. Approval merge do TL quyết định; evidence này không đổi Jira Done.
