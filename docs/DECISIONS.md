# Nhật ký quyết định kỹ thuật (Decision Log)

> Theo Quy định vận hành nhóm mục D.4: mọi quyết định ghi trong ngày ra quyết định.  
> Khung: Hoàn cảnh - Các phương án - Quyết định - Người quyết - Ngày.  

| # | Ngày | Hoàn cảnh | Các phương án xét | Quyết định | Người quyết |
|---|------|-----------|-------------------|-----------|-------------|
| 1 | 29/10/2026 | Stack chính (mục 1.5 bản đề xuất) | Java/Spring vs Python (FastAPI) + React | Đã chốt: Python (FastAPI + asyncio + Pydantic + TimescaleDB) + React (Vite) | Cả nhóm + Trưởng nhóm |
| 2 | 29/10/2026 | Port syslog lab | 514 (cần root) / 5514 | 5514 (lab an toàn, cấu hình được) | Trưởng nhóm |
| 3 | 30/10/2026 | Lưu trữ giai đoạn đầu | In-memory / TimescaleDB ngay | In-memory W1-W4, chuyển TimescaleDB W5-W6 | Trưởng nhóm |
| 4 | 31/10/2026 | Bộ parser định dạng đầu tiên | Cisco / Huawei / Linux rsyslog | Chốt parser đa vendor: Cisco IOS/Nexus, Huawei NE40E/VRP, Fortinet | BE2 + Trưởng nhóm |
| 5 | 03/11/2026 | Tái cơ cấu phân vai nhóm N4.2 để tối ưu hóa quản trị & vận hành | Giữ nguyên cơ cấu cũ vs Tái cơ cấu theo năng lực thế mạnh | **Chính thức:**<br>1. **Phạm Minh Nhựt**: Đảm nhiệm **Team Leader / PM & Quản trị Jira, Confluence, Quy trình**.<br>2. **Nguyễn Duy Minh**: Đảm nhiệm **Backend Engineer 3 (BE3)** phụ trách M5/M6.<br>3. **Ngô Châu Kiệt**: Đảm nhiệm **QA Lead** phụ trách M8 (Test Tooling, Đo kiểm 1.000 msg/s). | Cả nhóm thống nhất |
| 6 | 03/11/2026 | Cần một baseline chung cho lịch, KPI và báo cáo nghiệm thu | Giữ các cách ghi rời rạc vs hợp nhất tiêu chí hiện có | **Baseline tài liệu:** W1=01–07/11; W2=08–14/11; Daily trước 18:00, leader tổng hợp 19:00–19:15; W12 là checkpoint luật 70%; W13 nghiệm thu luật ≥90% và tải ≥1.000 msg/s trong 1 giờ. Chi tiết ở `ACCEPTANCE_CRITERIA.md`. | Team Leader + QA Lead |

| 7 | 07/11/2026 | Rà soát trạng thái CI theo ảnh cây thư mục và xác nhận của chủ dự án | Ghi workflow như hiện hành vs phân biệt cấu trúc dự kiến và trạng thái repo | Repo hiện chưa có `.github/workflows/ci.yml`; cây thư mục trong ảnh là cấu trúc dự kiến. QA Lead sẽ triển khai pipeline; tài liệu chỉ ghi CI hoạt động sau khi có YAML và run evidence. Required checks/branch protection phải xác minh riêng. | Chủ dự án xác nhận |
| 8 | 09/11/2026 | Năm đầu việc thiếu trong Jira cần được lên lịch theo dependency và checkpoint | Giữ toàn bộ ở backlog vs xếp provisional để làm rõ thứ tự phụ thuộc | Xếp `N42-62` vào S1 vì chặn `N42-14`; `N42-64/65/66` vào S4 để còn thời gian tích hợp/kiểm chứng trước W12; `N42-63` vào S6 sau `N42-34` (S3) và `N42-46` (S5). Đây là kế hoạch tạm: tất cả vẫn `To Do`, chưa estimate; trước khi cam kết, team phải refinement và đánh giá lại capacity. Không đổi status/estimate hoặc tự xác nhận hoàn thành. | Team Leader; chờ team refinement |

## Mẫu thêm dòng mới

### Xác nhận đổi tên bảng N42-16 ngày 30/11/2026

Chủ task BE2 xác nhận trong phiên làm việc rằng phần đổi tên bảng do BE3 đề xuất đã được chốt và yêu cầu thực hiện: `alert_events` (sự kiện) -> `events`, `incidents` -> `alerts`, `incident_events` -> `alert_events` (bảng nối). Phạm vi lần sửa này chỉ đổi tên ba bảng; giữ model `AlertEvent`, UUID, locator `(id,event_timestamp)`, hypertable, tên cột/index/constraint và quan hệ hiện có. Không suy xác nhận cho toàn bộ schema 8 bảng/ID BIGINT/raw-first trong tài liệu BE3. Script chuyển đổi được kiểm chứng trên lab riêng; chưa áp DB dùng chung. Chi tiết lịch sử: [N42-16_DESIGN.md](N42-16_DESIGN.md). Nguồn xác nhận là chủ task, không tự ghi thêm chữ ký TL hoặc trạng thái Jira/PR.

### Thiết kế lưu trữ v2 ngày 01/12/2026

Theo yêu cầu người phụ trách task, thiết kế đích được chốt theo `specs/external-interfaces/storage.md`: TimescaleDB, UUID, hypertable `events` phân vùng `received_at`, FK locator tổ hợp, raw-first, evidence correction có lý do, FK xóa RESTRICT và chưa bật retention tự động. Đây là quyết định mới thay thế baseline vật lý N42-16 cho triển khai tiếp theo; chưa suy ra đã áp DB dùng chung hoặc đã được BE2/TL phê duyệt độc lập. Chi tiết schema hiện hành và kiểm chứng ở [N42_STORAGE_V2.md](N42_STORAGE_V2.md).

### Đồng bộ tên model `Event` theo bảng DB `events` ngày 16/12/2026

Theo xác nhận phê duyệt của Technical Lead ngày 16/12/2026 (tổng hợp đồng bộ giữa N42-23 / PR #53 và N42-67 / PR #54), model cơ sở `AlertEvent` được đổi tên chuẩn thành `Event` (`app/models/event.py`) để thống nhất với tên bảng DB `events`. Quyết định này thay thế phần ghi chú ngày 30/11/2026 trước đó vốn tạm giữ tên `AlertEvent` (lưu ý: biên bản họp 02/12 và 04/12 không chứa nội dung phê duyệt đổi tên model; hợp đồng Confluence phiên bản 23 cần cập nhật đồng bộ theo quyết định này). Các lớp con chuyên biệt theo hãng (`CiscoAlertEvent(Event)`, `JuniperAlertEvent(Event)`) và tên phương thức `to_alert_event()` / `EventView.from_alert_event()` giữ nguyên. Trong giai đoạn chuyển tiếp, `app/models/alert_event.py` được giữ làm shim deprecated với alias `AlertEvent = Event` (`AlertEvent is Event`) và chỉ xóa sau khi toàn repo cập nhật xong và có thông báo cho các module liên quan.

### Kết thúc giai đoạn chuyển tiếp và loại bỏ `app/models/alert_event.py` ngày 21/12/2026 (PR #65)

Thực hiện bước hoàn tất cho quyết định đổi tên model ngày 16/12/2026: toàn bộ các import còn sót trong pipeline (`app/pipeline/bgp_mapping.py`, `app/pipeline/storage_mapping.py`) được chuyển sang `Event` (`app/models/event.py`), đồng thời chính thức loại bỏ module shim deprecated `app/models/alert_event.py` và alias `AlertEvent` khỏi `app/models/__init__.py`. Các lớp con chuyên biệt theo hãng (`CiscoAlertEvent(Event)`, `JuniperAlertEvent(Event)`) và các phương thức hiện hành (`to_alert_event()`, `EventView.from_alert_event()`) tiếp tục giữ nguyên. Cả 3 thành viên BE (Long - BE1, Thành - BE2, Minh - BE3) đã xác nhận các nhánh đang phát triển đều chuyển sang import `Event` trước khi merge PR #65 vào `main`.

| # | Ngày | Hoàn cảnh | Các phương án xét | Quyết định | Người quyết |
|---|------|-----------|-------------------|-----------|-------------|
|   |      |           |                   |           |             |
