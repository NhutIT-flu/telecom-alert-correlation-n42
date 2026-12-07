# Implementation Plan: BGP Peer Down kéo dài

**Branch**: `004-bgp-peer-down` là nhãn feature do setup-plan trả về, không phải nhánh Git đã tạo. Checkout ứng dụng hiện ở `feature/N42-33-incidents-schema`, có thay đổi chưa commit cần giữ nguyên.
**Date**: 2026-12-03 | **Ticket**: N42-65 | **Spec**: [spec.md](spec.md)

## Summary

Triển khai handler BGP hold-down30 trên engine002, chỉ phát sinh Major sau30 giây quan sát an toàn từ DOWN, hồi phục bởi Established. Cisco IOS XRv lab là profile đầu để kiểm chứng toàn luồng; mọi lý do DOWN cùng chính sách. Mất quan sát không dựng được cần DOWN mới. Không đếm retry/log hoặc tạo worker/timer/bảng riêng.

## Technical Context

**Language/Version**: Python3.12 theo repo; handler thuần, dữ liệu có kiểu theo001.

**Primary Dependencies**: Pydantic2/ruamel.yaml và pytest đã có trong requirements. Registry/worker/scheduler/history/result committer/repository của002 chưa được xem là triển khai. Dùng DB driver chung do engine chọn, không thêm driver riêng cho004. Normalizer Cisco BGP, producer raw-first, identity/time và coverage do nhóm giám sát/BE2 phối hợp N42-62 bàn giao.

**Storage**: PostgreSQL16/TimescaleDB theo storage chung; events.attributes cho nghiệp vụ, rules.definition cho config, rule_group_states cho payload. Evidence locator `(event_id,received_at)`; lifecycle hai chiều và migration20261202 là phụ thuộc chưa kiểm chứng DB dùng chung. Không bảng BGP riêng.

**Testing**: pytest unit metadata/state/deadline/rebuild; integration transaction/lifecycle/CLOSE, Cisco raw→parser→events→engine→alert. Không dùng fixture canonical để thay nghiệm thu parser. Chỉ số kỹ thuật và lệnh dự kiến ở [quickstart](quickstart.md).

**Target Platform**: Backend Docker Compose lab hiện có; Cisco IOS XRv là nguồn lab được chọn, image/version phải ghi trong corpus manifest trước bật. Không truy cập thiết bị production.

**Project Type**: Một handler trạng thái và hợp đồng tích hợp backend; không API/UI điều khiển thiết bị mới.

**Performance Goals**: Đo riêng received→đủ chốt và đủ chốt→hiển thị. Dùng1000 phiên lab,1000 DOWN đồng thời và burst hồi phục để đo scheduler/checkpoint/rebuild; so với mục tiêu thử002 p95≤2s/p99≤5s đoạn sau chốt, chưa SLA. Down deadline30s và reorder3s không nằm trong mục tiêu sau chốt; không hứa alert xuất hiện đúng giây30. Đo peak RSS, serialized payload, DB/WAL, backlog và số kết quả thiếu.

**Constraints**: Handler không IO/ACK/CLOSE, state copy-on-write và commit chung; input có căn cứ, closed bất biến, giới hạn history theo002. Chưa tự bỏ guard hoặc đổi signal từ operator. Revision/config khác không chia sẻ candidate.

**Scale/Scope**: Bản đầu Cisco lab một profile IOS XRv đã kiểm chứng session-level DOWN/Up; nhiều phiên độc lập trên engine chung. Đây là feature tiếp theo của prototype LinkFlap, không ngầm biến phạm vi001/002 thành cam kết triển khai mọi hãng/rule cùng đợt.

## Constitution Check

Pre-design: PASS về thiết kế, không xin ngoại lệ. I/II: chỉ syslog lab, raw/identity/time không sửa. III/V: handler năm thao tác, group riêng và một scheduler chung. IV: schema/version bất biến, enabled=false trước gate. VI: event-time/reorder một lần, coverage cho ACTIVATE và gap yêu cầu DOWN mới; late rebuild bounded. VII/VIII: checkpoint/evidence/history/progress atomic, signal/workflow độc lập, CLOSE chỉ recovered hiện hành. IX/X: giữ nóng WAITING/ACTIVE, eviction có guard, đo RSS/tải toàn luồng.

**Gate triển khai**: đồng bộ N42-65/KB-05/TC-COR-009/RTM sang phạm vi mới và xác nhận contract BE2/BE3/QA; chọn nhánh N42-65 từ nhánh đích đã cập nhật, giữ thay đổi người khác. Không tạo branch/commit/PR hay đổi Jira trong lệnh plan. Gate bật rule: corpus Cisco pass, coverage/identity/time đạt, engine/lifecycle/repository và migration chung được kiểm chứng. Các dependency chưa chạy không phải ngoại lệ constitution hoặc kết quả PASS runtime.

## Project Structure

### Documentation (this feature)

```text
specs/004-bgp-peer-down/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── contracts/bgp-peer-down.md
├── quickstart.md
└── checklists/requirements.md
```

Nguồn shape cập nhật tại001/contracts/normalized-event.md; input guard tại001/contracts/input-disposition.md; coverage chung tại002/engine-design.md. Các tài liệu004 tham chiếu thay vì sao chép schema nguồn.

### Source Code (application repository)

```text
telecom-alert-correlation-n42/
├── app/models/normalized_event.py          # envelope hiện có
├── app/models/rule_config.py               # cần thêm schema handler BGP
├── app/services/parser.py                 # hiện chưa có BGP semantic mapping
├── app/services/rules.yaml                # chỉ thêm BGP disabled sau schema
├── app/handlers/bgp_peer_down.py           # dự kiến, chưa có
├── tests/test_bgp_peer_down.py             # dự kiến
├── tests/test_bgp_peer_down_history.py     # dự kiến
├── tests/test_bgp_peer_down_integration.py # dự kiến
└── tests/fixtures/bgp/                     # dự kiến corpus/manifest lab
```

**Structure Decision**: Typed event fields do normalizer cung cấp; publisher/adapter bổ sung theo module BE2, không sửa DTO AlertEvent để lách schema hoặc viết parser trong handler. Worker/history/store/Lifecycle dùng các module002 dùng chung, không fork riêng cho BGP.

## Phase 0: Research and decisions

[research.md](research.md) ghi quyết định và phương án loại: hold30 thay đếm3, Cisco lab, gap fresh-DOWN, shared history limits, Major numeric3 cho revision này. Research đã đối chiếu code hiện có và reviewer nghiên cứu độc lập; không còn quyết định kiến trúc chưa xử lý. Image/version corpus, kết quả đo tải và adapter vận hành là deliverable triển khai với gate rõ ràng, không giả là đã có.

## Phase 1: Design and contracts

1. [data-model.md](data-model.md): config, phase/candidate, locator, counter/evidence, mapping bảng chung.
2. [contracts/bgp-peer-down.md](contracts/bgp-peer-down.md): adapter, năm thao tác, coverage context, revision replacement, bounded history và correction.
3. [quickstart.md](quickstart.md): kiểm tra tài liệu ngay và kịch bản nghiệm thu ứng dụng sau triển khai.

Thứ tự triển khai để bước tasks sử dụng: đồng bộ baseline/fixture Cisco → core002 dependency → shared context/guard ACTIVATE trong Foundation → input/schema/persistence → state/deadline → lifecycle và chính sách gap riêng BGP → history/restart → kiểm thử toàn luồng → đo tải → xem xét bật rule. Foundation không phụ thuộc US3; task US3 không tạo lại shared guard. Tasks đã được sinh tại [tasks.md](tasks.md), kế hoạch này không phải bằng chứng thực thi.

Sau analyze: event_count giữ tổng locator lịch sử≥1, current counters riêng≥0; reason-only dùng diagnostic type riêng do BE2 xác nhận nhân quả, subscribe bổ sung không đổi state; review resolution chỉ do hệ thống từ rebuild complete/Established tích cực tại frontier theo Lifecycle. Cập nhật nguồn001/002/storage/lifecycle cùng thiết kế004, không nới quyền operator.

**Post-design Constitution Check**: PASS về tính nhất quán tài liệu; không thay đổi constitution. Không thêm bảng, nguồn cấu hình, worker hoặc quyền operator; cập nhật schema/guard tại nguồn sở hữu. CLOSE/new revision/rebuild dùng source DB hiện hành, không ghi workflow từ payload. Cần kiểm chứng gates khi triển khai, không báo design PASS như test ứng dụng đã chạy.
