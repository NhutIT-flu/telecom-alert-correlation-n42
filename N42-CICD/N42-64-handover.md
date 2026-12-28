# N42-64 — Bàn giao triển khai để review

Nhánh `feature/N42-64-ip-conflict-rule`, baseline `c91da0feb5b513a3ef604cb6fadb6aaa060aa865`.
Thiết kế do người dùng duyệt trong phiên làm việc; chưa thay cho nghiệm thu độc lập của BE1/BE2/QA hoặc xác nhận VNPT. Người dùng đã yêu cầu commit/push lên nhánh tính năng và chưa tạo PR.

## Hành vi đã triển khai

- Event type `ip_conflict_observation`; khóa `(device_id, vrf, vlan_id, duplicate_ip)`, scope và revision theo engine hiện có.
- Luật đọc definition từ DB: cửa sổ `(T−60s,T]`, ngưỡng 1, Warning 4; quiet 300 giây với outcome `duplicate_reports_quiet`. Không tự ACK/CLOSE.
- VRF phải có mapping tin cậy. Không suy `default` khi thiếu ngữ cảnh. MAC chuẩn hóa thành 12 chữ số hex hoặc null, không thuộc khóa.
- Parser thiếu/sai MAC giữ IP/VLAN và diagnostic. Bản tin có nhiều clause DUPADDR mâu thuẫn không xuất khóa để gom nhóm.
- Alert, evidence locator `(event_id, received_at)`, history, checkpoint và progress cùng transaction; tách codec IP conflict với BGP.
- Retry/restart không nhân đôi; log trễ có kiểm chứng lịch sử. Alert đã closed bất biến; tái phát trước CLOSE giữ ACK/ID theo lifecycle.
- Sau mất coverage, không tính khoảng mất quan sát là quiet. Event mới vẫn cập nhật episode active khi chưa chứng minh được recovery.

## Cấu hình ngữ cảnh mạng

Đặt `N42_IP_CONFLICT_NETWORK_CONTEXT_FILE` tới file JSON cục bộ tin cậy, đọc một lần lúc khởi động normalization. Không có file: mapping rỗng, sự kiện IP conflict có diagnostic và không tạo nhóm giả. File lỗi/entry trùng hoặc mơ hồ: báo lỗi cấu hình khi khởi động.

Ví dụ tổng hợp cho lab (UUID phải khớp device đã đăng ký trong môi trường đích):

```json
{
  "version": "lab-network-v1",
  "reference": "operator-confirmed-lab-context",
  "entries": [
    {"device_id": "00000000-0000-4000-8000-000000000001", "vlan_id": 100, "vrf": "default"}
  ]
}
```

Đây là ví dụ cấu hình, không phải bản xác nhận topology lab. Mọi mapping thực phải được owner xác nhận và có version/reference; đổi file yêu cầu restart, không sửa projection cũ.

## Rule seed

`docker/migrations/20261227_n42_64_ip_conflict_draft.sql` chỉ thêm revision `1` ở trạng thái `enabled=false`, `activated_at=null`. Chạy lại không ghi đè hoặc bật lại revision đã có; nội dung xung đột báo lỗi.

Migration này được bàn giao để áp dụng có kiểm soát, chưa tự thêm vào bootstrap mặc định và chưa áp DB dùng chung. Chỉ các test disposable mới công bố rule enabled để kiểm chứng. Không có câu lệnh kích hoạt lab/production được thực hiện trong phiên này.

## Kiểm chứng và giới hạn

- Python 3.12.16, pytest 9.2.0, Pydantic 2.14.3, psycopg2 2.9.10; TimescaleDB lab riêng, PostgreSQL 16.
- Bộ hồi quy cuối: **385 passed, 2 warnings** trong 228,99 giây; không skip trong tập này. Hai warnings là deprecation từ dependency FastAPI/Starlette. Log: `N42-64-final-tests.log`.
- Kiểm tra tích hợp/replay bổ sung sau đó: **2 passed** trong 2,24 giây, log `N42-64-replay-tests.log`. Black --check (25 file Python thay đổi), Flake8 và git diff --check đều đạt.
- Ca DB bổ sung kiểm tra gap/timer, retry, mất phản hồi commit, rollback, restart, giữ ACK và CLOSE bất biến.
- Replay tổng hợp chạy hai scope `replay:<UUID>` độc lập. Corpus gồm hai báo cáo VLAN100 (một thiếu MAC), một VLAN200 và một VLAN300 không có mapping. Mỗi lượt kỳ vọng hai nhóm đúng, TP=2/FP=0/FN=0 theo đơn vị nhóm sự cố; hai lượt có cùng summary nghiệp vụ và không liên kết evidence chéo scope. Kết quả chỉ chứng minh corpus này, chưa là tỷ lệ phát hiện của toàn dự án.
- Cache tối đa 512 observations trong cửa sổ; vượt ngân sách ghi incomplete/guard, không cắt âm thầm. Tính bù bị giới hạn admission horizon và số hàng lịch sử; trường hợp không đủ proof hoặc ngoài horizon cần review/replay có kiểm soát.
- Chưa có kết luận benchmark W13, xác minh thiết bị Nexus thật hoặc nghiệm thu QA. Không thể suy thiết bị đã hết xung đột từ quiet outcome.

## Đề nghị cập nhật hồ sơ chính thức khi được giao

- TC-PAR-003: severity Syslog 4/Warning, tên field đúng parser/projection; bổ sung thiếu/sai MAC và payload mơ hồ.
- Thêm ca tương quan IP conflict riêng (IP01–IP14 trong kế hoạch); TC-COR-005/006 hiện thuộc Link Flap.
- KB-04/RTM: cập nhật trạng thái parser/engine, mapping miền mạng, revision và evidence thực, không dùng snapshot tiến độ cũ để kết luận.

Không tự sửa các tài liệu nguồn, Jira hoặc Confluence trong lần triển khai này.
