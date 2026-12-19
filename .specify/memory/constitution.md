# N4.2 Telecom Alert Correlation Constitution

> **Dự án**: N4.2 — Hệ thống thu thập và phân tích cảnh báo từ router, switch và firewall  
> **Chương trình**: Học kỳ Doanh nghiệp UTH × VNPT NET (2026–2027)  
> **Phiên bản**: 1.0.0 | **Ngày phê duyệt**: 2026-12-04 | **Cập nhật gần nhất**: 2026-12-04

## Core Principles

### I. Nguồn chuẩn & Cổng tài liệu (Source of Truth & Documentation Gate)
- Thứ tự ưu tiên tài liệu: quy trình HKDN chính thức -> `docs/DECISIONS.md` -> `docs/PROJECT_CHARTER.md` & `docs/ACCEPTANCE_CRITERIA.md` -> SRS/TDD/RTM -> Jira cho owner, hạn và trạng thái thực tế.
- Với mọi thay đổi hành vi, ticket phải liên kết yêu cầu/acceptance, owner, test case (input, expected output, điều kiện biên) và dòng trong RTM trước khi bắt đầu code.
- Không suy ra tính năng đã hoàn thành từ tài liệu thiết kế; chỉ dựa vào trạng thái thực tế của code và Jira.

### II. Phạm vi Baseline & Hợp đồng Liên module (Baseline Scope & Interface Contracts)
- Baseline hệ thống lab: nhận cảnh báo qua syslog UDP, REST và file; chuẩn hóa, lưu/truy vấn, gom nhóm/tương quan và hiển thị dashboard. TCP syslog chưa thuộc baseline nghiệm thu (chỉ thêm sau quyết định phạm vi).
- Hợp đồng trong `n42-ai-kit/docs/INTERFACES.md` phải được phối hợp với Team Leader và owner liên quan chốt trước khi tạo phụ thuộc liên module.
- Mọi thay đổi về schema, scope, API, KPI hoặc owner phải có quyết định và cập nhật các tài liệu liên quan.

### III. An toàn dữ liệu & Môi trường giả lập (Data Safety & Lab-Only)
- Chỉ sử dụng dữ liệu giả lập trong phát triển và kiểm thử.
- Nghiêm cấm kết nối/quét thiết bị thật hoặc đưa credential, log thật, thông tin thiết bị production vào repository hoặc AI.

### IV. Kiểm thử & Chất lượng Mã nguồn (Testing & Code Quality)
- Mỗi parser và rule bắt buộc có test `pytest` tái lập; mọi module mới phải có unit test tương ứng trong `tests/`.
- Trước khi tạo Pull Request, bắt buộc kiểm tra local: `flake8 app tests tools --count --max-line-length=120` và `python -m unittest discover -s tests -p "test_*.py"` (hoặc `pytest`).
- Chỉ ghi nhận kết quả kiểm thử đã thực sự chạy và có log/evidence.

### V. Quy trình Git & Giới hạn WIP (Git Flow & WIP Limits)
- Nghiêm cấm push mã nguồn trực tiếp lên nhánh `main`.
- Tạo nhánh từ `main` theo quy chuẩn `feature/N42-<mã-thẻ>-<mô-tả-ngắn-gọn>` và commit theo Conventional Commits: `<loại>: <mô tả> (N42-<mã-thẻ>)`.
- PR phải có reviewer phê duyệt và CI xanh mới được merge.
- Giới hạn WIP: tối đa 2 thẻ ở trạng thái `In Progress` mỗi người; thẻ thứ 3 chỉ nhận sau khi hoàn thành hoặc trả lại một thẻ.

## Governance
- Mọi thay đổi đối với Constitution này cần được thống nhất trong nhóm kỹ thuật N4.2 và cập nhật phiên bản theo Semantic Versioning (`MAJOR.MINOR.PATCH`).
- Các lệnh Spec Kit (`/speckit-specify`, `/speckit-plan`, `/speckit-tasks`, `/speckit-implement`) phải tuân thủ các nguyên tắc trên khi tạo đặc tả, kế hoạch và mã nguồn.
