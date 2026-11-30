# N42-16 - Thiết kế Schema TimescaleDB, Index và Đề xuất Chính sách Retention / Compression

- **Phiên bản:** 1.0, Ngày 12/11/2026.
- **Trạng thái:** DRAFT / PROPOSED FOR REVIEW (Chờ Team Leader và QA Lead phê duyệt).
- **Kỹ sư phụ trách:** Phạm Tấn Thành (Backend Engineer 2 - BE2).
- **Thẻ Jira:** [N42-16](https://nhutp2945-1793259952237.atlassian.net/browse/N42-16).
- **Truy vết yêu cầu:** FR-06 (Lưu trữ và lập chỉ mục chuỗi thời gian), AC-07 (Khởi tạo database tự động qua Docker Compose), TC-DB-001..004 (Đặc tả kiểm thử CSDL).
- **Bổ sung review 30/11/2026:** ca cục bộ N42-16-DDL-RECOVERY-01; thiết kế và evidence tại mục 5.3. Không thay đổi DDL/schema đã review.
- **Tài liệu căn cứ:** [TDD](TECHNICAL_DESIGN_DOCUMENT.md), [Thiết kế dữ liệu và API](DATA_AND_API_DESIGN.md), [Kiến trúc hệ thống](ARCHITECTURE_DESIGN.md), [Quyết định kỹ thuật](DECISIONS.md) (D-02, D-05).

---

## 1. Phạm vi kỹ thuật

Thiết kế kiến trúc cơ sở dữ liệu chuỗi thời gian (Time-Series Database) cho Hệ thống thu thập và phân tích cảnh báo mạng viễn thông N4.2:
1. Định nghĩa lược đồ bảng dữ liệu sự kiện chuẩn hóa `events` có các trường của model Pydantic v2 `AlertEvent`; khác biệt nullable theo review được ghi ở mục 5.4, không suy ra parser đã hỗ trợ hợp đồng mới.
2. Thiết lập Hypertable TimescaleDB với khóa phân vùng thời gian `event_timestamp` và chu kỳ phân đoạn chunk 1 ngày (`INTERVAL '1 day'`) theo Quyết định D-02.
3. Thiết kế hệ thống chỉ mục B-tree đa chiều tối ưu hóa cho các truy vấn thời gian thực và tổng hợp thống kê.
4. Thiết kế lược đồ bảng sự cố gốc `alerts` và bảng quan hệ liên kết `alert_events` phục vụ Module tương quan M6.
5. Soạn thảo đề xuất định lượng về chính sách Nén dữ liệu (Native Compression) và chính sách Lưu trữ (Retention Policy) phù hợp với tải trọng 1.000 msg/s.

---

## 2. Chi tiết Lược đồ CSDL (DDL Specification)

Toàn bộ kịch bản DDL được đóng gói trong tệp [`docker/init-db.sql`](../docker/init-db.sql):

### 2.1. Bảng `events` (Hypertable)
- Lưu trữ toàn bộ các bản tin cảnh báo viễn thông sau khi chuẩn hóa bởi Module M2.
- **Quy tắc TimescaleDB:** Khóa chính bắt buộc phải là khóa composite chứa cột phân vùng thời gian `(id, event_timestamp)`.

| Cột | Kiểu dữ liệu | Ràng buộc | Ý nghĩa nghiệp vụ |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `NOT NULL` | Định danh sự kiện duy nhất |
| `event_timestamp` | `TIMESTAMPTZ` | `NOT NULL` | Thời điểm xảy ra sự kiện (Khóa phân vùng TimescaleDB, chuẩn UTC) |
| `received_at` | `TIMESTAMPTZ` | `NOT NULL` | Thời điểm hệ thống tiếp nhận bản tin |
| `timestamp_inferred` | `BOOLEAN` | `DEFAULT TRUE` | Đánh dấu thời gian có được suy diễn (RFC 3164) hay không |
| `source_ip` | `VARCHAR(45)` | `NOT NULL` | Địa chỉ IP nguồn (hỗ trợ cả IPv4 và IPv6) |
| `hostname` | `VARCHAR(255)` | `NOT NULL` | Tên thiết bị mạng phát sinh cảnh báo |
| `facility` | `SMALLINT` | `NULL`, `CHECK (0..23)` | Thiếu PRI: giữ NULL, không tự gán mã dịch vụ |
| `severity` | `SMALLINT` | `NULL`, `CHECK (0..7)` | Chưa xác định: giữ NULL; giá trị đã biết trong miền 0–7 |
| `vendor` | `VARCHAR(30)` | `NOT NULL` | Hãng thiết bị (cisco, huawei, fortinet, linux, unknown) |
| `program` | `VARCHAR(100)` | `NULL` | Tên tiến trình/tiện ích phát sinh log |
| `mnemonic` | `VARCHAR(100)` | `NULL` | Mã định danh cảnh báo của hãng |
| `category` | `VARCHAR(50)` | `DEFAULT 'unknown'` | Phân loại nghiệp vụ (chờ mapping M5) |
| `message` | `TEXT` | `NOT NULL` | Nội dung thông điệp cảnh báo đã bóc tách |
| `raw_payload` | `TEXT` | `NOT NULL` | Bản tin syslog thô ban đầu |
| `parse_status` | `VARCHAR(20)` | `DEFAULT 'parsed'` | Trạng thái bóc tách (`parsed` hoặc `fallback`) |
| `parse_error` | `VARCHAR(50)` | `NULL` | Mã lỗi nếu rơi vào trường hợp fallback |
| `schema_version` | `VARCHAR(10)` | `DEFAULT '1.0'` | Phiên bản cấu trúc schema |

#### 2.1.1. Luận chứng Kỹ thuật về Khóa chính và Bộ định vị bản ghi (Record Locator Strategy)
Để giải quyết dứt điểm phản biện review về việc sử dụng `(id, event_timestamp)` thay vì `id + received_at`:

1. **Ràng buộc bất biến của kiến trúc TimescaleDB (Invariance Rule):**
   - Theo Quyết định **D-02**, bảng `events` bắt buộc phải là một Hypertable phân vùng theo thời gian thực của sự kiện (`event_timestamp`) với chu kỳ chunk 1 ngày (`INTERVAL '1 day'`).
   - Theo đặc tả động cơ TimescaleDB / PostgreSQL: Mọi ràng buộc `PRIMARY KEY` hoặc `UNIQUE` trên một Hypertable **bắt buộc phải bao gồm cột phân vùng thời gian** (`partitioning column`).
   - Nếu áp dụng khóa chính `(id, received_at)` mà không chứa `event_timestamp`, TimescaleDB sẽ từ chối tạo Hypertable với lỗi: `ERROR: cannot create a unique index without the column "event_timestamp" (used in partitioning)`. Cặp `(id, event_timestamp)` là lựa chọn hiện hành; không khẳng định mọi tổ hợp khóa khác đều không hợp lệ.

2. **Ý nghĩa nghiệp vụ viễn thông & Phân tích nguyên nhân gốc (RCA M6):**
   - Cảnh báo mạng viễn thông gắn liền với thời điểm vật lý xuất hiện sự cố trên phần cứng (`event_timestamp`). Đây là mốc thời gian khách quan để xác định chuỗi nhân quả (causality) giữa các cảnh báo (ví dụ Router báo Link Down lúc $T_0$, kéo theo hàng loạt BGP Neighbor Down tại $T_0 + 50ms$).
   - `received_at` chỉ là mốc nhận tin tại cổng Ingest, bị phụ thuộc vào độ trễ đường truyền mạng và độ sâu hàng đợi, có thể bị đến muộn hoặc xáo trộn (out-of-order), không thể đại diện cho danh tính vật lý của sự kiện.

3. **Chiến lược Định vị bản ghi (Event Locator Contract) — Thống nhất với N42-62:**
   - **Hợp đồng định vị chốt với N42-62:** Thay thế đề xuất nháp cũ `id + received_at` (OpenAPI `review.2`) bằng cặp khóa chuẩn **`(id, event_timestamp)`**. Đối chiếu trực tiếp với nhánh `feature/N42-62-api-event-contract-v1` (`docs/N42-62_DESIGN.md`, `app/schemas/event_contract.py` - DEC-03), N42-62 đã chốt dùng cặp `(event_timestamp, id)` làm cursor phân trang và định danh truy vấn SQL (`WHERE (event_timestamp, id) < (:cursor_ts, :cursor_id)`).
   - **Lý do bắt buộc cặp `(id, event_timestamp)` cho API lấy 1 sự kiện:** Vì khóa chính tổ hợp `PRIMARY KEY (id, event_timestamp)` cho phép tồn tại nhiều bản ghi cùng `id` nhưng khác `event_timestamp` (thuộc các chunk khác nhau), truy vấn chỉ theo `id` đơn lẻ không đảm bảo tính duy nhất. Endpoint `GET /api/v1/events/{id}` bắt buộc đi kèm `event_timestamp` (`GET /api/v1/events/{id}?event_timestamp={ts}`) để định vị chính xác 1 bản ghi duy nhất.
   - **Hiệu năng Chunk Pruning:** Với cặp `(id, event_timestamp)`, TimescaleDB loại bỏ toàn bộ các chunk không liên quan, định tuyến thẳng tới 1 chunk duy nhất và thực hiện `Index Scan using pk_alert_events`.

### 2.2. Bảng `alerts` (Module M6)
- Lưu vết các sự cố mạng sau khi chạy thuật toán tương quan gom nhóm và phân tích nguyên nhân gốc (RCA).
- Bao gồm các trường: `id`, `incident_name`, `rule_key`, `hostname`, `root_cause_type`, `root_cause_alert_id`, `severity` (0-7), `status` (`OPEN`, `INVESTIGATING`, `RESOLVED`, `CLOSED`), `first_seen`, `last_seen`, `event_count`, `summary`, `evidence` (JSONB).

### 2.3. Bảng `alert_events` (Liên kết Sự cố - Cảnh báo)
- Quan hệ nhiều-nhiều liên kết các cảnh báo thành phần cấu thành một sự cố gốc:
  - `incident_id UUID REFERENCES alerts(id) ON DELETE CASCADE`
  - `alert_id UUID NOT NULL`
  - `event_timestamp TIMESTAMPTZ NOT NULL`
  - Khóa chính composite: `PRIMARY KEY (incident_id, alert_id, event_timestamp)`.
  - `FOREIGN KEY (alert_id, event_timestamp) REFERENCES events (id, event_timestamp) ON DELETE RESTRICT`: liên kết phải trỏ đúng bản tin, không chỉ đúng ID; không cho xóa bản tin đang làm bằng chứng. Cập nhật locator bị chặn theo mặc định `ON UPDATE NO ACTION`.

---

## 3. Chiến lược Chỉ mục B-tree Tối ưu hóa Truy vấn

Để đáp ứng tiêu chí truy vấn dưới 2 giây trên tập dữ liệu 1.000.000 bản tin (theo TDD v2 Mục 2.2):

1. **`idx_alerts_ts_sev` `(event_timestamp DESC, severity)`**:
   - Tối ưu cho API truy vấn danh sách cảnh báo thời gian thực có lọc theo mức độ nghiêm trọng (ví dụ: lấy các cảnh báo Critical/Error trong 1 giờ qua).
2. **`idx_alerts_host_ts` `(hostname, event_timestamp DESC)`**:
   - Tối ưu cho trang chi tiết thiết bị, hỗ trợ tra cứu nhanh lịch sử cảnh báo của một Router/Switch cụ thể.
3. **`idx_alerts_ts_host_sev` `(event_timestamp DESC, hostname, severity)`**:
   - Chỉ mục tổ hợp theo **Quyết định D-02** phục vụ truy vấn lọc đa chiều trên Dashboard.
4. **`idx_alerts_vendor_ts` `(vendor, event_timestamp DESC)`**:
   - Phục vụ báo cáo phân tích tỷ trọng cảnh báo theo nhà sản xuất (Cisco, Huawei, Fortinet).
5. **Chỉ mục sự cố M6**:
   - `idx_incidents_status_last_seen ON alerts (status, last_seen DESC)`: Phục vụ hiển thị bảng sự cố đang hoạt động (Active Incidents).
   - `idx_incidents_host_last_seen ON alerts (hostname, last_seen DESC)`: Phục vụ tra cứu sự cố theo thiết bị mạng.

---

## 4. Đề xuất Chính sách Chunk, Nén (Compression) & Lưu trữ (Retention)

### 4.1. Phân tích Tải trọng & Dung lượng Lưu trữ
- **Tải trọng mục tiêu:** $\ge 1.000\text{ msg/s}$ (theo AC-01/AC-08).
- **Số lượng bản tin phát sinh:**
  - Trong 1 giờ: $1.000 \times 3.600 = 3.600.000\text{ bản tin}$.
  - Trong 1 ngày (24 giờ): $3.600.000 \times 24 = 86.400.000\text{ bản tin/ngày}$.
- **Ước tính dung lượng đĩa:**
  - Kích thước trung bình mỗi dòng bản tin trong PostgreSQL: $\approx 300 - 350\text{ bytes}$ (bao gồm cả index).
  - Dung lượng thô (Uncompressed) mỗi ngày: $86.400.000 \times 300\text{ bytes} \approx 25,92\text{ GB/ngày}$.
  - Trong 30 ngày: $\approx 777\text{ GB}$.

### 4.2. Khuyến nghị Cấu hình Chunk Interval
- **Khuyến nghị:** `chunk_time_interval => INTERVAL '1 day'`.
- **Cơ sở kỹ thuật:** Mỗi chunk chứa dữ liệu của 1 ngày ($\approx 25\text{ GB}$), hoàn toàn nằm gọn trong bộ nhớ đệm (RAM) của server, giúp tối ưu hóa bộ nhớ đệm index B-tree và tránh hiện tượng thrashing đĩa cứng.

### 4.3. Đề xuất Chính sách Nén (TimescaleDB Native Compression - Chờ duyệt)
- **Trạng thái:** ĐỀ XUẤT CHỜ DUYỆT (Đã gỡ khỏi bootstrap DDL theo review ngày 22/11/2026).
- **Cấu hình mẫu tham chiếu:**
  ```sql
  -- Lệnh áp dụng thủ công khi đưa vào vận hành:
  -- ALTER TABLE events SET (
  --     timescaledb.compress,
  --     timescaledb.compress_segmentby = 'hostname, vendor',
  --     timescaledb.compress_orderby = 'event_timestamp DESC'
  -- );
  -- SELECT add_compression_policy('events', INTERVAL '7 days', if_not_exists => TRUE);
  ```
- **Lợi ích dự kiến:**
  - Dữ liệu trong vòng 7 ngày gần nhất (**Hot Data**) được giữ nguyên ở dạng không nén, đảm bảo hiệu năng ghi $\ge 1.000\text{ msg/s}$ và truy vấn thời gian thực có độ trễ thấp nhất.
  - Các chunk cũ hơn 7 ngày (**Warm Data**) tự động được nén cột (columnar compression), đạt tỷ lệ nén từ **70% đến 85%**.
  - Dung lượng 1 ngày sau nén chỉ còn $\approx 3,8 - 6,5\text{ GB}$ (tiết kiệm hơn $20\text{ GB/ngày}$).

### 4.4. Đề xuất Chính sách Lưu trữ (Data Retention Policy - Chờ duyệt)
- **Trạng thái:** ĐỀ XUẤT CHỜ DUYỆT (Đã gỡ khỏi bootstrap DDL theo review ngày 22/11/2026).
- **Cấu hình mẫu tham chiếu:**
  ```sql
  -- Lệnh áp dụng thủ công khi đưa vào vận hành:
  -- SELECT add_retention_policy('events', INTERVAL '30 days', if_not_exists => TRUE);
  ```
- **Lưu ý an toàn:**
  - Tuyệt đối không tự động kích hoạt `add_retention_policy` khi bootstrap container để tránh việc background worker tự động drop chunk dữ liệu lab/test.
  - Việc kích hoạt sẽ do DBA thực hiện qua migration riêng sau khi có văn bản phê duyệt chính thức (30 ngày cho Lab / 90 ngày cho Production kèm quy trình backup).

---

## 5. Kết quả Kiểm thử & Nghiệm thu (TC-DB-001..005)

Các kiểm tra tại [`tests/test_database_schema.py`](../tests/test_database_schema.py) hiện có 18 ca static/SQLite; bổ sung một ca opt-in TimescaleDB thực trong `tests/test_database_recovery.py` (19 passed khi bật cờ Docker, xem evidence):

1. **TC-DB-001 (Primary Key Integrity):** Xác thực khóa chính composite `(id, event_timestamp)` ngăn chặn trùng lặp dữ liệu theo đúng yêu cầu phân vùng của TimescaleDB Hypertable.
2. **TC-DB-002 (NOT NULL Constraints):** Xác thực bắt buộc đối với các trường trọng yếu (`event_timestamp`, `received_at`, `source_ip`, `hostname`, `vendor`, `message`, `raw_payload`). `facility`/`severity` được phép NULL khi chưa xác định.
3. **TC-DB-003 (CHECK Constraints & Index Query Plan):** Kiểm chứng giá trị biên của `facility` (0–23), `severity` (0–7), `alerts.status` ('OPEN', 'INVESTIGATING', 'RESOLVED', 'CLOSED'); EXPLAIN QUERY PLAN chứng minh query engine sử dụng B-tree index `idx_alerts_host_ts`.
4. **TC-DB-004 (Referential Integrity & Cascade):** Kiểm chứng xóa Incident sẽ kích hoạt `ON DELETE CASCADE` dọn dẹp quan hệ trong `alert_events` mà vẫn bảo toàn 100% các bản ghi sự kiện gốc trong `events`.
5. **TC-DB-005 (Record Locator & EXPLAIN Query Plan):** Kiểm chứng toàn diện chiến lược định vị bản ghi:
   - Kiểm chứng ca **cùng `id`, khác `event_timestamp`** (`T1`, `T2`): DB cho phép cả 2 bản ghi tồn tại; truy vấn đơn `id` trả về 2 bản ghi; truy vấn theo cặp khóa chuẩn `(id, event_timestamp)` trả về chính xác 1 bản ghi duy nhất.
   - `EXPLAIN QUERY PLAN` chứng minh truy vấn dùng index `pk_alert_events`, không dùng `SCAN TABLE`.
6. **Không kích hoạt Retention/Compression tại Bootstrap:** Khẳng định 100% không có lệnh `add_retention_policy` hoặc `add_compression_policy` nào chạy chủ động trong DDL khởi tạo.
7. **Model Parity:** Kiểm chứng sự hiện diện tên trường của `AlertEvent` trong DDL; không kiểm chứng kiểu/nullable xuyên module (xem mục 5.4).
8. **Bảo mật & Chất lượng mã nguồn:** Quét `tools/check_sensitive.py` không rò rỉ credential hay IP thật; Flake8 & Black đạt chuẩn PEP 8.

### 5.2. Bằng chứng lịch sử trước đổi tên bảng (run 27/11/2026)

- **Môi trường kiểm chứng:** Container `n42-db` dựng mới hoàn toàn từ volume sạch (`docker compose down -v` $\rightarrow$ `docker compose up -d db`), image `timescale/timescaledb:latest-pg16`.
- **Phiên bản CSDL:** `PostgreSQL 16.15 on x86_64-pc-linux-musl` + Extension **`timescaledb 2.31.0`**.
- **Log áp DDL (`docker/init-db.sql`):**
  ```text
  CREATE EXTENSION (timescaledb, pgcrypto)
  CREATE DATABASE (sonarqube)
  CREATE TABLE (alert_events)
  SELECT create_hypertable('alert_events', 'event_timestamp', chunk_time_interval => INTERVAL '1 day')
  CREATE INDEX x4 (idx_alerts_ts_sev, idx_alerts_host_ts, idx_alerts_ts_host_sev, idx_alerts_vendor_ts)
  CREATE TABLE (incidents, incident_events) + CREATE INDEX x4 + COMMENT x5
  database system is ready to accept connections
  ```
- **Xác minh Hypertable & Jobs (không có job retention/compression tự chạy):**
  ```text
  hypertable_name | num_dimensions | compression_enabled
  alert_events    | 1              | f
  timescaledb_information.jobs WHERE hypertable_name = 'alert_events' -> (0 rows)
  ```
- **Đối soát truy vấn cùng `id`, khác `event_timestamp` trên 2 chunk khác nhau (`2026-11-27` và `2026-11-28`, cùng 1.000 bản ghi giả lập):**
  - Truy vấn đơn `WHERE id = '11111111-1111-4111-8111-111111111111'` $\rightarrow$ trả về **2 rows** (`Event at Day 1`, `Event at Day 2`).
  - Truy vấn theo cặp khóa chuẩn `WHERE id = '11111111-1111-4111-8111-111111111111' AND event_timestamp = '2026-11-27 01:00:00+00'` $\rightarrow$ trả về **1 row duy nhất** (`Event at Day 1`).
- **Kết quả `EXPLAIN (ANALYZE, BUFFERS)` thực tế trên TimescaleDB:**
  ```text
  Index Scan using "1_pk_alert_events" on _hyper_1_1_chunk  (cost=0.28..2.49 rows=1 width=41) (actual time=0.009..0.010 rows=1 loops=1)
    Index Cond: ((id = '11111111-1111-4111-8111-111111111111'::uuid) AND (event_timestamp = '2026-11-27 01:00:00+00'::timestamp with time zone))
    Buffers: shared hit=3
  Planning Time: 0.261 ms
  Execution Time: 0.018 ms
  ```



### 5.3. Khôi phục DDL và chuyển đổi tên bảng (30/11/2026)

Ca bổ sung N42-16-DDL-RECOVERY-01 dùng container riêng, tiêm unique index thiếu partition key trước khi tạo alerts, xác nhận partial schema rồi tái áp dụng DDL gốc. Kiểm tra schema, constraints, locator và lần áp thứ hai không làm đổi schema.

Xem [quy trình và evidence thực](evidence/N42-16/recovery-20261130/README.md), [runner](../tools/verify_n42_16_recovery.py) và [test opt-in](../tests/test_database_recovery.py). Run 30/11/2026 PASS trên PostgreSQL 16.15 / TimescaleDB 2.31.0; test tổng 19 passed khi bật cờ Docker, gồm bổ sung mục 5.4. SHA nền và hash working-tree được ghi rõ; không thay bằng SHA commit chưa tồn tại. Không sử dụng n42-db hoặc volume lab dùng chung.

## 6. Đổi tên bảng ngày 30/11/2026

Theo xác nhận của chủ task: `alert_events` (sự kiện) -> `events`; `incidents` -> `alerts`; `incident_events` (bảng nối) -> `alert_events`.

- Chỉ đổi tên ba bảng. Model `AlertEvent`, UUID, locator `(id,event_timestamp)`, hypertable 1 ngày và các ràng buộc không đổi. Chưa triển khai mô hình 8 bảng của BE3.
- Tên index/constraint và cột bảng nối `incident_id`/`alert_id` giữ nguyên để giới hạn phạm vi. Trong bảng nối mới, `incident_id` tham chiếu `alerts.id`; `alert_id` vẫn là ID sự kiện. Đổi tên cột là thay đổi riêng.
- DB mới dùng `docker/init-db.sql`. Với DB tên cũ: dừng writer liên quan, backup rồi áp `docker/rename-n42-16-tables.sql` bằng psql với `ON_ERROR_STOP=1`. Không dùng bootstrap để nâng cấp volume cũ; restart Compose không tự chạy lại init scripts.
- Script đổi tên trong một transaction, giải phóng tên bảng sự kiện cũ trước khi tái dùng cho bảng nối. Schema đã đổi tên là no-op; schema trộn/thiếu tên bị từ chối để kiểm tra. Không DROP bảng hoặc xóa volume.

### 5.4. Sửa toàn vẹn dữ liệu theo Request Changes tiếp theo (30/11/2026)

- Theo review TL do chủ task cung cấp: log hợp lệ thiếu PRI vẫn phải lưu được; bảng nối không được chứa locator bản tin không tồn tại. `events.facility` và `events.severity` cho phép NULL, giữ CHECK miền giá trị và raw_payload nguyên trạng; `alerts.severity` vẫn bắt buộc.
- Bootstrap mới có FK `fk_alert_events_event` theo cả `(alert_id, event_timestamp)` đến `events(id, event_timestamp)`. Xóa alert vẫn CASCADE liên kết; xóa/cập nhật bản tin đang được tham chiếu bị chặn, không tự xóa bằng chứng.
- DB đã tồn tại: dừng writer, sao lưu, chạy script rename nếu còn tên cũ, sau đó chạy `psql -X -v ON_ERROR_STOP=1 -f docker/fix-n42-16-integrity.sql`. Chạy lại init-db.sql không nâng cấp constraint hiện hữu.
- Migration trong transaction; nếu dữ liệu cũ có liên kết mồ côi, thêm FK thất bại (23503) và rollback cả thay đổi nullable. Không tự xóa hoặc sửa dữ liệu đó. Kiểm tra bằng truy vấn dưới đây và xử lý từng bản ghi theo quyết định owner, rồi chạy lại migration.

```sql
SELECT ae.* FROM public.alert_events ae
WHERE NOT EXISTS (
    SELECT 1 FROM public.events e
    WHERE e.id = ae.alert_id AND e.event_timestamp = ae.event_timestamp
);
```

Hai ca cục bộ `N42-16-DB-INTEGRITY-01/02` và evidence nằm ở mục 6.10 của Test Case Specification và [runbook](evidence/N42-16/recovery-20261130/README.md). Kiểm tra trên cả bootstrap mới và fixture schema cũ có NOT NULL, chưa có FK bản tin; gồm lỗi migration/rollback, khôi phục và chạy lại không đổi schema.

Phạm vi N42-16 là khả năng lưu của DB. Model/parser N42-15 hiện vẫn yêu cầu hai số nguyên; bài kiểm tra này ghi SQL trực tiếp, không tuyên bố parser đã hỗ trợ DTO nullable hay đã kiểm thử luồng ingest → parser → store. Việc đồng bộ contract nullable của parser/store cần owner chốt trong ticket tương ứng.
- Test lab mở rộng giữ nguyên OID/số dòng qua rename, kiểm tra hypertable/FK/CASCADE, lần chạy lại và bootstrap sau rename không đổi schema; mixed names bị từ chối mà dữ liệu còn nguyên.
- Mục 5.2 giữ nguyên tên/EXPLAIN lịch sử. Evidence hiện hành mục 5.3 được chạy lại theo tên mới, có hash và SHA nền thực. Chưa áp script lên DB dùng chung.
