# Bản đồ code và khung module rule đề xuất

**Ngày đối chiếu:** 2026-11-25. **Ứng dụng:** `C:/Projects/vnpt/telecom-alert-correlation-n42`, Git branch `main`, working tree sạch lúc đọc. Tài liệu này phân biệt **đã có** và **dự kiến**; không thay đổi code ứng dụng. Các hợp đồng trong `n42-ai-kit/docs/INTERFACES.md` còn đề xuất v0.9, cần TL và owner BE1/BE2/BE3 thống nhất trước khi code liên module theo `AGENTS.md`.

## 1. File đã có và vai trò hiện tại

| Đường dẫn trong repo ứng dụng | Hiện trạng xác minh | Liên quan đặc tả |
|---|---|---|
| `app/models/raw_event.py` | RawEvent dataclass với bytes/source_ip/received_at/channel | nhóm dữ liệu/giám sát, đầu tiếp nhận |
| `app/receiver/server.py`, `protocol.py`, `metrics.py` | UDP receiver, queue RAM và số đo tiếp nhận | nhóm giám sát |
| `app/api/ingest.py`, `app/models/ingest.py` | API/file ingest vào queue RAM; phản hồi 201 sau enqueue, chưa sau DB commit | nhóm dữ liệu/giám sát, gap raw-first |
| `app/services/parser.py` | RFC3164 Cisco/Huawei/Linux; fallback và không có interface semantic mapping/Juniper | nhóm giám sát và input 001, gap canonical |
| `app/models/alert_event.py` | AlertEvent UUID, event_timestamp không nullable, parse parsed/fallback, không device_id/interface fields | nhóm dữ liệu/giám sát và input 001, contract hiện khác spec |
| `app/models/rule_config.py`, `app/services/rule_config_loader.py` | Pydantic/YAML rule catalog và kiểm tra cấu hình | 002/003, có thể tái sử dụng sau mapping |
| `app/services/rules.yaml` | 3 rule mẫu LinkFlap/PSU/BGP đều disabled; LinkFlap group_by hostname/interface | 003, không phải handler đã chạy |
| `app/main.py` | Nạp catalog trong FastAPI lifespan; chưa có worker tương quan tách riêng | 002 |
| `app/store/__init__.py` | Placeholder, chưa có repository | nhóm dữ liệu/engine 002 |
| `docker/init-db.sql` | Chỉ tạo extension TimescaleDB và DB SonarQube, chưa tạo các bảng ứng dụng | nhóm dữ liệu |
| `frontend/src/pages/CorrelationAlertsPage.tsx`, `src/types/alert.ts`, `src/services/` | UI/type/service frontend hiện có; cần đối chiếu API thật | nhóm vòng đời/giám sát |
| `tests/test_rules_config.py`, `test_rule_startup.py` | Test catalog/startup, không kiểm tra correlation/LinkFlap runtime | 002/003 |
| `tests/test_api_ingest.py`, `test_parser.py`, `test_udp_ingestion.py` | Test đầu vào hiện hành, chưa chứng minh raw DB commit hoặc canonical Juniper | nhóm dữ liệu/giám sát và input 001 |

Stack thực tế: Python 3.12 (pyproject/requirements), FastAPI/Pydantic v2, ruamel.yaml, pytest; PostgreSQL 16/TimescaleDB qua Docker Compose; frontend React 19/Vite. Chưa thấy PostgreSQL application repository/driver trong requirements hoặc migration các bảng của nhóm dữ liệu. Code đã có nhiều hơn mô tả baseline W1 trong README/AGENTS; cần cập nhật trạng thái tài liệu repo theo ticket, không coi các module còn thiếu là đã hoàn thành.

## 2. Các bất đồng contract cần leader và owner quyết định

| Chủ đề | Code hiện có | Thiết kế rule và hợp đồng ngoài module | Quyết định trước code phụ thuộc |
|---|---|---|---|
| ID raw và event | AlertEvent UUID tạo khi parse; API ingest UUID khi enqueue | Lưu `raw_syslogs.raw_id UUID` khi tiếp nhận; locator `(event_id,event_received_at)` cùng NULL hoặc cùng FK tới `events(id,received_at)` khi upstream xác nhận trùng. Raw pending/failed chưa có event; rule nhận event UUID và received_at. | BE1/BE2/TL triển khai mapping ID/API và migration hypertable theo contract đã chốt |
| Trạng thái parse | parsed/fallback; fallback event_timestamp=received_at | pending/success/partial/failed; unknown time=NULL và guard | BE2/TL chốt adapter/version, không coi fallback time là giờ thiết bị |
| Giao nhận | `Pipeline.subscribe` v0.9; queue RAM hiện tại | Worker tự polling event đã commit | TL/BE1/BE2/BE3 chốt migration; không nối handler trực tiếp vào queue chưa bền vững rồi tuyên bố đạt spec |
| Field LinkFlap | YAML hostname/interface/link_state, match Cisco mnemonic | device_id/interface_name/interface_state/interface_layer, hãng dùng chung | BE2/BE3 chốt canonical mapping; không bật rule hiện tại khi thiếu các field đó |
| Hãng lab | Parser Cisco/Huawei/Linux | Cisco/Juniper cho fixture đầu nhóm giám sát và input 001 | TL/BE2 xác định scope parser và fixture Juniper; không ghi là đã hỗ trợ |
| Cấu hình | rule_id/window/threshold/group_by/match/count/action | rules revision/handler_key/definition/recovery/outcome | BE3/TL chọn versioned migration/adapter; không sửa YAML mẫu âm thầm |
| DB/lifecycle | Chưa có bảng/alert API/worker | Chín bảng theo nhóm dữ liệu, hai chiều vòng đời, receipt/checkpoint/guard | BE2/BE3/TL chốt migration, owner và thứ tự triển khai |
| Biên bản họp: tên bảng/target_ip/đầy đủ | Tài liệu repo đề xuất `alert_events`/`grouped_incidents`, model chưa có target_ip, fallback điền giá trị thay | Tên logic `events`/`alerts`, raw-first, partial/diagnostic theo từng rule | Xem [đối chiếu chi tiết](../external-interfaces/storage.md); exact tên vật lý và nơi lưu target_ip cần TL/BE2/BE3 chốt |
| Ingest API | `/api/v1/events/ingest`, `/import-file` | nhóm giám sát nêu surface dự kiến `/ingest/events`, `/ingest/files` | BE1/TL xác nhận route chính thức, giữ contract FE/QA |

Đây là các khác biệt giữa thiết kế và baseline ứng dụng. Tách dữ liệu raw/event thuộc kế hoạch prototype. Gộp bản gửi lại đã xác minh thuộc [nhóm giám sát](../external-interfaces/monitoring.md).

## 3. Khung file cho task module rule (chưa tạo)

```text
app/
├── models/correlation_event.py    # projection có kiểu của 001
├── services/
│   ├── rule_config_loader.py       # loader hiện có
│   ├── rules.yaml                  # giữ disabled tới khi contract được duyệt
│   ├── handler_contract.py         # metadata, state/context, năm thao tác
│   ├── rule_registry.py            # revision và owner
│   ├── rule_dispatcher.py          # candidate/group key
│   ├── source_scheduler.py         # watermark/deadline
│   ├── correlation_history.py      # bounded history/rebuild
│   ├── input_disposition.py        # 001: quyết định theo từng rule
│   ├── input_guard.py              # 001: phạm vi chặn timer
│   ├── input_metrics.py            # 001: event/disposition/guard metrics
│   ├── group_owner.py              # tuần tự hóa nhóm
│   ├── state_cache.py              # checkpoint/cold-load
│   ├── cleanup_manager.py          # prune/evict
│   ├── revision_owner.py           # owner xuyên revision
│   ├── result_committer.py         # tích hợp lifecycle
│   └── correlation_metrics.py      # quan sát engine
├── workers/correlation.py          # poll, lock, batch receipt/retry/commit
├── handlers/link_flap.py           # rule nghiệp vụ đầu
└── store/correlation_receipts.py   # 001: receipt/diagnostic theo schema nhóm dữ liệu
tests/
├── test_rule_registry.py
├── test_worker_retry.py
├── test_link_flap_detection.py
└── performance/                 # workload/độ trễ/truy vấn guard
```

Đây là **đường dẫn kế hoạch trong tasks.md của nhóm dữ liệu/engine 002/003**, chưa xác nhận code ứng dụng đã tạo các file. Có thể điều chỉnh khi đối chiếu checkout thực tế, nhưng phải cập nhật đồng thời tasks và giữ ranh giới logic/transaction. Worker chạy như tiến trình riêng, không nhân state khi FastAPI có nhiều process; entrypoint và DB driver phải chốt theo repo/ticket. Thiết kế cũ dùng `app/correlation/*` chỉ là phác thảo trước khi tạo tasks, không là hai cấu trúc triển khai song song.

## 4. Thứ tự tích hợp đề xuất

1. TL/BE2/BE3 duyệt contract event, ID, thời gian, scope, field interface và nguồn cấu hình; cập nhật tài liệu interface/Jira/RTM theo quy trình repo.
2. BE1/BE2 hoàn thiện raw commit, canonical parser, persistence/migration và khả năng tra event pending. Đừng để phản hồi enqueue bị hiểu là DB accepted.
3. BE3 làm adapter/projection có kiểu, registry/dispatcher rồi LinkFlap handler trên fixture; sau đó worker receipt/checkpoint/lifecycle/timer/guard, test restart và tải.
4. FE đấu nối API cảnh báo/health thực tế sau khi backend công bố contract; QA đối chiếu C/LF/I cases và số đo.

Repo `AGENTS.md` và `n42-ai-kit/AGENTS.md` yêu cầu ticket, owner, acceptance/test case và RTM trước khi code thay đổi hành vi. Tài liệu này không tạo file ứng dụng hoặc tự nhận ticket/branch/PR.
