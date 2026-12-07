# Hợp đồng với các module ngoài rule

Thư mục này chỉ ghi **đầu vào, đầu ra và điều kiện tích hợp** mà module rule 002/003/001 cần. Đây không phải đặc tả triển khai của các nhóm sở hữu tiếp nhận, lưu trữ, vòng đời hay giao diện. Các tên bảng, API và giá trị lab phải được đối chiếu với contract hiện hành của nhóm tương ứng trước khi code.

| Chủ sở hữu ngoài module rule | Tài liệu ranh giới |
|---|---|
| Lưu trữ và schema | [Hợp đồng storage](storage.md) · [Thiết kế database Storage v2](../storage-database-design.md) |
| Vòng đời cảnh báo | [lifecycle.md](lifecycle.md) |
| Tiếp nhận, chuẩn hóa, health và API | [monitoring.md](monitoring.md) |

Module rule sở hữu projection, disposition, guard, dispatcher, worker, scheduler, handler LinkFlap và logic commit kết quả theo contract đã thống nhất. Các tài liệu 002/003/001 vẫn là nguồn thiết kế cho phần việc đó.
