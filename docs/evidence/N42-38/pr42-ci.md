# PR #42 — sửa test metadata trên CI Linux

Run lỗi: https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/48504926403

Unittest và pytest cùng fail tại `test_metadata_preserves_empty_environment_values_for_git_children`; quality/security/API smoke đều đạt. Job tổng hợp fail do dependency tests, không có lỗi độc lập khác.

Nguyên nhân: patch `tools.ci_checks.subprocess.run` thay đổi method trên module subprocess dùng chung. Khi platform.platform() chưa có cache trên Linux, nó chạy uname qua subprocess.check_output → run; mock Git áp assertion env lên lệnh uname và thất bại. Đây là lỗi test hồi quy thêm ở N42-38, không phải lỗi nạp rule.

Đã tái hiện nguyên stack trên Python 3.12/Linux trong container trước sửa. Sửa chỉ ở test: lưu subprocess.run gốc, giả lập đúng lệnh git, chuyển lệnh khác về implementation thật. Thêm platform probe dùng subprocess Python thật để trường hợp này được kiểm trên cả Windows và Linux, không phụ thuộc cache platform hoặc thứ tự test.

Kiểm chứng trước push: test lỗi đạt trên Linux Python 3.12; toàn module test_ci_checks đạt 8 tests và 625 subtests trên Windows Python 3.12. Black/Flake8/diff check đạt. Không sửa workflow, không skip test, không hạ assertion SHA hay kiểm tra empty environment. Kết quả Actions sau push được xác minh riêng; lượt kiểm chứng Windows trước đó không đủ để phát hiện đường probe Linux.
