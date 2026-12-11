# Xử lý bốn lỗi test còn lại — 10/12/2026

Nhánh `feature/N42-38-db-rule-revision-reload`, base main `148b6162eed5cb749a7fa181a3998a918374d247`. Mã đang ở working tree, chưa commit. Các thay đổi cục bộ trước lượt sửa được giữ nguyên.

## CI metadata

Image worker dùng cho lượt test trước không có Git, trong khi test metadata cần checkout Git thật. Dùng Python 3.12.16 trên Windows host có Git để kiểm chứng, không thêm Git vào image worker phục vụ runtime.

Khi chạy cả module trên Windows, thu được lỗi Git `missing config value GIT_CONFIG_VALUE_0` sau các test patch môi trường. `patch.dict(os.environ)` có thể để mapping Python giữ một giá trị rỗng trong khi native inherited environment không còn giá trị đó. COUNT/KEY vẫn tồn tại nên Git từ chối cấu hình.

Sửa `tools/ci_checks.py`: truyền `os.environ.copy()` trực tiếp vào hai subprocess Git. Không bỏ các cấu hình Git, không giả SHA và không xuất biến môi trường tùy ý ra artifact. Test hồi quy mới kiểm empty value được truyền nguyên vẹn; đã thất bại trước bản sửa. Test metadata thật vẫn yêu cầu SHA 40 ký tự.

## BGP cycle/recovery

Test đọc `history()[0]` để kiểm kết quả lần chạy mới. Trước sửa, history chỉ sắp theo started_at, phụ thuộc đồng hồ và thứ tự glob khi timestamp trùng. Đã tái hiện xác định việc lấy nhầm record trước đó bằng hai trường hợp đồng hồ đứng yên và lùi, không dùng sleep để che lỗi. Đây là đường lỗi đã chứng minh; lượt full-suite cũ không lưu timestamp của record lỗi nên không khẳng định đồng hồ thực tế đã lùi ở lượt đó.

Sửa `tools/qa_generator/control.py`: ưu tiên active_run_id của lần chạy mới nhất trong process, sau đó giữ thứ tự timestamp cho các record còn lại. Cả hai trường hợp hồi quy thất bại trước sửa và đạt sau sửa; assertion BGP completed/restore_required vẫn giữ nguyên.

## UDP burst 500 packet

Container Linux trước bị giới hạn readback 425984 byte, nên có thể rơi gói trước khi ứng dụng đọc. Main sạch tái hiện cùng lỗi. Không thay receiver, giảm burst, tăng timeout hoặc làm yếu assertion.

Chạy trên môi trường hỗ trợ Python 3.12/Windows, với preflight kiểm cả socket probe và receiver thực. Cả hai nhận đúng 4194304 byte. Test burst 500 packet đạt. Không sửa sysctl Docker host/VM hoặc DB lab.

## UDP SO_RCVBUF

Giữ nguyên yêu cầu test tối thiểu 2 MiB và default backend 4 MiB. Preflight `reports/n42-38-test-fixes/udp-buffer.json`: READY, probe=4194304, receiver=4194304, override=false, receiver_stopped=true, exit 0. Container worker thiếu năng lực bộ đệm không phải môi trường hợp lệ để nghiệm thu suite này; không dùng skip để coi nó là pass.

## Môi trường và lệnh chạy

Môi trường test đặt ngoài repo ứng dụng: `C:/Projects/vnpt/.test-envs/n42-py312`; CPython 3.12.16, đúng requirements.txt gồm psycopg2-binary 2.9.10. `uv pip check` xác nhận 49 package tương thích. PostgreSQL test dùng container riêng `n42-38-fix-tests-db`, mỗi fixture DB tạo/xóa database cô lập; không dùng DB lab n42-db.

Thay đường dẫn Python theo môi trường cục bộ đã cài requirements.txt; chuẩn bị DSN test riêng, không ghi credential vào báo cáo:

```powershell
$env:PYTHONUTF8 = '1'
python tools/udp_buffer_preflight.py --report reports/n42-38-test-fixes/udp-buffer.json
python -m pytest tests/test_ci_checks.py tests/test_lab_control.py tests/test_udp_ingestion.py -q --tb=short -p no:cacheprovider --junitxml=reports/n42-38-test-fixes/targeted.xml
python -m pytest tests -q --tb=short -p no:cacheprovider --junitxml=reports/n42-38-test-fixes/full.xml
```

Preflight phải READY trước test UDP. CI Linux đã có bước chuẩn bị buffer qua `tools/udp_buffer_preflight.py --prepare --allow-sudo`; chỉ chạy khi host/agent cho phép. Không chạy toàn bộ test trong image worker nếu thiếu Git hoặc socket capability.

## Kết quả

Ba module chứa bốn lỗi: **69 passed**, 638 subtests passed, 31.90s. Flake8 0; Black 119 file đạt; sensitive scan sạch; AI-kit validator 0 lỗi và 5 cảnh báo tài liệu có sẵn. Kết quả toàn suite và unittest được ghi sau khi chạy xong ở phần bên dưới.

Unittest discover theo gate CI: **110 tests, OK (skipped=5)**, 32.746s. Các skip là test chỉ áp dụng POSIX, không phải né bốn test được yêu cầu xử lý.

Toàn bộ pytest cuối cùng: **700 passed, 5 skipped, 0 failed**, **671 subtests passed**, 259.82s. Năm skip đều là Jenkins test-stage/Sonar release tests yêu cầu Linux/bash; không có test PostgreSQL/N42-38 nào bị skip trong lượt này. Ba cảnh báo là deprecation của thư viện. Báo cáo JUnit tại `reports/n42-38-test-fixes/full.xml`; unittest tại `reports/n42-38-test-fixes/unittest.txt`.

Bốn test được yêu cầu đều chạy và đạt, không hạ assertion hoặc thêm skip. Kết quả mới thay cho gate thất bại của lượt container trước; môi trường Docker worker cũ vẫn không đáp ứng Git/buffer để chạy toàn suite, không có tuyên bố đã thay đổi giới hạn của nó. Không commit/push, không sửa DB lab hoặc sysctl host. Container PostgreSQL test riêng đã được dọn.

## SHA-256 mã sửa và test hồi quy

| File | SHA-256 |
|---|---|
| tools/ci_checks.py | f3f8d8579f1fded2a240b50a35bc1d09b2cf097d71a8a08ab1796e183a0f0711 |
| tools/qa_generator/control.py | c5bc18c4fa42b238072b06052ed091e93d0f3b86fa9684e4d8fc4e0f5486f113 |
| tests/test_ci_checks.py | 805c045cff08dd15724f266c9534484faa95525922a86cc0930c7ecbc2aaf209 |
| tests/test_lab_control.py | 94a9eb5990122e48097d0dc891273a26252d8a29a4ca87e89974f9da9309c2e7 |
