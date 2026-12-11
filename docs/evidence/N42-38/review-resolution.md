# N42-38 — Xử lý Request changes của PR #42

## Trạng thái bằng chứng

Đây là mô tả thiết kế và lệnh kiểm chứng. Bằng chứng DB theo SHA bàn giao được cung cấp bởi artifact của job `Rule revision DB integration` trên Actions, không lấy số pass trong working tree để thay cho kết quả của SHA mới. Run và SHA cụ thể được cập nhật trong mô tả PR sau push. README/test-fixes cũ là lịch sử.

## 1. Accepted publication bền vững trong DB

Worker lưu publication version 1 theo scope tại `pipeline_runtime_status.details.accepted_registry`: scope, contract_version và danh sách rule_id/enabled/activated_at/definition_hash. Dữ liệu bất biến vẫn lấy từ bảng rules; JSON chỉ ghi các reference đã được kiểm tra, không phải nguồn cấu hình thứ hai hoặc file fallback. Dùng bảng/JSONB đã có, không thêm bảng hoặc migration phá vỡ schema chung.

Đọc catalog, kiểm toàn bộ candidate/owner và ghi accepted publication trong cùng transaction REPEATABLE READ. Chỉ sau commit mới đổi registry/mapping/RAM. Ghi acceptance kiểm quyền sở hữu session qua advisory lock; không đổi receipt hoặc trạng thái lỗi hiện hữu. Khi candidate lỗi, khôi phục đúng accepted references từ DB cả khi RAM rỗng và không còn receipt. Khi còn receipt, snapshot receipt được ưu tiên, kiểm hash/activation trước áp dụng.

Không tự chọn version lớn nhất hoặc bật một historical revision bất kỳ. Nếu accepted revision cần thiết bị thiếu, hash/activation thay đổi hoặc envelope hỏng thì dừng, không dùng RAM để che DB hỏng. Nếu không có accepted publication và cấu hình ban đầu sai, startup vẫn từ chối; lần đầu triển khai phải có baseline hợp lệ. Sau lần chấp nhận đầu tiên, SQL candidate lỗi không làm mất baseline đã được xác nhận.

Phân biệt rules.enabled (mong muốn từ SQL) với accepted publication (đã được worker chấp nhận). Việc từ chối candidate không sửa ngầm ý định SQL hoặc ghi lại nội dung revision.

Test mới chứng minh: restart sau batch đã hoàn tất, restart lúc idle, restart trước khi process cũ quan sát candidate lỗi, nhận revision hợp lệ mới rồi từ chối revision kế, accepted revision bị xóa, accepted-state hỏng, commit thất bại không đưa RAM đi trước DB. Các test receipt/owner/cold-load/CLOSE hiện có được chạy hồi quy.

## 2. API đọc

Hợp đồng có phiên bản tại docs/N42-38_RULE_API_CONTRACT.md. Route mặc định không đăng ký; operator lab opt-in bằng N42_ENABLE_RULE_READ_API. Giữ ba GET, không phát triển admin hoặc API chỉnh sửa/phân quyền riêng. Flag không được mô tả như cơ chế xác thực.

## 3. DB integration bắt buộc trên CI

Job rule-db dùng TimescaleDB PostgreSQL 16 cô lập, cài requirements đúng pin, cấu hình N42_TEST_DB_DSN và chạy tests/test_n42_38_reload.py, test_revision_owner.py, test_postgres_correlation_integration.py, test_worker_retry.py, test_worker_restart.py. Test fixture tạo/xóa DB riêng, không kết nối lab. Step sau pytest từ chối mọi skipped testcase trong JUnit; thiếu driver/DSN hoặc service lỗi không thể tạo gate xanh giả.

Artifact reports/environment.json ghi SHA checkout, phiên bản package/platform; reports/rule-db.xml ghi kết quả ca kiểm thử. Gate tổng hợp yêu cầu rule-db success cùng bốn job hiện có. Test gate đã mở rộng để chứng minh rule-db thất bại/skipped/cancelled/missing thì gate thất bại.

Lệnh chạy cùng bộ test cục bộ (với DSN test riêng):

```powershell
python -m pytest tests/test_n42_38_reload.py tests/test_revision_owner.py tests/test_postgres_correlation_integration.py tests/test_worker_retry.py tests/test_worker_restart.py -q --junitxml=reports/n42-38-review-db.xml
```

## Ranh giới

Không sửa các file N42-65 đang làm dở trong checkout chính; xử lý review trên worktree riêng từ f0ddba8. Chưa merge PR hoặc áp dụng migration lên DB lab. Technical Lead vẫn cần review lại thay đổi và contract truy cập trước nghiệm thu.

## Kiểm chứng cục bộ trước push

CPython 3.12.16/Windows, dependency đúng pin và PostgreSQL/TimescaleDB test riêng: toàn pytest 708 passed, 5 skip Linux/bash, 3171 subtests passed; 117 ca thuộc bộ DB bắt buộc đều chạy và đạt, không skip. Đây là kiểm tra trước push, không thay cho artifact CI theo SHA bàn giao. Flake8/Black/sensitive scan đạt; AI-kit 0 lỗi và 5 cảnh báo tài liệu có sẵn.
