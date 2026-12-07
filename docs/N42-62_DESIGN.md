# N42-62 - Đặc tả Thiết kế Hợp đồng API và Sự kiện v1.0.0 (API & Event Contract v1)

- **Phiên bản:** `1.0.0`, Cập nhật ngày 02/12/2026 (đồng bộ OpenAPI [`docs/openapi-v1.yaml`](openapi-v1.yaml), Pydantic schemas [`app/schemas/event_contract.py`](../app/schemas/event_contract.py) và fixtures [`tests/fixtures/contract_v1/`](../tests/fixtures/contract_v1/)).
- **Trạng thái:** UPDATED PER TL REVIEW — nullable PRI, locator bắt buộc, giữ raw nguyên trạng và ACK theo từng phần tử batch; chờ TL review lại, chưa ghi nhận sign-off.
- **Kỹ sư phụ trách:** Phạm Tấn Thành (Backend Engineer 2 - BE2).
- **Thẻ Jira:** [N42-62](https://nhutp2945-1793259952237.atlassian.net/browse/N42-62).
- **Khối công việc:** Epic CHUANHOA (M3, M4).
- **Các thẻ liên quan:**
  - **Blocks (Chặn):** [N42-14](https://nhutp2945-1793259952237.atlassian.net/browse/N42-14) (BE1 Ingest REST API), [N42-67](https://nhutp2945-1793259952237.atlassian.net/browse/N42-67) (BE2 Query API).
  - **Downstream consumers:** [N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34) (FE Dashboard Events Table), [N42-22](https://nhutp2945-1793259952237.atlassian.net/browse/N42-22) (BE1 File Import), [N42-18](https://nhutp2945-1793259952237.atlassian.net/browse/N42-18) (BE3 Correlation Engine).
- **Căn cứ tài liệu:** [`docs/DATA_AND_API_DESIGN.md`](DATA_AND_API_DESIGN.md), [`n42-ai-kit/docs/INTERFACES.md`](../n42-ai-kit/docs/INTERFACES.md), [`docs/DECISIONS.md`](DECISIONS.md) (D-01, D-02), [`docs/ACCEPTANCE_CRITERIA.md`](ACCEPTANCE_CRITERIA.md).

---

## 1. Bối cảnh & Mục tiêu kỹ thuật

Hiện tại, hệ thống N4.2 đang bước vào giai đoạn tích hợp giữa các phân hệ:
1. **Module M1 (Ingest):** Tiếp nhận bản tin thô qua REST API ([N42-14](https://nhutp2945-1793259952237.atlassian.net/browse/N42-14)).
2. **Module M2/M4 (Parser & Storage):** Bóc tách chuẩn hóa thành `AlertEvent` và lưu vào TimescaleDB ([N42-15](https://nhutp2945-1793259952237.atlassian.net/browse/N42-15), [N42-16](https://nhutp2945-1793259952237.atlassian.net/browse/N42-16), [N42-30](https://nhutp2945-1793259952237.atlassian.net/browse/N42-30)).
3. **Module M7 (Dashboard / Frontend):** Hiển thị danh sách sự kiện và bộ lọc thời gian thực ([N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34)).

Để tránh hiện tượng lệch pha về tên trường, kiểu dữ liệu, ngữ nghĩa mã lỗi HTTP và cơ chế phân trang, tài liệu này **đóng băng bộ hợp đồng kỹ thuật v1.0 (Frozen Contract Gate)** làm căn cứ triển khai cho toàn bộ nhóm.

---

## 2. Quyết định Kỹ thuật 01: Chuẩn hóa Thực thể & DTO (DEC-01)

### 2.1. Thống nhất trường dữ liệu `AlertEvent` v1.0 (Internal Domain Model)
- **Chuẩn thời gian:** Bắt buộc định dạng ISO-8601 kèm múi giờ UTC (`timezone-aware`). Ví dụ: `2026-11-16T07:15:30.123Z`.
- **Tên thiết bị mạng:** Thống nhất chính thức sử dụng tên trường **`hostname`** (VARCHAR 255), loại bỏ hoàn toàn việc dùng xen kẽ `device_id` gây nhầm lẫn giữa BE và FE.
- **Địa chỉ IP nguồn:** `source_ip` bắt buộc hợp lệ theo chuẩn IPv4/IPv6 (RFC 5737 / RFC 1918 trong môi trường thử nghiệm).
- **Phân định Severity:**
  - `severity`: Kiểu số nguyên chuẩn RFC 5424 (0 = Emergency .. 7 = Debug).
  - Khuyến nghị bổ sung nhãn đọc được: `severity_label` (string tương ứng).

### 2.2. Định nghĩa DTO `EventView` (External Response Model cho Dashboard)
Để tối ưu hóa băng thông mạng khi truy vấn hàng ngàn sự kiện lên Dashboard, `EventView` là bản thu gọn của `AlertEvent`:
- **Loại bỏ:** Trường `raw_payload` (dung lượng lớn, chỉ tải khi người dùng bấm xem chi tiết modal log).
- **Bổ sung:** Thuộc tính tính toán `severity_label` để UI render màu sắc ngay lập tức mà không cần tự mapping.

| Tên trường | Kiểu dữ liệu | Bắt buộc | Ghi chú cho Frontend (FE) |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` (string) | Có | Định danh duy nhất của sự kiện cảnh báo |
| `event_timestamp` | `TIMESTAMPTZ` (string ISO-8601) | Có | Thời gian xảy ra sự kiện (UTC) |
| `received_at` | `TIMESTAMPTZ` (string ISO-8601) | Có | Thời gian hệ thống tiếp nhận (UTC) |
| `source_ip` | `string` | Có | IP thiết bị phát sinh cảnh báo |
| `hostname` | `string` | Có | Tên thiết bị (Router, Switch, Firewall) |
| `facility` | `int (0..23) hoặc null` | Có key | Thiếu PRI: giữ null, không tự gán facility |
| `severity` | `int (0..7) hoặc null` | Có key | Mức độ chưa xác định là null; số đã biết vẫn trong miền 0–7 |
| `severity_label` | `string` | Có | Nhãn mức độ; `UNKNOWN` khi severity là null |
| `vendor_severity` | `int (0..7) hoặc null` | Không, mặc định null | Mức trong mã hãng, độc lập PRI và mức nghiệp vụ |
| `timestamp_origin` | `PARSED / INFERRED / RECEIVED_FALLBACK hoặc null` | Không, mặc định null | Nguồn thời gian; null nếu producer chưa cung cấp |
| `interface` | `string không rỗng hoặc null` | Không, mặc định null | Tên cổng; FE không phải tự bóc từ message |
| `state` | `UP / DOWN hoặc null` | Không, mặc định null | Trạng thái vận hành cổng; không phải workflow người dùng |
| `vendor` | `string` | Có | Hãng thiết bị: `cisco`, `huawei`, `fortinet`, `linux` |
| `program` | `string | null` | Không | Tiến trình phát sinh (ví dụ: `BGP`, `LINK`, `sshd`) |
| `mnemonic` | `string | null` | Không | Mã định danh cảnh báo của hãng (ví dụ: `UPDOWN`) |
| `category` | `string` | Có | Phân loại nghiệp vụ (mặc định `unknown`) |
| `message` | `string` | Có | Nội dung cảnh báo đã bóc tách |
| `parse_status` | `string` | Có | Trạng thái bóc tách (`parsed` hoặc `fallback`) |

---

## 3. Quyết định Kỹ thuật 02: Hợp đồng Tiếp nhận REST API (DEC-02 - N42-14)

### 3.1. Phân biệt route hiện hành và route đích

`POST /api/v1/events` là **route đích của hợp đồng v1.0.0** trong tài liệu/OpenAPI này; tại HEAD đang rà soát, route này chưa được expose bởi ứng dụng. Việc triển khai route và ánh xạ DTO/ACK thuộc **N42-14 (BE1)**; điều kiện ghi bền vững cho nhánh `201 persisted` phụ thuộc **N42-31**. Vì vậy, tài liệu này không coi contract là bằng chứng route đích đã chạy.

`POST /api/v1/events/ingest` là **route hiện hành riêng của M1/BE1**, không phải alias tương thích của route đích. Mã hiện tại chỉ `put_nowait` `RawEvent` vào RAM queue rồi trả HTTP `201` với body `{"status":"SUCCESS","event_id":"<uuid>","received_at":"<UTC>"}`. Route này không parse, không ghi TimescaleDB, không trả `event_timestamp`; UUID trong phản hồi không phải locator `(event_id, event_timestamp)` của bản ghi đã lưu. Khi queue đầy, route hiện hành trả `503` và không trả ID thành công.

Chỉ khi N42-14/N42-31 triển khai đúng contract đích thì `POST /api/v1/events` mới dùng các ACK ở mục 3.4. FE/QA không được suy diễn HTTP `201` của `/api/v1/events/ingest` là xác nhận persisted hoặc dùng UUID đó để gọi GET chi tiết.

### 3.2. Đặc tả route đích `POST /api/v1/events`
- **Headers:**
  - `Content-Type: application/json` (Bắt buộc).
  - `Idempotency-Key: <UUIDv4>` (Khuyến nghị): Mã định danh idempotency để chống gửi trùng lặp bản tin khi client retry mạng.

### 3.3. Cấu trúc Request Body (`EventIngestRequest`)
Hỗ trợ cả gửi bản tin thô (Syslog Raw String) và gửi bản tin có metadata:
`raw_message` giữ nguyên giá trị chuỗi Unicode sau JSON decode, kể cả space đầu/cuối, tab và CRLF; không trim hoặc normalize. Chuỗi rỗng bị từ chối; 1..65535 ký tự (không phải byte), chuỗi chỉ whitespace được giữ để parser xử lý. Chỉ `source_ip` được chuẩn hóa riêng. Không tuyên bố giữ nguyên cách escape hay whitespace của cả JSON HTTP body.
```json
{
  "raw_message": "<189>Nov 16 07:15:30 r-core-01 %LINK-3-UPDOWN: Interface GigabitEthernet0/0/1, changed state to down",
  "source_ip": "192.0.2.1"
}
```
Hoặc dạng nhận theo lô (Batch Ingest):
```json
{
  "items": [
    { "raw_message": "<189>Nov 16 ...", "source_ip": "192.0.2.1" },
    { "raw_message": "<190>Nov 16 ...", "source_ip": "192.0.2.2" }
  ]
}
```

### 3.4. Phân định Ngữ nghĩa Trả về (ACK Semantics), Ràng buộc ID & Mã lỗi HTTP
Request đơn trả `EventIngestResponse`; request có `items` luôn trả `EventIngestBatchResponse`, kể cả lô chỉ một phần tử. Quy tắc ACK từng phần tử và tính toàn lô ở mục 8; không dùng ACK đơn để đại diện cho cả lô.
- **Quy tắc ràng buộc hành vi ACK sau commit trong hợp đồng:**
  - Việc hiện thực hóa luồng ghi bền vững thuộc các ticket triển khai ([N42-14](https://nhutp2945-1793259952237.atlassian.net/browse/N42-14), [N42-31](https://nhutp2945-1793259952237.atlassian.net/browse/N42-31)), nhưng **hợp đồng N42-62 bắt buộc phân tách rõ điều kiện phản hồi**:
- **`201 Created` (`status: "persisted"` — Durable Commit):**
  - **Điều kiện trả về:** Server **chỉ được phép** trả mã `201` sau khi sự kiện đã được parse và commit giao dịch bền vững xuống TimescaleDB (M4).
  - **Ràng buộc Schema:** **BẮT BUỘC** đủ `event_id` (UUID khác null) và `event_timestamp` (khác null, ISO-8601 timezone-aware, chuẩn hóa UTC) để gọi `GET /api/v1/events/{event_id}?event_timestamp={ts}`. Thiếu/null một thành phần locator, timestamp sai định dạng hoặc thiếu múi giờ đều bị từ chối. `receipt_id` chỉ được null hoặc bỏ qua.
  - Body:
    ```json
    {
      "status": "persisted",
      "event_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "event_timestamp": "2026-11-16T07:15:30Z",
      "received_at": "2026-11-16T07:15:30.123456Z"
    }
    ```
- **`202 Accepted` (`status: "queued"` — RAM Queue Ingest):**
  - **Điều kiện trả về:** Trả về khi hệ thống tiếp nhận bản tin thô vào hàng đợi bộ nhớ (RAM/Queue) và chờ worker nền bóc tách, ghi DB bất đồng bộ.
  - **Ràng buộc Schema:** **BẮT BUỘC** có `receipt_id` (UUID khác `null`) làm biên lai theo dõi. `event_id`/`event_timestamp` chỉ được null hoặc bỏ qua: ACK RAM chưa cung cấp locator của bản ghi đã lưu. Schema từ chối nếu thiếu receipt_id hoặc trộn locator vào ACK queued.
  - Body:
    ```json
    {
      "status": "queued",
      "receipt_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
      "received_at": "2026-11-16T07:15:30.123456Z"
    }
    ```
- **Các mã lỗi chuẩn hóa:**
  - **`400 Bad Request`:** Định dạng JSON bị hỏng hoặc thiếu trường `raw_message`.
  - **`409 Conflict`:** Gửi lại cùng một `Idempotency-Key` nhưng nội dung `raw_message` khác với lần gửi trước đó.
  - **`422 Unprocessable Entity`:** Dữ liệu vi phạm schema Pydantic (ví dụ: `source_ip` không đúng chuẩn IP).
  - **`503 Service Unavailable`:** Hàng đợi RAM bị đầy (vượt ngưỡng saturation theo quy định AC-01/NFR-08) hoặc CSDL TimescaleDB tạm thời ngắt kết nối.

---

## 4. Quyết định Kỹ thuật 03: Hợp đồng Tra cứu & Phân trang (DEC-03 - N42-67 / N42-34)

### 4.1. Đặc tả Endpoint Tra cứu Danh sách Sự kiện
- **Đường dẫn chuẩn:** `GET /api/v1/events`
- **Phương thức:** `GET`
- **Mục đích:** Cung cấp dữ liệu danh sách cảnh báo thời gian thực cho Dashboard Frontend ([N42-34](https://nhutp2945-1793259952237.atlassian.net/browse/N42-34)).

### 4.2. Tham số Truy vấn (Query Parameters - Khớp OpenAPI `from` / `to`)
- **Ràng buộc dữ liệu:** Cả `from` và `to` đều **bắt buộc phải có múi giờ** (timezone-aware ISO-8601 UTC) và thỏa mãn **`from <= to`** (DTO `EventListQuery` dùng `alias="from"` / `alias="to"` với `populate_by_name=True` để đồng nhất 100% với OpenAPI `docs/openapi-v1.yaml`).

| Tham số | Kiểu | Bắt buộc | Mặc định | Ý nghĩa |
| :--- | :--- | :--- | :--- | :--- |
| `from` | `string (ISO-8601 UTC)` | **Bắt buộc** | - | Mốc thời gian bắt đầu (phải có múi giờ, `from <= to`) |
| `to` | `string (ISO-8601 UTC)` | **Bắt buộc** | - | Mốc thời gian kết thúc (phải có múi giờ, `from <= to`) |
| `hostname` | `string` | Không | `null` | Lọc chính xác theo tên thiết bị mạng |
| `severity` | `int (0..7)` | Không | `null` | Lọc theo mức độ nghiêm trọng |
| `vendor` | `string` | Không | `null` | Lọc theo nhà sản xuất (`cisco`, `huawei`...) |
| `limit` | `int` | Không | `50` | Số lượng bản ghi tối đa trên một trang (Max: 500) |
| `cursor` | `string (base64)` | Không | `null` | Con trỏ phân trang của trang kế tiếp |

### 4.3. Cơ chế Phân trang bằng Cursor (Cursor-based Pagination)
Nhằm đảm bảo thời gian truy vấn **dưới 2 giây trên tập dữ liệu $\ge 1.000.000$ bản tin** (theo tiêu chí NFR-05):
- **Không dùng `OFFSET`:** Phân trang dạng `OFFSET n LIMIT m` sẽ quét toàn bộ dữ liệu phía trước, gây suy giảm hiệu năng nghiêm trọng khi người dùng lật đến trang sau.
- **Sử dụng Cursor:** Cursor là chuỗi mã hóa Base64 chứa cặp khóa phân vùng: `(event_timestamp, id)`.
  - Cấu trúc giải mã của cursor: `{"ts": "2026-11-16T07:00:00Z", "id": "uuid-cua-ban-ghi-cuoi"}`.
  - Câu truy vấn tối ưu trên TimescaleDB:
    ```sql
    SELECT * FROM events
    WHERE event_timestamp >= :from AND event_timestamp <= :to
      AND (event_timestamp, id) < (:cursor_ts, :cursor_id)
    ORDER BY event_timestamp DESC, id DESC
    LIMIT :limit + 1;
    ```
  - Bảng sự kiện đã merge ở N42-16 là `events`; `alert_events` là bảng nối, không phải nguồn cho truy vấn này. Trang đầu bỏ điều kiện cursor; trang sau dùng locator của dòng cuối **đã trả về**, không phải dòng sentinel thứ limit+1. Ví dụ này giữ miền thời gian đóng như contract hiện hành; không thay đổi time basis/filter hoặc tuyên bố đã đạt KPI từ SQL tham chiếu.

### 4.4. Cấu trúc Response Body (`EventListResponse`)
```json
{
  "items": [
    {
      "id": "e0b0e5d4-4f0f-4886-b47a-c71c4c92b23a",
      "event_timestamp": "2026-11-16T07:15:30Z",
      "received_at": "2026-11-16T07:15:30.123Z",
      "source_ip": "192.0.2.1",
      "hostname": "r-core-01",
      "facility": 23,
      "severity": 3,
      "severity_label": "ERROR",
      "vendor": "cisco",
      "program": "LINK",
      "mnemonic": "UPDOWN",
      "category": "interface_status",
      "message": "Interface GigabitEthernet0/0/1, changed state to down",
      "parse_status": "parsed"
    }
  ],
  "next_cursor": "eyJ0cyI6ICIyMDI2LTExLTE2VDA3OjE1OjMwWiIsICJpZCI6ICJlMGIwZTVkNC00ZjBmLTQ4ODYtYjQ3YS1jNzFjNGM5MmIyM2EifQ==",
  "has_more": true
}
```

### 4.5. Hợp đồng Định vị một Sự kiện Duy nhất (Event Locator — Thống nhất với N42-16)
- **Đường dẫn chuẩn:** `GET /api/v1/events/{id}?event_timestamp={ts}` (`EventLocatorQuery`).
- **Thống nhất với N42-16:** Thay thế đề xuất cũ `id + received_at` bằng cặp khóa **`(id, event_timestamp)`**.
- **Cơ sở:** Lược đồ TimescaleDB N42-16 dùng `PRIMARY KEY (id, event_timestamp)` (cho phép tồn tại nhiều bản ghi cùng `id` nếu khác `event_timestamp`). Vì `event_timestamp` là cột phân vùng Hypertable, truyền đủ `(id, event_timestamp)` đảm bảo định vị chính xác 1 bản ghi duy nhất và kích hoạt Chunk Pruning.

---

## 5. Quyết định Kỹ thuật 04: Hợp đồng Nhập tệp Lịch sử (DEC-04 - N42-22)

- **Đường dẫn:** `POST /api/v1/imports`
- **Định dạng tải lên:** `multipart/form-data` chứa tệp log đuôi `.log`, `.txt` (tối đa 50MB trong môi trường Lab).
- **Phản hồi:** Trả về mã `202 Accepted` kèm theo `job_id`, mã băm `sha256` của tệp để theo dõi tiến độ xử lý đối soát số dòng theo yêu cầu AC-01/AC-07.

---

## 6. Ma trận Trách nhiệm Tích hợp (Integration Matrix)

| Module / Ticket | Phụ trách | Phạm vi hợp đồng phụ thuộc |
| :--- | :--- | :--- |
| **N42-62 (Hiện tại)** | **Phạm Tấn Thành (BE2)** | **Chủ trì: Đóng băng tài liệu contract v1, xây dựng DTO Pydantic và fixture mẫu.** |
| **N42-14 (REST Ingest)** | Phạm Hoàng Long (BE1) | Triển khai endpoint `POST /api/v1/events` tuân thủ DTO Ingest và mã ACK. |
| **N42-30 (DB Repository)** | Phạm Tấn Thành (BE2) | Hiện thực hóa lưu trữ `AlertEvent` và batch insert vào TimescaleDB. |
| **N42-67 (Query API)** | Phạm Tấn Thành (BE2) | Triển khai endpoint `GET /api/v1/events` hỗ trợ cursor pagination. |
| **N42-34 (Dashboard FE)** | Lê Khắc Huy (FE) | Dựng giao diện bảng danh sách sự kiện và bộ lọc theo đúng DTO `EventView`. |
| **M8 (Test & CI)** | Ngô Châu Kiệt (QA Lead) | Sử dụng bộ fixture mẫu v1 để thiết lập kịch bản kiểm thử tự động E2E. |

## 7. Review 30/11/2026: nullable PRI và locator trong ACK

Yêu cầu từ Request Changes TL do chủ task cung cấp: `EventView` phải chấp nhận đầu ra hợp lệ thiếu PRI và ACK persisted phải trả đủ locator. Hai ca cục bộ `N42-62-CONTRACT-01/02` được đặc tả trong mục 6 của [Test Case Specification](TEST_CASE_SPECIFICATION.md), truy vết FR-02/AC-01 và FR-07/AC-03 trong [RTM](REQUIREMENTS_TRACEABILITY_MATRIX.md).

- DTO và OpenAPI giữ key `facility`/`severity` bắt buộc nhưng cho phép giá trị null; không tự gán số. Nhãn chưa xác định là `UNKNOWN`. Fixture danh sách có cả event có PRI và event synthetic thiếu PRI; cursor trỏ đến phần tử cuối trang.
- ACK persisted bắt buộc cả `event_id` và `event_timestamp` khác null, timezone-aware; thiếu timestamp, timestamp naive hoặc sai định dạng đều bị từ chối. Test dựng được `EventLocatorQuery` từ ACK. ACK queued giữ receipt_id, không trả locator bản ghi đã commit; DTO từ chối trộn các loại ACK theo OpenAPI.
- Không sửa model/parser N42-15, DB hoặc triển khai route trong N42-62. `AlertEvent` nội bộ hiện còn yêu cầu số nguyên; `from_alert_event` tiếp tục phục vụ model hiện tại. DTO nullable chấp nhận dữ liệu response từ store; parser/store cần đồng bộ ở ticket tương ứng. Fixture là synthetic theo trường hợp review, không tuyên bố đã đối chiếu toàn bộ bộ mẫu mentor hoặc đã hoàn tất E2E.

### Kết quả vòng nullable PRI/locator (lịch sử; vòng raw/batch ở mục 8)

Run ngày **30/11/2026 khoảng 10:19 UTC (17:19 Việt Nam)** trên Windows, Python **3.14.3**, Pydantic **2.14.3**, PyYAML **6.0.3**. SHA nền thực `270ec1e9cee35537e0d50fade21b99104c726e8a` không phải SHA bản sửa: các thay đổi review đang ở working tree chưa commit. Unit test dùng fixture JSON v1.0.0, không kết nối DB/thiết bị hoặc gọi API runtime.

| Lệnh | Actual |
|---|---|
| `python -m pytest tests/test_event_contract.py -q -p no:cacheprovider` | `31 passed in 0.23s`, exit 0 |
| `python -m flake8 app tests tools --count --max-line-length=120 --statistics` | `0`, exit 0 |
| `python -m black --workers 1 --check --line-length 120 app/schemas/event_contract.py tests/test_event_contract.py` | 2 files would be left unchanged, exit 0 |
| `python tools/check_sensitive.py .` | 205 tệp, không phát hiện từ khóa nhạy cảm, exit 0 |

Expected-vs-actual: CONTRACT-01 nhận NULL/NULL, một giá trị NULL và biên hợp lệ; từ chối ngoài miền hoặc thiếu key. CONTRACT-02 từ chối thiếu/null/naive/invalid timestamp, nhận timestamp có offset và chuẩn hóa UTC; fixture ACK persisted trả đủ locator, queued vẫn hợp lệ không có locator. Tất cả các assertion trên đã PASS trong run nêu trên; đây là unit/contract test, không chứng minh HTTP 201 được trả sau commit DB thực. QA/TL sign-off chờ review.

SHA-256 nguồn thực thi (không tính tài liệu đang ghi evidence):

| File | SHA-256 |
|---|---|
| `app/schemas/event_contract.py` | `f944771c693e6250c2bd5ce7841b692897f7ec018649cffcdd11bfab22dee010` |
| `tests/test_event_contract.py` | `f0d8b864c31f2c0de8891e18336904ecb4befbf78066cf3166f62b70a77b4b6f` |
| `docs/openapi-v1.yaml` | `a51a471ff03e451a185641c0a46c684a0e2c56ccb4f9741841c44697c2d7d2da` |
| `tests/fixtures/contract_v1/event_list_response.json` | `9563405ce59803a49d64e54a23d0b7820f1ac0e6797701f7cab801e658ee5ed2` |
| `tests/fixtures/contract_v1/ingest_response_durable.json` | `e0862d407f389af3f72499a134768e8ed51108b443e16600be86c3c842e1feaf` |

## 8. Review tiếp theo 30/11/2026: giữ raw và đối soát batch

Yêu cầu từ TL do chủ task cung cấp: không làm thay đổi raw khi tiếp nhận và phải đối soát được từng bản tin đã lưu trong lô. Ca `N42-62-CONTRACT-03/04` tại Test Case Specification và RTM liên kết FR-02/AC-01, FR-05/AC-02. Thay đổi giữ phiên bản hợp đồng đang review `1.0.0`, chờ TL sign-off.

### Raw request

`str_strip_whitespace=False`; raw_message chỉ nhận string và giữ nguyên giá trị sau JSON decode ở request đơn/lô, kể cả tab/CRLF/Unicode và whitespace đầu/cuối. Kiểm tra 1..65535 ký tự trước mọi xử lý parser; không dùng strip để kiểm tra độ dài. Validation source_ip vẫn chuẩn hóa IP độc lập. Không thay parser hoặc canonicalize raw trong N42-62.

### ACK batch và đối soát

`EventIngestBatchResponse` có `status` và `items`. Mỗi phần tử gồm `index` (0-based theo input) và `result` (ACK cùng hợp đồng với request đơn). Ví dụ hình dạng rút gọn: `{"status":"persisted","items":[{"index":0,"result":{"status":"persisted","event_id":"...","event_timestamp":"...","received_at":"..."}}]}`; UUID/timestamp thực hợp lệ ở fixture, không dùng dấu `...` làm dữ liệu chạy.

- Request `{items:[...]}` luôn nhận envelope batch, kể cả lô một bản tin. 201 đơn dùng EventIngestPersistedResponse, 201 batch dùng EventIngestBatchPersistedResponse; tương tự 202 queued. OpenAPI oneOf tách đơn/lô, additionalProperties=false để không lẫn hai hình dạng.
- `items[i].index == i`, đủ 0..N-1 theo thứ tự, không trùng hoặc bỏ vị trí; 1..1000 kết quả. Mỗi result persisted có event_id + event_timestamp timezone-aware để gọi GET chi tiết cho đúng input. Queued có receipt_id, không locator. Không suy từ queued rằng DB đã ghi thành công.
- Tất cả result cùng status của lô. Handler **phải** gọi `ack.validate_against_request(request)` trước khi trả response: DTO đứng riêng không biết số input nên không thể chứng minh đủ kết quả nếu không đối chiếu request thực. Method từ chối thiếu/thừa kết quả.
- Quyết định thiết kế đề nghị TL duyệt: **all-or-nothing**, không hỗ trợ kết quả thành công một phần/HTTP 207 ở phiên bản này. 422 nếu bất kỳ input sai schema, trước nhận/xử lý lô; 201 chỉ sau commit toàn lô trong cùng transaction; 202 chỉ khi toàn lô được nhận vào queue, mỗi input có receipt riêng. Nếu không thể nhận/commit toàn lô thì không trả ACK thành công; lỗi queue/DB dùng 503. Key idempotency của request batch áp dụng cả lô theo thứ tự input. Cơ chế transaction/queue/idempotency runtime do N42-14/N42-30/31 triển khai sau khi chốt, chưa được chứng minh bằng unit test contract.
- Fixtures synthetic: `ingest_request_batch.json` hai input, `ingest_response_batch_durable.json` đủ hai locator và `ingest_response_batch_queued.json` đủ hai receipt. Không tạo endpoint hoặc thay schema DB trong lần sửa này.

### Evidence vòng raw/batch

Run **30/11/2026 khoảng 11:12 UTC (18:12 Việt Nam)**, Windows, Python **3.14.3**, Pydantic **2.14.3**, PyYAML **6.0.3**. SHA nền thực `e0bd5b0553e72572098a7f1d9e7a364312e32557`; code vòng raw/batch là working tree chưa commit, không gán SHA nền thành SHA bản sửa. Fixture JSON synthetic v1.0.0, không DB/network/thiết bị thật.

| Lệnh thực thi | Actual |
|---|---|
| `python -m pytest tests/test_event_contract.py -q -p no:cacheprovider` | `50 passed in 0.38s`, exit 0 |
| `python -m flake8 app tests tools --count --max-line-length=120 --statistics` | `0`, exit 0 |
| `python -m black --workers 1 --check --line-length 120 app/schemas/event_contract.py app/schemas/__init__.py tests/test_event_contract.py` | 3 files would be left unchanged, exit 0 |
| `python tools/check_sensitive.py .` | 207 tệp, không phát hiện từ khóa nhạy cảm, exit 0 |
| `git diff --check` | Không lỗi whitespace, exit 0 |

Expected-vs-actual: CONTRACT-03 giữ nguyên chuỗi ở request đơn/batch và serialize, nhận raw 65535 ký tự có space cuối, từ chối raw rỗng/65536 ký tự; source_ip vẫn chuẩn hóa riêng. CONTRACT-04 đối soát hai kết quả theo index cho cả persisted/queued, dựng được locator mỗi persisted item, batch một phần tử vẫn có envelope. Index trùng/thiếu/đảo/ngoài miền, status trộn, thiếu locator/receipt và số kết quả 0/1001 bị từ chối; validate_against_request từ chối số kết quả ít/nhiều hơn input. Những assertion này PASS; không phải bằng chứng commit/queue toàn lô thực hay approval hợp đồng. QA/TL sign-off chờ review.

SHA-256 nguồn thực thi vòng raw/batch:

| File | SHA-256 |
|---|---|
| `app/schemas/event_contract.py` | `79cc38c96eeb18cdb3aa47c0a10c279fe6d0687682e63ee5458d850bbdee5394` |
| `app/schemas/__init__.py` | `5cc7b25c60ce87b1e96b2972f1daf9153984908fced4dbaed77e6c0746a7501a` |
| `tests/test_event_contract.py` | `c83a578074775cea4cade0d70af698be397e73daed0ad2d17aaed35b768450a4` |
| `docs/openapi-v1.yaml` | `1ca55dd2ed15d0df4d96020d3fd50d2205abd3b5e911ad9e2cec085e5c84857b` |
| `tests/fixtures/contract_v1/ingest_response_batch_durable.json` | `aea0e136281fa9c97d63576f874151f6882006fba5c4d9680e5eeddfcbaaf102` |
| `tests/fixtures/contract_v1/ingest_response_batch_queued.json` | `01500bb4ec376375150f9bc897cb1d6e4f154e6aa9fa7006eb5c4cf29996c66f` |

## 9. Review 01/12/2026: giữ thông tin XR, đúng bảng SQL, an toàn biên UTC

Theo Request Changes TL do chủ task cung cấp tại HEAD `c0368e7`: giữ mức hãng, nguồn thời gian và cổng/trạng thái qua DTO; sửa SQL phân trang; không để OverflowError thoát khỏi query validation. Đối chiếu [mẫu mentor, Confluence 7602179 v7](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/7602179), [từ điển API 3408022 v19](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/3408022) và Jira N42-62. Không thay toàn bộ review.2 hoặc đổi locator về received_at; locator hiện hành vẫn `(id,event_timestamp)`.

- Fixture `tests/fixtures/contract_v1/event_view_ios_xr.json` gồm hai mẫu DOWN/UP, ngữ cảnh synthetic năm 2026 và IP 192.0.2.10. Không lấy LC/0/1/CPU0 làm hostname. Log có +07 nhưng thiếu năm nên timestamp_origin=INFERRED; UTC lần lượt `2026-11-13T02:06:45.781Z` và `.832Z`. TenGigE0/1/0/4, state DOWN/UP và vendor_severity=3 được giữ qua DTO/list/JSON. Không có PRI nên facility/severity vẫn null, severity_label UNKNOWN; không tự dùng vendor_severity để suy mức nghiệp vụ hoặc filter severity trước khi N42-26 chốt mapping.
- Bốn field bổ sung là nullable/default null để tương thích fixture/producer cũ; null nghĩa chưa có dữ liệu, không tự bịa. Quy tắc adapter mặc định đã được sửa tiếp tại mục 10: kế thừa metadata và origin từ event, chỉ suy origin theo cờ cũ khi producer chưa có. Không dùng phép phủ định cờ inferred để bỏ mất trường hợp fallback.
- Fixture ở vòng 01/12 chỉ kiểm tra **expected DTO**, chưa kiểm chứng parser → DTO. Mục 10 bổ sung kiểm thử thật với CiscoAlertEvent/parser hiện có, không sửa parser hoặc model. Lưu các field này trong DB và query API runtime vẫn phải được owner xử lý tại các ticket triển khai; không ALTER DB hoặc suy từ test Python rằng API/DB đã chạy đầu cuối.
- SQL mục 4.3 đọc `events`; test thực thi đúng đoạn SQL tài liệu trên SQLite synthetic với bảng nối không có cột id. Cùng timestamp khác id được phân trang đúng thứ tự, dùng limit+1, không trùng/mất dòng. Đây không phải bằng chứng hiệu năng/TimescaleDB hoặc triển khai endpoint.
- Helper UTC chuyển OverflowError của astimezone thành ValueError để Pydantic trả ValidationError. Hồi quy chuỗi/datetime ở year 1 offset +01 và year 9999 offset -01 cho EventListQuery/EventLocatorQuery, đồng thời ACK/EventView dùng chung helper. Biên UTC min/max và offset chuyển về UTC hợp lệ vẫn được chấp nhận. Không tự clamp thời gian sai thành ngày hợp lệ.

Ca cục bộ `N42-62-CONTRACT-05/06/07`, dependency/expected trong Test Case Specification và RTM. Kết quả chạy thực của vòng này được ghi riêng dưới đây; mục 7/8 là evidence lịch sử. TL/QA sign-off chờ review.

### Evidence thực vòng 01/12

Run **01/12/2026 khoảng 09:29 UTC (16:29 Việt Nam)**, Windows, Python **3.14.3**, Pydantic **2.14.3**, PyYAML **6.0.3**. SHA nền `c0368e779cc0b35712451bcde255ac69b12d953c`; code sửa là working tree chưa commit, không gọi SHA nền là SHA chứa bản sửa. Chỉ synthetic fixture/SQLite in-memory; không kết nối thiết bị hoặc DB dùng chung.

Trước sửa: test hồi quy tái hiện **16 ca UTC OverflowError**, **1 ca SQL sai bảng/cột id**, **1 ca DTO từ chối bốn field XR**. Sau sửa, expected-vs-actual: mẫu DOWN/UP giữ bốn field qua JSON/list và UTC .781/.832 đúng nhãn; adapter giữ metadata rõ ràng, phân biệt ba nguồn thời gian; giá trị metadata sai bị từ chối. SQL đọc events, limit+1 và cursor tách timestamp/id đúng thứ tự qua ba dòng; không trùng/mất dòng. Chuỗi và datetime vượt miền UTC bị ValidationError ở hai query DTO, ACK và EventView; min/max UTC hợp lệ vẫn nhận. Toàn bộ assertion PASS theo lệnh dưới đây, không chứng minh parser hoặc API runtime.

| Lệnh | Actual |
|---|---|
| `python -m pytest tests/test_event_contract.py -q -p no:cacheprovider` | `79 passed in 0.68s`, exit 0 |
| `python -m flake8 app tests tools --count --max-line-length=120 --statistics` | `0`, exit 0 |
| `python -m black --workers 1 --check --line-length 120 app/schemas/event_contract.py tests/test_event_contract.py` | 2 files would be left unchanged, exit 0 |
| `python tools/check_sensitive.py .` | 208 tệp, không phát hiện từ khóa nhạy cảm, exit 0 |
| `git diff --check` | Không lỗi whitespace, exit 0 |

SHA-256 nguồn thực thi:

| File | SHA-256 |
|---|---|
| `app/schemas/event_contract.py` | `704cb926969ac5ad597ab9723eee6954f001ab09c5c98fb83ab44431f1b46fab` |
| `tests/test_event_contract.py` | `ed37ca0a7004e2ac0afef78da1fe895a9ff2f6f3ee093d961b68a9b0b5f4cd55` |
| `docs/openapi-v1.yaml` | `a7e9f6652fa95894c36c91e5867a3636cc9e08bee05e60a5da9951b347fd02aa` |
| `tests/fixtures/contract_v1/event_view_ios_xr.json` | `a358aad1457f5803787fbd7426c3bfdb9e204e94ec890cdfea1ff5323b4edcd9` |

## 10. Review 02/12/2026: adapter mặc định giữ metadata parser

Request Changes TL tại 2c99e2c chỉ ra luồng gọi thật `EventView.from_alert_event(event)` làm mất vendor_severity/interface/state. Các test vòng trước dùng DTO fixture hoặc truyền metadata bằng tay nên không bắt được lỗi này. Ca bổ sung `N42-62-CONTRACT-08` trong Test Case Specification/RTM dùng raw mentor hiện có → parse_cisco_syslog → adapter mặc định → JSON/list.

- Nguyên nhân: keyword metadata mặc định None được gán trực tiếp vào DTO, bỏ qua thuộc tính đã có trên CiscoAlertEvent. Sửa ba ánh xạ để ưu tiên keyword **khác None**, nếu None/bỏ qua thì lấy thuộc tính từ event bằng getattr; base AlertEvent không có thuộc tính đó vẫn nhận null. Kiểm tra `is not None` để giữ mức hãng 0, không dùng truthiness.
- timestamp_origin có sẵn trên producer được giữ nguyên; thiếu/null mới suy từ parse_status/timestamp_inferred theo ba nguồn PARSED/INFERRED/RECEIVED_FALLBACK. Không tự bóc message ở adapter và không thay dữ liệu event nguồn.
- Hai mẫu DOWN/UP chạy qua **parser Cisco thật trên nhánh hiện tại**, không truyền lại metadata thủ công. DTO/JSON/list giữ vendor_severity=3, TenGigE0/1/0/4, state DOWN/UP và origin INFERRED; timestamp, received_at, id và PRI nullable giữ nguyên. Mức hãng 0, nguồn null, explicit origin và ưu tiên override có test riêng; các ca base model/UTC/SQL/raw/batch cũ vẫn chạy.
- Không đổi wire schema, OpenAPI, parser, model hoặc fixture trong vòng này. API và TimescaleDB chưa được kiểm thử đầu cuối. Nhánh còn thiếu commit từ ref origin/main hiện có; chưa tự rebase/commit/push và không coi bản sửa adapter là đã giải quyết yêu cầu đồng bộ main trước merge.

Evidence thực thi vòng này ghi dưới đây, QA/TL sign-off chờ review.

Run **02/12/2026 khoảng 07:05 UTC (14:05 Việt Nam)**, Windows/Python **3.14.3**, Pydantic **2.14.3**. SHA nền thực `45583bbab0b2957275ef871ad8d496af37db6648` trên checkout hiện tại (lịch sử đã khác SHA 2c99e2c trong review TL); thay đổi adapter đang là working tree chưa commit. Nguồn parser/model/test và fixture được hash bên dưới để đối chiếu đúng bản đã chạy.

Trước sửa: **4 test mới FAIL**, gồm raw DOWN/UP mất vendor_severity, None không kế thừa ba field và nguồn vendor_severity=0 bị mất. Sau sửa: raw DOWN/UP qua parser thật → adapter không kwargs → JSON/list giữ đủ ba field và origin; id/timestamp/received_at, PRI null và raw của event giữ nguyên. Keyword khác None override, None kế thừa, nguồn 0/null và explicit origin được giữ; base AlertEvent vẫn đi qua test tương thích cũ. Không có HTTP/DB trong run này.

| Lệnh | Actual |
|---|---|
| `python -m pytest tests/test_event_contract.py tests/parsers/test_cisco.py -q -p no:cacheprovider` | `111 passed in 0.38s`, exit 0 |
| `python -m flake8 app tests tools --count --max-line-length=120 --statistics` | `0`, exit 0 |
| `python -m black --workers 1 --check --line-length 120 app/schemas/event_contract.py tests/test_event_contract.py` | 2 files would be left unchanged, exit 0 |
| `python tools/check_sensitive.py .` | 215 tệp, không phát hiện từ khóa nhạy cảm, exit 0 |
| `git diff --check` | Không lỗi whitespace, exit 0 |

SHA-256 nguồn thực thi (parser/model/fixture chỉ đọc, không sửa trong vòng này):

| File | SHA-256 |
|---|---|
| `app/schemas/event_contract.py` | `699b7850be2d8ab5387f70454055ea219b56200ac822391018be43eba702a1f2` |
| `tests/test_event_contract.py` | `1b73962e6a949705dff633beac6d4604e3134ce570f34dc8bc4c2aeaeeacf169` |
| `app/models/alert_event.py` | `4680bc030cc85516deda829b80008ad5615c9525fa2f811e1f06b1409eb004c3` |
| `app/services/cisco_parser.py` | `60c266feba776fc786455ece108be5186124097ac536fbb272436c3f36db52dc` |
| `tests/parsers/test_cisco.py` | `4a1034b9415a0887b85471a285dc246e910cb16c3a26ad17091dc430d6edd076` |
| `tests/fixtures/contract_v1/event_view_ios_xr.json` | `161ce0e6a042bcdaacae234f9c6f8708bf1db253e26ea41fbfae9352ccd4dd3d` |

