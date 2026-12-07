# Implementation Plan: Điều phối và tương quan rule

**Branch**: `002-rule-engine` là nhãn feature từ setup-plan, chưa xác nhận nhánh Git | **Date**: 2026-11-25 | **Spec**: [spec.md](spec.md)

**Input**: Đặc tả hiện có và các tài liệu thiết kế liên quan. Bản plan phục vụ leader review; chưa triển khai ứng dụng.

## Summary

một worker, registry/dispatcher, handler contract, batch/checkpoint/receipt, coverage và cleanup. Phương án chi tiết ở [engine-design.md](engine-design.md); plan này xác định ranh giới, phụ thuộc, contract và cách kiểm chứng, không lặp lại toàn bộ thuật toán/schema.

## Technical Context

**Language/Version**: Python 3.12; ruamel.yaml/Pydantic đang dùng cho config, worker chưa có.

**Primary Dependencies**: Python worker + PostgreSQL trong Docker Compose theo [thiết kế database đã chốt](../external-interfaces/storage.md); FastAPI chỉ đọc/điều khiển qua nhóm giám sát. FastAPI/Pydantic/ruamel.yaml theo repo đã xác minh. DB driver/repository Python, migration và tín hiệu coverage/backlog cần đối chiếu với các nhóm sở hữu trước tích hợp.

**Storage**: PostgreSQL/TimescaleDB, theo [nhóm dữ liệu](../external-interfaces/storage.md); `events.id` là UUID, hypertable phân vùng theo `received_at`, raw/evidence/checkpoint dùng FK locator `(event_id,event_received_at)`. Engine chỉ đọc `events`, `rules`, `rule_group_states`, alerts/evidence/history và `pipeline_runtime_status`; không truy vấn raw.

**Testing**: pytest có test config/startup; chưa có test worker/handler/correlation.

**Target Platform**: Docker Compose lab hiện có PostgreSQL 16/TimescaleDB image; Jenkins/CI files hiện có. Chưa khẳng định môi trường đã chạy.

**Project Type**: module backend trong hệ thống giám sát syslog.

**Performance Goals**: C01–C48 và các phép đo trong bảng prototype bên dưới.

**Constraints**: LinkFlap là rule nghiệp vụ đầu; multi-rule bằng handler thử; guard 001 bền vững trước timer. Không dùng dữ liệu production/secret trong fixture. Chỉ số đã đo phải tách khỏi ước lượng/mục tiêu.

**Scale/Scope**: Prototype để trình duyệt; một worker tương quan, một rule nghiệp vụ LinkFlap đầu tiên.

## Quyết định và giá trị thử của prototype

| Nội dung | Trạng thái | Nơi cập nhật chi tiết |
|---|---|---|
| LinkFlap là rule nghiệp vụ đầu tiên. Dùng handler thử để kiểm chứng nhiều rule. Cisco XRv là thiết bị lab dự kiến. | Phạm vi prototype trong bản thiết kế Draft. | [LinkFlap 003](../003-link-flap/link-flap-design.md), [mẫu đầu vào 001](../001-correlation-input/contracts/normalized-event.md) |
| Lượt nhận raw và sự kiện chuẩn hóa có liên kết truy vết | Tách bảng; nhiều raw đã được upstream xác nhận trùng có thể tham chiếu một event. Rule chỉ xét event. Cảnh báo bão syslog ngoài phạm vi hiện tại. | [nhóm dữ liệu](../external-interfaces/storage.md), [nhóm giám sát](../external-interfaces/monitoring.md), [ranh giới tải đầu thu](engine-design.md#19-ranh-giới-với-cảnh-báo-tải-đầu-thu) |
| Một worker tương quan, cấu hình file có phiên bản, checkpoint PostgreSQL | Phương án thiết kế bản đầu. | [Kiến trúc engine](engine-design.md#1-phương-án-và-phạm-vi) |
| Đệm sắp thứ tự 3 giây | Giá trị prototype áp một lần ở engine; mốc chốt còn phụ thuộc `safe_received_through`, backlog/gap và `clock_margin_ms` nguồn đã xác minh. | [Đệm](engine-design.md#121-đệm-và-mốc-chốt), [điều kiện chốt](engine-design.md#152-tiến-mốc-chốt) |
| Cleanup mỗi 5 giây, idle 60 giây | Mặc định đề xuất của engine. | [Chính sách dọn](engine-design.md#81-chính-sách-và-phạm-vi) |
| Poll 200 ms, batch tối đa 500, retry tối đa 5 lần | Giá trị thử của worker. | [Ngân sách khởi động](engine-design.md#181-ngân-sách-khởi-động) |
| Giao diện poll 1 giây, health heartbeat 1 giây và stale 3 giây | Giá trị thử của tích hợp. | [nhóm giám sát](../external-interfaces/monitoring.md) |
| Ngưỡng, khoảng yên và tải riêng của LinkFlap | Theo thiết kế rule 003. | [Cấu hình và thuật toán](../003-link-flap/link-flap-design.md#2-đăng-ký-và-cấu-hình), [bài tải LinkFlap](../003-link-flap/link-flap-design.md#6-mô-hình-tải-và-tài-nguyên) |
| p95 2 giây, p99 5 giây từ đủ chốt đến hiển thị trên tải lab | Mục tiêu thử đề xuất, chưa đo và chưa thành SLA. | [Cách đo](engine-design.md#10-quan-sát-và-nghiệm-thu) |

## Constitution Check

*GATE trước Phase 0 và sau Phase 1: PASS cho bản thiết kế; không phát hiện ngoại lệ cần sửa constitution.*

- III–X: state theo nhóm, giờ nguồn, atomic commit, fail-stop, giới hạn tài nguyên, không timer/interface.
- Các nguyên tắc còn lại vẫn áp dụng: không tự cấu hình/khắc phục thiết bị; phân quyền rõ; không ghi kết quả dở hoặc mất syslog đã lưu; không sửa lịch sử closed.
- Governance: application repo đã xác minh trên branch main sạch; docs spec nằm ở thư mục cha ngoài repo. Chưa có ticket N42 cụ thể cho implementation này; plan không tạo branch/commit/PR.

## Project Structure

### Documentation (this feature)

```text
specs/002-rule-engine/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── engine-design.md
├── contracts/
│   └── handler-worker.md
└── quickstart.md
```

`tasks.md` thuộc bước $speckit-tasks, không tạo trong plan.

### Source Code (application repository)

```text
telecom-alert-correlation-n42/
├── app/models/rule_config.py        # Pydantic config rule hiện có
├── app/services/rule_config_loader.py
├── app/services/rules.yaml          # 3 rule mẫu đều disabled
├── app/main.py                      # Nạp catalog trong FastAPI lifespan
├── app/models/alert_event.py        # Event hiện tại, khác projection của nhóm giám sát và input 001
├── app/store/__init__.py            # Chưa có DB repository
├── tests/test_rules_config.py
└── tests/test_rule_startup.py
```

**Structure Decision**: Chưa có dispatcher, worker, handler LinkFlap, checkpoint, scheduler hoặc CleanupManager. [Bản đồ code và file dự kiến](codebase-mapping.md) chỉ rõ khung module đề xuất; không tạo implementation trước khi ticket/contract được TL và owner duyệt. Startup catalog hiện ở FastAPI; worker riêng đòi bước tách có kế hoạch.

## Phase 0: Research and decisions

[research.md](research.md) ghi Decision/Rationale/Alternatives và các rủi ro chưa đo. Không còn NEEDS CLARIFICATION bắt buộc cho phương án thiết kế; runtime Python 3.12, CI files và repo path đã xác minh; DB driver, contract chéo nhóm và ngưỡng lab còn phải quyết định trước implementation.

## Phase 1: Design and contracts

- [data-model.md](data-model.md) ánh xạ entity, validation và transition của feature; tham chiếu schema nguồn nhóm dữ liệu, không tạo bảng song song.
- [engine-design.md](engine-design.md) là thiết kế kỹ thuật nguồn sở hữu.
- [contracts/](contracts/handler-worker.md) ghi giao tiếp với module khác.
- [quickstart.md](quickstart.md) phân biệt lệnh kiểm tra tài liệu chạy được ngay và tình huống nghiệm thu ứng dụng sau triển khai.

**Post-design Constitution Check**: PASS; contract không đổi nguồn sở hữu của nhóm dữ liệu, nhóm vòng đời và feature 001, không biến mục tiêu thử thành SLA. Nếu leader thay phạm vi, cập nhật spec/design/plan trước tasks.

## Complexity Tracking

Không có vi phạm constitution. Phụ thuộc chính: nhóm dữ liệu sở hữu state/progress, nhóm vòng đời áp kết luận, LinkFlap 003, nhóm giám sát cung cấp health, feature 001 sở hữu input. Những tối ưu như bảng riêng, broker, nhiều worker hoặc index JSONB đại trà chỉ xét sau đo và review riêng.
