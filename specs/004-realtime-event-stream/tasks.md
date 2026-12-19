# Danh sách công việc: Phát syslog đã xử lý realtime tới frontend

**Input**: [spec.md](spec.md), [plan.md](plan.md)  
**Trạng thái**: Prototype đã triển khai một phần; checkbox bên dưới theo dõi phần còn thiếu, xem contract/plan để biết hành vi hiện có.

## Phase 1: Chuẩn bị và hợp đồng

- [x] T001 Đối chiếu `EventView`, REST list cursor `(effective_ts,received_at,id)` và filter `from/to/hostname/severity/vendor` trong `app/schemas/event_contract.py`, `app/api/events.py`, `app/store/event_read.py`; ghi kết quả vào `specs/004-realtime-event-stream/plan.md`.
- [x] T002 [P] Chốt frame SSE `ready`/`events`/`reset`, stream cursor `publish_sequence`, heartbeat và các header trong `specs/004-realtime-event-stream/contracts/event-stream.md`.
- [ ] T003 [P] Ghi cấu hình batch flush/count/bytes, heartbeat, subscriber queue limit ban đầu và quy trình đo p95 vào `specs/004-realtime-event-stream/quickstart.md`; đo burst thực tế tại T018.
- [ ] T004 Xác nhận FE auth, process topology, retention outbox và opt-in config trong `specs/004-realtime-event-stream/plan.md`.

## Phase 2: Nền tảng stream

- [x] T005 Thiết kế migration outbox locator và counter có row lock, ghi cùng transaction event trong `docker/migrations/` và `app/store/normalization.py`; đối chiếu với DB lab trước khi áp dụng.
- [ ] T006 Tạo hub asyncio có subscribe/unsubscribe, batch giới hạn item/byte, queue riêng bounded và control reset trong `app/pipeline/event_stream_hub.py`.
- [ ] T007 Quản lý start/stop hub theo FastAPI lifespan và đảm bảo cleanup khi client disconnect trong `app/main.py`.
- [ ] T008 Viết kiểm thử hub cho fan-out, batch ordering, unsubscribe và slow subscriber reset trong `tests/test_event_stream_hub.py`.

## Phase 3: User Story 1 — FE nhận event đã commit (P1)

**Independent test**: Event hợp lệ đã commit được phát một lần với EventView; parse failed, duplicate receipt và commit failure không phát.

- [ ] T009 [P] [US1] Viết kiểm thử tích hợp publish-after-commit và không phát parse failure/duplicate trong `tests/test_event_stream_integration.py`.
- [ ] T010 [US1] Hoàn thiện đường publish sau commit từ `app/store/normalization.py` và `app/pipeline/runtime.py`; hiện outbox được poll sau commit, chưa có callback runtime.
- [x] T011 [US1] Thêm endpoint SSE opt-in, filter validation, serialize EventView, heartbeat và response headers trong `app/api/event_stream.py`.
- [ ] T012 [US1] Quản lý stream hub trong `app/main.py` theo lifespan; router đã opt-in nhưng hub chưa triển khai.
- [ ] T013 [US1] Kiểm thử API stream về status/header/frame/filter/disconnect trong `tests/test_event_stream_api.py`.
- [x] T014 [US1] Tạo hướng dẫn gửi syslog, mở SSE và đối chiếu event payload trong `specs/004-realtime-event-stream/quickstart.md`.

## Phase 4: User Story 2 — Burst, batching và backpressure (P1)

**Independent test**: Burst vài nghìn event không tạo request theo event; queue từng FE bị giới hạn; slow subscriber không chặn commit và được reset có kiểm soát.

- [ ] T015 [US2] Kiểm thử giới hạn batch bytes/items và reset subscriber chậm trong `tests/test_event_stream_hub.py`.
- [ ] T016 [US2] Bổ sung cấu hình giới hạn batch, buffer và subscriber trong `app/pipeline/event_stream_hub.py` và `app/main.py`.
- [ ] T017 [US2] Thêm metric kết nối, số frame/item, batch bytes, queue depth, reset và lỗi gửi trong `app/pipeline/event_stream_hub.py`.
- [ ] T018 [US2] Thực hiện burst lab và ghi kết quả latency/backlog, điều chỉnh giá trị mặc định trong `specs/004-realtime-event-stream/quickstart.md`.

## Phase 5: User Story 3 — Reconnect và catch-up không mất event (P1)

**Independent test**: Ngắt SSE giữa burst, reconnect/catch-up từ cursor cuối, tập FE khớp DB và không có event trùng theo ID.

- [ ] T019 [P] [US3] Kiểm thử stream cursor exclusive, event commit muộn với `received_at` cũ, filter mismatch, cursor expired và catch-up phân trang trong `tests/test_event_stream_api.py`.
- [x] T020 [US3] Cung cấp REST catch-up `after=<stream-cursor>` từ outbox theo `publish_sequence`, trả `next_after`, giữ REST list cursor hiện tại trong `app/api/events.py` và `app/store/event_stream.py`.
- [x] T021 [US3] Mở SSE trước snapshot, xử lý `ready`, buffer batch, reconnect và cleanup trong `C:/Projects/vnpt/device-auth-test-ui/app.js`.
- [x] T022 [US3] Nối proxy SSE/catch-up, batch apply, dedupe và giới hạn số dòng trong `C:/Projects/vnpt/device-auth-test-ui/server.py`, `app.js` và `index.html`.
- [ ] T023 [US3] Kiểm thử đổi filter, reconnect, overlap REST/SSE và đóng trang trong `tests/test_event_stream_api.py` và UI test độc lập `C:/Projects/vnpt/device-auth-test-ui/`.

## Phase 6: Hoàn thiện và triển khai lab

- [ ] T024 Cập nhật OpenAPI/docs endpoint stream, query filters, EventView, errors và auth trong `docs/openapi-v1.yaml` cùng tài liệu API liên quan.
- [ ] T025 Kiểm tra cấu hình reverse proxy buffering/timeout và hướng dẫn vận hành SSE trong `specs/004-realtime-event-stream/quickstart.md`.
- [ ] T026 Chạy kiểm thử backend/UI test và smoke test lab theo `specs/004-realtime-event-stream/quickstart.md`; ghi rõ p95, throughput, reconnect và reset.
- [ ] T027 Bật stream trong cấu hình lab sau khi auth, cursor catch-up và giới hạn tải được xác nhận trong `docker-compose.pipeline.yml`.
- [x] T028 Cập nhật trạng thái as-built của event/alert SSE, cursor, reconnect, retention và giới hạn prototype trong spec, contract, plan, quickstart và tài liệu kiến trúc (2026-12-16).

## Dependencies

- Setup/hợp đồng (T001–T004) trước khi chốt implementation cursor, field và config.
- Nền tảng (T005–T008) chặn các story; migration outbox T005 cần xác nhận trên DB lab trước khi bật.
- US1 sau nền tảng; US2 phụ thuộc hub và US1; US3 phụ thuộc cursor REST và stream API.
- T024–T027 sau khi các story liên quan được tích hợp; bật lab cuối cùng sau kiểm chứng.

Thứ tự đề xuất: `Setup → Foundational → US1 → US2 → US3 → Polish/Lab`.

## Parallel execution

- T002 và T003 có thể làm song song sau khi xác nhận EventView tại T001.
- T008 có thể chuẩn bị độc lập với việc dựng endpoint sau khi interface hub T005–T006 được thống nhất.
- Trong US1, T009 viết test contract và T011 dựng endpoint có thể tiến hành song song sau khi T002 chốt frame; T010 tích hợp runtime cần hub sẵn sàng.
- Trong US3, T019 test cursor backend và T021 UI test có thể tiến hành song song khi contract catch-up đã chốt.

## Implementation strategy

MVP là US1: một backend instance, outbox transactionally serialized, EventView đầy đủ, SSE sau commit và heartbeat. UI test hiển thị event mới ở US3; hoàn tất US2 và US3 trước khi coi realtime đủ tin cậy cho prototype tải burst. Chưa bật mặc định hoặc scale nhiều instance trước khi chốt auth, cursor và phép đo tải.

## Kiểm tra format

Task ID tuần tự T001–T027; mọi task dùng checkbox, task ID, đường dẫn đích; task story có nhãn `[US1]`/`[US2]`/`[US3]`; `[P]` chỉ dùng cho công việc độc lập.

