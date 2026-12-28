# Kết quả triển khai và kiểm thử PR51 local

Nhánh: `feature/N42-85-pr51-closure`. Baseline `3cebb06`, tích hợp code stream từ PR55 `4245eb9`. Bản tích hợp dùng để cập nhật PR51; commit cụ thể được ghi trong phần bàn giao trên PR.

## Môi trường đã phục hồi

- Python 3.12.16: tạo `.venv-test` bằng `python -m venv` của Python 3.12 và cài các phiên bản trong requirements.txt. Không tắt hay sửa Windows Application Control.
- Docker Desktop đã khởi động; daemon 29.1.3.
- TimescaleDB PostgreSQL 16 theo digest CI, container riêng `n42-pr51-closure-test`, bind `127.0.0.1:25432`. Không sử dụng DB lab hiện có.
- DB QA riêng `n42_pr51_qa`, writer/reader riêng; fixture correlation tự tạo/xóa từng DB test.
- Cài/pin `tzdata==2026.6` cho Windows; thêm role test để kiểm tra audit không bị skip.
- Dùng `PYTHONUTF8=1` khi ghi log/validator trên Windows.

## Những lỗi đã sửa

1. SSE dùng một bộ route/store/migration từ PR55; normalizer gọi writer outbox chung trong transaction finalize.
2. Biên `to` của event stream đổi sang loại trừ, thống nhất `[from,to)`.
3. Giới hạn thời gian tại ASGI send và đóng iterator giữ slot khi timeout, lỗi hoặc disconnect; giữ kiểm tra client chậm giữa các frame và kiểm tra lại session local.
4. Alert stream đăng ký theo flag stream riêng, không phụ thuộc nhầm flag Alert API.
5. Dọn hàm retention trùng sau tích hợp và giữ cleanup khi startup thất bại.
6. Mặc định từ chối quản trị thiết bị/import trong prototype; opt-in lab chỉ nhận socket peer loopback. Không tin forwarded headers.
7. Fixture import/device/rate-limit khai báo opt-in loopback tường minh; test BGP bật lease outbox trước khi ghi alert. Không hạ mức expected hoặc xóa test.
8. CI job DB bổ sung hai file N42-85 và vẫn từ chối JUnit có skip.
9. Sửa lệnh lấy Git SHA trong QA: truyền `env=dict(os.environ)` để giữ các biến Git rỗng trên Windows sau `patch.dict`. Thêm test hồi quy thực thi Git thật.

## Kết quả thực thi (không gộp giả thành một lượt xanh)

- Lượt pytest đầy đủ đầu: 26 failed, 1146 passed, 13 skipped, 3186 subtests passed; dùng để phát hiện các hồi quy trên.
- Kiểm tra lại 26 ca thất bại: 26 passed.
- Lượt pytest đầy đủ thứ hai sau sửa code và phục hồi đủ DB/timezone/role: **1181 passed, 6 failed, 5 skipped, 3186 subtests passed**, 459.05 giây. Sáu lỗi đều ở QA lấy Git SHA do biến Git rỗng; đã sửa sau lượt này.
- Kiểm chứng sau sửa Git: **15 passed, 3125 subtests passed**, 17.30 giây, gồm `tests/test_ci_checks.py` và toàn bộ `tests/test_n42_35_udp_to_db.py` (6 ca integration + ca Git regression mới). Không còn ca QA lỗi trong lượt kiểm tra lại.
- Bộ pipeline/normalization/stream DB trọng tâm: **19 passed**, gồm đủ **11 ca N42-85, 0 skipped**, cùng hai ca SSE TimescaleDB.
- Bộ stream đầu sau sửa: **37 passed**.
- Bộ admin HTTP/default-deny, SSE timeout/disconnect và cache TTL: **14 passed**.
- Unittest: **114 tests OK**, 5 skipped do Linux/bash.
- Năm ca Linux/bash được chạy riêng trong container `python:3.12-slim`: **5 passed**.
- Flake8: 0 lỗi. Black: đạt. Pip check: không có dependency hỏng.
- Validator AI kit: 0 lỗi, 5 cảnh báo template/decision có sẵn.
- Scanner mã nguồn: đạt; loại trừ virtualenv local như `.venv` và để log test chứa mẫu scanner trong thư mục `reports` được loại trừ sẵn.

## Xác minh cuối trên bản sửa cuối

Full pytest đã chạy lại toàn bộ trên bản sửa cuối và thoát mã 0:

- **1188 passed, 0 failures/errors, 5 skipped, 3186 subtests passed**, 466.72 giây (7 phút 46 giây).
- JUnit ghi 0 failures, 0 errors. Năm skip chỉ là các test Linux/bash trên Windows.
- Năm ca đó đã chạy lại trong container Linux: **5 passed, 0 skipped, 0 failures/errors**, 2.97 giây.
- Unittest trên bản cuối: 114 tests OK, 5 skip Linux/bash đã được chạy riêng như trên.
- Flake8: 0; Black: 220 files unchanged.
- Không sửa code trong lúc lượt xác minh cuối đang chạy.

Bằng chứng cuối: [full-verified.log](evidence/final/full-verified.log), [full-verified.xml](evidence/final/full-verified.xml), [linux-verified.log](evidence/final/linux-verified.log), [linux-verified.xml](evidence/final/linux-verified.xml).

Các lượt thất bại ở trên được giữ làm lịch sử chẩn đoán, không phải trạng thái hiện tại.

## Bằng chứng

- `reports/full-final.xml`, `reports/full-final.log`: full suite thứ hai (giữ nguyên sáu lỗi lịch sử).
- `reports/qa-git-regression.xml`, `reports/qa-git-regression.log`: kết quả sau sửa Git.
- `N42-CICD/pipeline-final.xml`, `N42-CICD/pipeline-final.log`: 19 ca trọng tâm.
- `reports/linux-jenkins.xml`, `reports/linux-jenkins.log`: 5 ca Linux.
- `reports/unittest-local.log`, `reports/security-regressions.log`, `reports/security-local.log`.
- [environment.json](evidence/final/environment.json), [python-packages.txt](evidence/final/python-packages.txt): phiên bản thực tế.

## Còn ngoài kiểm thử local

- TL/BE3/FE xác nhận contract SSE; QA nghiệm thu độc lập Cisco router ảo → API → UI theo N42-79. Không tự ghi Done từ các test tự động.
- Chia/backport bộ sửa về PR51/PR55 theo ownership, cập nhật mô tả và bằng chứng theo SHA cuối trước khi push/merge. Thông tin cập nhật GitHub được ghi trên PR51/PR55; Jira vẫn cần xác nhận của owner.
- Database/container test được giữ để tái lập; DB lab của người dùng không bị thay đổi.


Bằng chứng cuối đã đóng gói tại [`N42-CICD/evidence/final/`](evidence/final/) để reviewer đọc trên GitHub. Các đường dẫn reports trong phần lịch sử là artifact local.
