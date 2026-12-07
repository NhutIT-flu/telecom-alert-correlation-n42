# Contract v1: Sự kiện chuẩn hóa đưa vào engine

Module chuẩn hóa của nhóm giám sát lưu sự kiện vào kho bền vững. Worker 002 đọc sự kiện đã commit và dựng bản chiếu cho dispatcher và handler.

Hợp đồng này sở hữu shape bàn giao. Raw và trạng thái parse nằm trong `raw_syslogs`; locator `(event_id,event_received_at)` liên kết nhiều lượt nhận đã xác nhận trùng tới một event. Các cột lưu raw, biểu diễn thời gian gốc `event_time_raw` và metadata để truy vết thuộc [nhóm dữ liệu](../../external-interfaces/storage.md).

## Ba mức yêu cầu dữ liệu

| Mức | Bắt buộc | Có thể thiếu |
|---|---|---|
| Lưu lượt nhận | `raw_id` do hệ thống cấp, nội dung nguyên bản nhận được, `received_at`, `ingest_source` (`udp`/`api`/`file`), `correlation_scope` | `event_id`, thiết bị, loại sự kiện, giờ phát sinh và field nghiệp vụ. |
| Bàn giao vào engine | `event_id`, `received_at`, `correlation_scope`, `time_status`, object `fields`, `normalization_schema_version`, `parser_revision` | `event_type`, `device_id`, `event_time` có thể là `NULL`. Field nghiệp vụ chưa biết vắng mặt trong `fields`. |
| Gọi handler | Loại sự kiện, phạm vi, khóa nhóm, field và yêu cầu thời gian do rule khai báo. Với LinkFlap, xem [hợp đồng 003](../../003-link-flap/contracts/link-flap.md). | Field ngoài yêu cầu của rule, ví dụ `target_ip` đối với LinkFlap. |

Parser ghi `raw_syslogs.parse_status=partial` kèm lý do khi bản tin chuẩn hóa được một phần và còn thiếu dữ kiện cần thiết cho loại sự kiện. Event được tạo cùng giao dịch đổi parse status, có trạng thái chuẩn hóa `success`/`partial` để worker chọn mà không đọc raw. Dispatcher kiểm tra riêng từng rule, kể cả khi nhận bản tin `partial`.

## Eligibility

- Worker chỉ chọn `events` đã commit có trạng thái chuẩn hóa `success`/`partial`, `correlation_status=pending`, schema version hợp lệ và scope live hoặc replay được phép. `events.id UUID` là định danh xử lý/retry; `(id,received_at)` là locator vật lý cho FK bằng chứng và checkpoint trên TimescaleDB. `raw_id` là liên kết truy vết thuộc upstream, không là điều kiện join của rule. Search-only lịch sử không tự được chọn.
- Event có thời gian chưa đủ chốt vẫn pending. Event thiếu thời gian dùng được được phân loại diagnostic/guard, không treo mãi trong heap và không giả giờ nhận là giờ nguồn.
- Producer không đặt hộ định danh, giờ nhận, correlation_status, scope quyền hoặc actor. `raw_id` đã commit trước chuẩn hóa. Raw pending/failed chưa có event nên không tạo bản chiếu; nhóm tiếp nhận/chuẩn hóa phản ánh tình trạng đó qua coverage/backlog. Worker không đọc raw mà dùng tín hiệu coverage/backlog trước timer.
- `event_id` mới được bàn giao khi tạo event. Worker không nhận lại event đã hoàn tất chỉ vì upstream gắn thêm raw; việc nhận diện trùng và quản lý liên kết raw–event thuộc nhóm tiếp nhận/chuẩn hóa.

## Projection có kiểu

| Field | Kiểu | Nguồn/ý nghĩa |
|---|---|---|
| event_id | UUID | events.id; định danh, không thứ tự nguồn |
| event_type | string hoặc NULL | loại nghiệp vụ được parser xác nhận |
| event_time | UTC timestamp hoặc NULL | thời điểm phát sinh có căn cứ |
| time_status | parsed/inferred/unknown | căn cứ parse/inference; unknown đi với event_time NULL |
| received_at | UTC timestamp bắt buộc | giờ hệ thống nhận lượt đầu vào tạo event; cột phân vùng TimescaleDB và thành phần locator `(event_id,received_at)`; không sửa sau commit |
| device_id | UUID hoặc NULL | thiết bị xác định được |
| correlation_scope | live hoặc replay:<UUID> | tách live/history |
| fields | object có schema theo event_type, có thể rỗng | Bản chiếu có kiểu trong bộ nhớ worker từ `events.attributes` (JSONB). Nếu loại chưa xác định thì dùng object rỗng. |
| normalization_schema_version | integer dương | source_metadata, kiểm tra phiên bản |
| parser_revision | string | source_metadata, truy vết adapter |

## Điều kiện dùng thời gian suy ra

1. Parser chỉ gắn `time_status=inferred` khi bản tin có thành phần giờ nguồn và có thể xác định một thời điểm UTC duy nhất nhờ ngữ cảnh nguồn đã xác minh. Ví dụ, múi giờ thiếu trong log được lấy từ cấu hình của thiết bị đã nhận diện. Ghi rõ thành phần được bổ sung và nguồn căn cứ trong `source_metadata` để worker kiểm tra và đối chiếu được về sau.
2. Worker chỉ dùng `event_time` có `time_status=parsed` hoặc `inferred` cho LinkFlap khi thời gian qua kiểm tra theo [nhóm giám sát](../../external-interfaces/monitoring.md). Riêng `inferred` cần kiểm tra thêm căn cứ suy ra ở bước 1 trước khi đưa sự kiện vào đệm sắp thứ tự hoặc tính bù.
3. Nếu chỉ có `received_at`, hoặc thiếu căn cứ để xác định một giờ nguồn duy nhất, parser ghi `time_status=unknown` và `event_time=NULL`. Nếu worker nhận bản ghi có `event_time` nhưng căn cứ thiếu hoặc không hợp lệ, dispatcher xử lý giờ nguồn như không dùng được, ghi `UNKNOWN_EVENT_TIME` cho rule cần thời gian và kiểm tra guard nếu liên quan. Nội dung đã lưu vẫn truy vết được.

## Schema interface_state_change v1

| Field trong fields | Giá trị hợp lệ | Ý nghĩa |
|---|---|---|
| interface_name | string không rỗng | Tên trong phạm vi thiết bị; không tự đổi alias |
| interface_state | UP/DOWN | Trạng thái được quan sát |
| interface_layer | physical/protocol | Lớp được parser chứng minh; không mặc định physical |

Thiếu field có thể được biểu diễn bằng vắng mặt và diagnostic, không điền NULL string, `UNKNOWN` hoặc giá trị hợp lệ giả. Cùng field từ dạng cũ và chuẩn mà mâu thuẫn không được tùy chọn một bên. Các định dạng đã xác minh dùng cùng schema khi biểu diễn cùng hiện tượng. Prototype kiểm chứng trước với Cisco XRv. Handler chỉ dùng thuộc tính nghiệp vụ đã chiếu vào `fields`. Một quan sát lặp UP→UP vẫn được bàn giao nếu rule đăng ký loại này.

`target_ip` được biên bản họp đề xuất bổ sung cho sự kiện có địa chỉ đích. Nó **không bắt buộc với LinkFlap** và không được điền bằng `source_ip`/`sender_ip`. Khi event_type/rule cần nó, giá trị phải là IP hợp lệ có căn cứ; vắng mặt tạo diagnostic riêng. Quyết định lưu nó ở cột INET chung hay trong `attributes` cần TL/BE2/BE3 chốt theo [đối chiếu schema](../../external-interfaces/storage.md) trước migration.

## Schema bgp_session_observation v1

Phần bổ sung cho [BGP004](../../004-bgp-peer-down/spec.md), không thay envelope hoặc nghĩa interface_state_change v1. `normalization_schema_version=1` cho profile/schema ban đầu này, parser_revision xác định adapter; publication của catalog phải liệt kê type/schema được hỗ trợ. Đây là contract đích chưa có parser Cisco BGP bàn giao.

| Field trong fields | Kiểu / yêu cầu |
|---|---|
| peer_ip | IP canonical IPv4/IPv6 bắt buộc; không dùng source_ip thay thế |
| routing_instance | String không rỗng, tối đa255 ký tự, từ nguồn/config xác minh; không tự điền default |
| session_state | DOWN hoặc ESTABLISHED, được xác nhận bởi session-level log đã kiểm chứng |
| peer_as | Integer1–4294967295 tùy chọn, không nhận bool |
| down_reason | administrative_shutdown / user_reset / hold_timer_expired / unknown; DOWN thiếu căn cứ reason dùng unknown, không bị loại |
| reason_raw | String tùy chọn, phần lý do nguồn nguyên văn; không chứa toàn bộ raw như bản sao |

device_id/event_time/time_status/scope/ID/received_at và source_metadata theo envelope ở trên. Căn cứ parsed/inferred phải qua kiểm tra nguồn tương tự interface; unknown time không đủ xét rule. `peer_ip` chuẩn hóa bằng IP parser, không chỉ regex; nguồn link-local/nhiều local endpoints có identity chưa đủ không được bật. Event Established không phải do client tự gắn trạng thái mà do adapter đã xác minh log Up/Established.

Sequence nguồn nếu dùng phải có metadata chứng minh phạm vi/thứ tự; UUID, thứ tự nhận hoặc sequence syslog không được tự giả thành session sequence. DOWN và Established cùng timestamp thiếu sequence đáng tin cậy tạo ordering_ambiguous và guard thời gian. Reason-only notification giữ sự kiện riêng/truy vết, không tạo observation DOWN hoặc sửa event BGP đã commit. Hợp đồng adapter/handler bổ sung ở [004](../../004-bgp-peer-down/contracts/bgp-peer-down.md).

## Schema bgp_session_diagnostic v1

Log nguyên nhân được adapter xác nhận chỉ là diagnostic dùng event_type này; không có session_state và không đăng ký như observation. Envelope/provenance/scope theo001; fields gồm peer_ip/routing_instance nếu xác định được, down_reason/reason_raw theo BGP observation, cùng optional related_event_id(UUID) và related_event_received_at(UTC), hai thành phần cùng có hoặc cùng vắng.

BE2/normalizer chỉ ghi related locator khi profile chứng minh liên hệ nhân quả qua source token/sequence/định danh lần phát đã xác minh, cùng scope/device/instance/peer và chỉ một observation ứng viên. Không ghép chỉ bằng khoảng gần thời gian hoặc peer; không tìm được observation có căn cứ thì giữ unlinked. Khi liên kết được, related locator phải là event đã commit hoặc cùng transaction; normalizer xác nhận FK/provenance, không để producer tự khai link. Không đổi attributes/link sau commit; bổ sung link về sau dùng rebuild có audit theo002.

Handler BGP chỉ nhận diagnostic có đủ group/time/link đã kiểm chứng; unlinked/thiếu group không tạo group hoặc guard vì profile đã xác nhận không là quan sát trạng thái. Loại chưa xác minh có thể che observation vẫn theo guard001. Khi target đã closed, chỉ lưu diagnostic/truy vết ngoài snapshot cũ. Có link không biến diagnostic thành DOWN, không tăng down_report_count hoặc làm RECOVER/ACTIVATE mới.

## Ownership và versioning

Normalizer bảo đảm mapping/diagnostic; worker kiểm tra lại shape trước dispatcher; handler khai báo `required_fields`/group/time và chỉ nhận projection phù hợp. Schema thay nghĩa phải tạo phiên bản/migration có kiểm chứng, không ghi cùng tên field với nghĩa khác. Không chỉnh raw hoặc event_time sau khi evidence/correlation đã có hiệu lực.

## Ví dụ hợp lệ

```json
{
  "event_id": "00000000-0000-4000-8000-000000000042",
  "event_type": "interface_state_change",
  "event_time": "2026-11-25T00:00:05Z",
  "time_status": "parsed",
  "received_at": "2026-11-25T00:00:06Z",
  "device_id": "00000000-0000-4000-8000-000000000001",
  "correlation_scope": "live",
  "fields": {"interface_name": "GigabitEthernet0/0", "interface_state": "DOWN", "interface_layer": "physical"},
  "normalization_schema_version": 1,
  "parser_revision": "lab-cisco-v1"
}
```

Đây là ví dụ contract nội bộ, không là JSON gốc do thiết bị gửi.
