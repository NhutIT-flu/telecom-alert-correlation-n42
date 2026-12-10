# N42-38 — DB rule revision reload

> Review follow-up: xem [review-resolution.md](review-resolution.md) cho accepted publication bền vững, API opt-in và job DB theo SHA. Các số đo trong README này là lịch sử; không dùng chúng thay artifact CI của SHA bàn giao mới.

> Cập nhật kiểm chứng: [xử lý bốn lỗi test](test-fixes.md) ghi kết quả mới nhất:
> Python 3.12/Windows đạt 700 test, 0 lỗi, 5 skip Linux/bash; unittest 110 test OK.
> Các lỗi trong phần "Kết quả cuối và gate toàn repo" bên dưới là lịch sử của lượt container trước.

Ngày 10/12/2026. Working tree trên `feature/N42-38-db-rule-revision-reload`, base `148b6162eed5cb749a7fa181a3998a918374d247`. Chưa commit/push, chưa chạy migration trên DB lab hiện hữu.

## Hành vi triển khai

- DB mới: `docker/init-db.sql` gọi fresh DDL, activation guard và seed LinkFlap 5 chuyển/60s, physical, quiet 60s, severity 4. Nguồn thông số: feature 003.
- DB đã tồn tại: restart giữ nguyên dữ liệu, không tự chạy lại bootstrap. Seed có kiểm tra xung đột và không bật lại historical revision.
- Worker đọc DB nhất quán trước batch mới, kiểm candidate độc lập rồi đổi registry/mapping sau owner validation. Không rebuild handler khi fingerprint nguồn không đổi. Candidate lỗi giữ snapshot cũ và ghi lý do.
- Receipt cũ giữ enabled/hash/activation đã chốt, được xử lý trước revision mới; DB/lock hoặc revision bắt buộc bị thiếu vẫn dừng an toàn. Alert chưa closed giữ owner, grouping/layer không tương thích bị từ chối.
- API chỉ đọc: GET `/api/v1/rules`, GET `/api/v1/rules/{rule_key}/revisions`, GET `/api/v1/rules/{rule_key}/revisions/{version}`. Không có API ghi. enabled là trạng thái DB, không phải worker acknowledgement.
- Limit 50, tối đa 100, cursor gắn với resource; empty/404/422/503 được kiểm. Connection API riêng, transaction READ ONLY, không dùng session ownership worker.

## Cấu hình và DB hiện hữu

Trong Compose, cấu hình `N42_API_DATABASE_DSN` cho API; worker dùng `N42_RULE_DATABASE_DSN` theo Compose hiện có. Khi chạy API trực tiếp, `N42_DATABASE_DSN` hoặc `DATABASE_URL` được dùng. Không có DSN/DB unavailable: GET rule trả 503, health vẫn chạy độc lập.

Forward migration `docker/migrations/20261210_n42_38_activation_guard.sql` bảo vệ activated_at sau lần công bố đầu. Đã chuẩn bị preflight/review cho DB đang dùng; không tự chạy trên DB chung. Preflight kiểm phiên bản Storage v2, bảng rules, function/trigger hiện tại, không có transaction ghi dài; áp dụng bằng role migration trong transaction. Nếu lock/DDL lỗi thì rollback. Rollback chức năng khi cần: drop riêng trigger `trg_rule_activation_immutable` và function `n42_rule_activation_immutable`, không sửa timestamp/history hoặc dữ liệu rule. Fresh DDL cũng có cùng guard.

Không chạy fresh DDL trên DB đã có dữ liệu. DB cũ chưa có rule chỉ được seed sau review, bằng SQL seed riêng. Thay cấu hình về sau bằng SQL được review: tạo version mới với definition hợp lệ, đổi enabled cũ/mới nguyên tử và giữ activated_at cũ. Worker kiểm trước áp dụng; audit thao tác SQL theo role/quy trình DB hiện có, ticket này không thêm hệ thống tài khoản.

## Kiểm chứng đã chạy

Container test riêng, PostgreSQL 16.15, TimescaleDB 2.31.0; không dùng dữ liệu DB lab. Python 3.12.16 trong image worker sẵn có dùng cùng code qua bind mount read-only. Bộ test liên quan registry/dispatcher/batch/restart/owner/API/DB đạt **184 passed** (77.79s) trước hai ca bổ sung cuối. Kết quả gate đầy đủ và ca bổ sung cập nhật ở phần cuối sau khi chạy xong.

Bootstrap Docker thực: volume test riêng, query revision trước/sau restart giống hoàn toàn (UUID, version, activated_at và definition). Log PostgreSQL xác nhận init thành công và restart đọc dữ liệu hiện hữu.

Kiểm tra tĩnh: Flake8 0, Black đạt; sensitive scan không phát hiện bí mật. AI-kit validator chạy với PYTHONUTF8=1: 0 lỗi, 5 cảnh báo tài liệu có sẵn. Kiểm tra Windows Python 3.14 bổ sung: 147 ca liên quan đạt; driver 2.9.13 khác pin 2.9.10 do bản pin chưa có wheel 3.14. Không đổi requirements để hợp thức môi trường Windows; bằng chứng chính dùng Python 3.12.

Test nguồn: `tests/test_n42_38_reload.py`, `tests/test_rule_read_api.py`, `tests/test_rule_registry.py` cùng suite hồi quy worker/owner hiện có. Test PostgreSQL không được tính pass nếu skip vì thiếu DSN. Các container/volume test riêng được dọn sau kiểm chứng.

## Kết quả cuối và gate toàn repo

| Kiểm tra | Actual |
|---|---|
| Python 3.12: suite registry/dispatcher/worker/restart/receipt/owner/API/coverage/lifecycle | 184 passed, 77.79s |
| Python 3.12: test_n42_38_reload + test_rule_read_api + test_rule_registry sau bổ sung ca cuối | 58 passed, 6.05s |
| Python 3.12: toàn bộ pytest trước hai ca bổ sung cuối | 691 passed, 4 failed, 6 skipped; 669 subtests passed, 142.71s |
| Metadata CI trên Windows host ngoài sandbox có Git | 1 passed |
| Flake8 / Black / git diff --check | Đạt |
| AI-kit validator (PYTHONUTF8=1) | 0 lỗi, 5 cảnh báo tài liệu sẵn có |

Gate toàn repo chưa xanh. Đã đối chứng từ archive main `148b616` trong môi trường container giống nhau:

- Test SO_RCVBUF và burst UDP cũng thất bại trên main sạch; kernel Docker trả 425984 byte, dưới 2 MiB yêu cầu. Không đổi sysctl Docker host hoặc sửa test UDP ngoài phạm vi.
- Test metadata CI thất bại trên main sạch do image worker không có git; cùng test đạt trên Windows host khi được phép truy cập Git.
- Test BGP cycle thất bại trong lượt toàn suite, nhưng đạt khi chạy riêng và cả module trên main sạch. Module điều khiển BGP và test tương ứng không thay đổi trong N42-38; ghi nhận là lỗi không ổn định, chưa xác định nguyên nhân.
- Sáu skip của lượt toàn suite thuộc phần kiểm thử có điều kiện ngoài bộ N42-38. Suite DB N42-38 riêng không có skip.

Lệnh chính trong container Python 3.12 (code mount read-only tại /app, network dùng DB test riêng):

```sh
python -m pytest tests/test_n42_38_reload.py tests/test_rule_read_api.py tests/test_rule_registry.py -q -p no:cacheprovider
python -m pytest tests -q -p no:cacheprovider
```

N42_TEST_DB_DSN trỏ database test cô lập; fixture tự tạo/xóa database cho mỗi ca. Các test không kết nối DB lab n42-db. Archive main dùng đối chứng ngoài repo ứng dụng; không checkout/reset hoặc thay đổi file cục bộ của người dùng.

## Giới hạn

Chưa commit/push/PR và chưa cập nhật trạng thái Jira. Migration/seed DB chung cần review trước áp dụng. Quyền API người dùng chưa phát triển theo phạm vi đã chốt; API này chỉ đọc cấu hình. Mục tiêu độ trễ reload theo ranh giới batch, chưa có SLA thời gian thực hoặc bài tải riêng N42-38.

## SHA-256 nguồn của working tree đã kiểm chứng

| File | SHA-256 |
|---|---|
| app/api/rules.py | b9fd7e566f2c1162e42b5eb1fe078eff5c6bc43f4dfdd106ff00d6b10622a45b |
| app/schemas/rule_read.py | 44864c640744d75a53a34022b931d64ba046d160d0de4439b43a5669c179c2ef |
| app/store/rule_read.py | a8999fb58a59206b2150e8db2a2591844ef5e860d1bfc2b08733f9e7bdc783f4 |
| app/services/rule_registry.py | 5fa98754e074488607452ff6b0fd5b4f1e4e014f46073ccd5edddef032bc1007 |
| app/store/postgres_correlation.py | 8bd69009cd1e0fe5a41b489905f008fd87ded72d6b1cc5d1262d3d961bf8b174 |
| app/workers/correlation_poller.py | fb0dcde706bc8ff7d27cf46fda6584cf2505018ac222af206057497a71e56e16 |
| docker/init-db.sql | 2d8133e244664f0ed074845833d028cedbc71dc8d4b37d1b686c9f8acb334a17 |
| docker/migrations/20261210_n42_38_seed_rules.sql | 8e29a6b898163c87512b706eb503fc1af1de16e64d42a975733808f67bd1258c |
| docker/migrations/20261210_n42_38_activation_guard.sql | 95b43a665b7bbebabb8bc93f8d4ce97b1f683d3477223456fb23baa206f26581 |
| tests/test_n42_38_reload.py | b659e72ff60615d98b0fa32b74ceadc139a233cd9cd222e9af7b4acb34642bd1 |
| tests/test_rule_read_api.py | ebde3fff14730789cfa94696b7939d56dc581bdf8fa8ed9d72914bcb610466dc |
