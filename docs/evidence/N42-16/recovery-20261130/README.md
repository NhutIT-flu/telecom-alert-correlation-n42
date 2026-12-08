# N42-16: bằng chứng lỗi DDL và khôi phục

> Bằng chứng lịch sử của schema N42-16. Lệnh chạy và đường dẫn dưới đây là bản chụp của lần thử năm 2026. Các script SQL N42-16 đã được gỡ khỏi cây mã hiện hành.

Run thành công mới nhất: 30/11/2026 09:53:12..09:53:27 UTC (16:53 giờ Việt Nam).
Code nền thực: `51660d4119f735eb06d8953c8446247bdd6517aa`; sửa toàn vẹn dữ liệu và script nâng cấp là working tree chưa commit.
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
9. **N42-16-DB-INTEGRITY-01**, trên bootstrap mới và sau upgrade: ghi log synthetic thiếu PRI, đọc lại **NULL/NULL**, raw_payload nguyên trạng (`t|t|t`). Chấp nhận một trường NULL và biên 0/23, 0/7; các giá trị -1/24 của facility, -1/8 của severity bị từ chối **23514**, cả khi trường còn lại NULL. Mỗi insert thành công này rollback để không thay counters fixture chính.
10. **N42-16-DB-INTEGRITY-02**, trên bootstrap mới và sau upgrade: cùng ID khác thời điểm có hai liên kết đúng; ID không tồn tại hoặc ID đúng nhưng timestamp sai bị từ chối **23503**. Xóa/cập nhật bản tin đang được tham chiếu bị từ chối **23503**. FK đã validate (`convalidated=t`), `ON DELETE RESTRICT`; cascade từ alerts vẫn giữ nguyên như bước 8.
11. Fixture upgrade thực sự khôi phục constraint cũ: bỏ FK bản tin, đặt lại facility/severity NOT NULL trước khi dựng tên cũ. Sau rename, tiêm một liên kết mồ côi. `fix-n42-16-integrity.sql` thất bại **23503**, public schema dump trước/sau giống nhau và cả **3** liên kết còn nguyên. Chỉ xóa liên kết lỗi do runner vừa tiêm trong fixture; áp lại migration thành công, giữ OID và **2 events / 1 alert / 2 liên kết**. Chạy lại migration không đổi schema. Không có logic tự xóa bằng chứng trong migration.

Môi trường thực: PostgreSQL **16.15**, TimescaleDB **2.31.0**, image digest trong result.json. Không đụng container/volume n42-db; runner dọn container lab của chính nó bằng tên đã tạo và volume riêng sau run, log dọn nằm cuối transcript.

Giới hạn: reapply chỉ chứng minh phục hồi bootstrap với lỗi được tiêm nêu trên, không tự sửa schema có cột/constraint sai sẵn. Script integrity chỉ nâng cấp hai ràng buộc được nêu, có kiểm thử rollback khi lỗi; đây không phải backup restore production. Khi entrypoint lỗi trên volume dở dang, chỉ restart container không đảm bảo chạy lại init scripts: cần chủ động áp lại script như ca này. Không chạy `docker compose down -v` trên stack dùng chung.

Tại thời điểm kiểm chứng N42-16, quy trình cũ yêu cầu dừng writer, sao lưu, đổi tên bảng rồi sửa toàn vẹn. Database lab Storage v2 hiện được tạo mới bằng bootstrap.

## Lệnh chạy lịch sử (không áp dụng cho Storage v2)

```powershell
python tools/verify_n42_16_recovery.py --output reports/n42-16-recovery
$env:N42_RUN_DDL_RECOVERY='1'
python -m pytest tests/test_database_schema.py tests/test_database_recovery.py -v -p no:cacheprovider
Remove-Item Env:N42_RUN_DDL_RECOVERY
```

Lần chạy có bật cờ Docker đạt **19 passed**, không skip; flake8, Black và check_sensitive đều exit 0, chi tiết trong quality.txt. Mặc định test Docker skip nếu không bật cờ; test static/SQLite không thay thế test DB thực. Không áp migration lên n42-db dùng chung. Approval merge do TL quyết định; evidence này không đổi Jira Done.

Phạm vi kiểm thử thiếu PRI là lưu SQL vào DB. Model/parser N42-15 hiện vẫn yêu cầu facility/severity dạng int; không tuyên bố đã hỗ trợ nullable trong ingest/parser/store. Contract xuyên module cần owner chốt ở ticket tương ứng.
