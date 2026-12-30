# N42-66 — Thiết kế, quyết định và kiểm chứng CPU high temperature

Các trạng thái Git trong báo cáo là ảnh chụp lúc kết thúc kiểm chứng, trước yêu cầu
commit/push tiếp theo của người dùng. Người dùng sau đó đã cho phép commit và push
nhánh N42-66 lên GitHub; không bao gồm merge hoặc bật production.

## Quyền quyết định và phạm vi

Người dùng giao quyền chốt thiết kế và triển khai trong phiên làm việc này; yêu cầu ghi báo cáo.
Nhánh: `feature/N42-66-cpu-high-temperature-rule`, worktree riêng, gốc `9db0aa2`.
Không thay đổi nhánh admin hoặc tự commit/push/merge. Đây là quyết định triển khai nội bộ,
không thay thế nghiệm thu thiết bị thật hay kết luận QA.

## Quyết định đã chốt

- FR-09/13, AC-02/05/06, KB-06; owner rule BE3, contract/normalization BE2, tích hợp QA.
- Đại lượng duy nhất: nhiệt độ CPU °C; không dùng utilization, chassis hoặc inlet.
- Event `cpu_temperature_observation`: attributes `component_id`, `sensor_id`,
  `component_type=cpu`, `metric=temperature`, `temperature_value` số hữu hạn,
  `temperature_unit=C`. ID thiết bị và thời gian theo contract normalized-event hiện có.
- Giữ Event DTO cơ sở; mở rộng attributes JSONB theo cách tương thích ngược.
- Nhóm `(scope, rule_key, device_id, component_id, sensor_id)`. Revision/handler pin theo owner.
- Cấu hình mẫu lab đã chốt: trigger `>80 C`, recovery `<=75 C`, một mẫu;
  severity số 3 theo miền 0–7. Đây không phải ngưỡng an toàn phổ quát của mọi thiết bị.
- Mọi ngưỡng lấy từ revision DB; ngưỡng trong log chỉ là evidence. Không fallback cấu hình.
- Phục hồi bằng số đo, không timer/im lặng. Dải hysteresis giữ trạng thái.
- Một alert chưa đóng mỗi nhóm, tái diễn dùng lại alert; workflow ACK/CLOSE độc lập tín hiệu.
- Checkpoint có số quan sát, cực trị, locator đầu/cuối, tín hiệu; evidence bền vững ngoài RAM.
- Retry idempotent theo event locator và receipt nguyên tử hiện có.
- Event đến trễ dựng lại lịch sử thuộc revision từ ranh giới kích hoạt/đóng; xác nhận đủ số
  event đã áp dụng, tối đa 20.000. Thiếu lịch sử hoặc trùng timestamp khác số đo: chặn có lý do.
- Alert đã đóng bất biến. Đổi revision giữ owner cũ tới khi đóng; không tự diễn giải lại ngưỡng.
- `alerts.event_count` phải giữ nghĩa của schema dùng chung: tổng locator evidence đã liên kết
  (bao gồm phục hồi); thêm `high_observation_count` riêng trong summary cho số mẫu vượt ngưỡng.
  Điều này thay đề xuất trước đó để không phá constraint và API dùng chung.
- Profile lab xác định rõ cú pháp và không tuyên bố là mẫu Cisco/Juniper được hãng xác nhận.
  Vận hành thiết bị thật cần profile đúng định dạng thiết bị và inventory/clock đáng tin cậy.
- Bổ sung profile native `cisco-envmon-system-cpu-v1` cho mã Cisco
  `ENVMON-1-CPU_WARNING_OVERTEMP`, template theo
  [System Message Guide 17.10.x](https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/17_xe/syslogs/17-10-x/b-system-message-guide-17-10-x.html)
  (CGS2520). Định danh system/cpu-temperature thể hiện cảm biến CPU cấp hệ thống trong thông điệp,
  không tự suy ra slot/core. Chưa có capture phần cứng, chưa tuyên bố hỗ trợ native IOS XR/Juniper.
  Test đã kiểm tra mapping native → DB → alert và phục hồi bằng collector đo cùng sensor.

## Luồng triển khai

Normalizer → committed Storage v2 event → input classifier → registry/dispatcher → pure handler
→ CPU batch adapter → lifecycle/evidence/checkpoint/progress trong một transaction.
Cache chỉ công bố sau commit; restart đọc checkpoint đúng kiểu. Schema cấu hình strict;
unknown field/NaN/bool/đơn vị hoặc identity sai bị từ chối.

## Ma trận nghiệm thu

Biên 79.9/80/80.1; phục hồi 75.1/75; lặp/retry; nhiều CPU/cảm biến/thiết bị; sai đại lượng;
thiếu/sai kiểu/đơn vị; source time; late/rebuild/conflict/history mất; restart/rollback;
revision owner; đóng/tái diễn; scope live/replay; normalization→DB→poller→API.
Fixture tổng hợp, thời gian cố định, không sleep trong test nghiệp vụ.

## Triển khai vận hành

Chưa bật luật vào DB hoặc dịch vụ có sẵn. Artifact và lệnh activation có kiểm tra sẽ được
bàn giao sau kiểm chứng. Không ghi PASS cho ca chưa chạy. Kết quả và giới hạn bổ sung bên dưới.

## Sản phẩm đã triển khai

- `app/models/cpu_temperature.py`: cấu hình strict, contract số đo và checkpoint nhỏ, có invariant.
- `app/handlers/cpu_temperature.py`: handler pure, hysteresis, idempotence locator, kiểm tra grouping,
  yêu cầu rebuild khi đến trễ, chặn xung đột cùng timestamp, không phục hồi bằng timer.
- `app/services/cpu_temperature_input.py`: kiểm tra đại lượng/đơn vị/số hữu hạn, cả số nguyên quá lớn,
  identity thiết bị/CPU/sensor và thời gian nguồn. Không suy diễn đơn vị hoặc tự chọn CPU.
- `app/pipeline/cpu_temperature_mapping.py`: profile collector và native ENVMON có grammar đầy đủ,
  không bắt chuỗi gần đúng hay tự coi mọi log nhiệt độ là CPU.
  Giữ ngưỡng trong log; lưu profile và parser revision riêng `normalization-cpu-observation-1`.
- `app/store/cpu_temperature_batch.py`: cold restore đúng codec, revision owner, ranh giới alert đã đóng,
  rebuild lịch sử có count proof và giới hạn, ghi evidence/lifecycle/checkpoint trong batch transaction.
- Registry/dispatcher/group codec/checkpoint store và batch worker đã nối handler vào đường chạy thật.
- API alert list/detail bổ sung `evidence`; API events/history dùng lại contract hiện có.
- Metrics hỗ trợ bounded CPU checkpoint và guard component/sensor.
- `tools/cpu_temperature_rule.py`: validate không ghi DB; publish/disable có actor/reason,
  kiểm tra role schema, version bất biến, grouping owner và rollback transaction nếu không hợp lệ.
- Index lịch sử theo CPU/sensor được tạo theo transaction_per_chunk, kiểm thử trên TimescaleDB.
- File cấu hình lab `N42-66-rule.json` và runbook `N42-66-operations.md`.

## Kết quả kiểm chứng đã có bằng chứng

| Phạm vi | Môi trường và kết quả | Bằng chứng |
|---|---|---|
| CPU + metrics + runtime | Python 3.12.16 Linux, TimescaleDB: **64 passed, 0 skipped, 0 failed** | `N42-66-python312-targeted.xml` |
| CPU cuối cùng, gồm native Cisco + metrics + runtime | Python 3.12.16 Windows, TimescaleDB: **71 passed, 0 skipped, 0 failed** | `N42-66-final-targeted.xml` |
| Hồi quy toàn repo | Python 3.12.16 Windows, dependencies pinned: **1236 passed, 21 skipped, 0 failed; 3186 subtests passed** | `N42-66-final-python312.xml` |
| Coverage cuối các module CPU mới và CLI | **84.50%** (349/413 statements) | `N42-66-coverage.xml` |
| API ingest → normalizer → coverage thật → poller → alert API | Có device token, inventory clock, phát hiện 85°C rồi phục hồi 75°C: **PASS** | `test_cpu_temperature_runtime.py`; cũng nằm trong bộ 64 test |
| 100 số đo cao | **1 alert, 100 evidence**, checkpoint <2 KiB, RAM giữ 2 observation: **PASS** | `test_one_hundred_high_observations_make_one_incident_with_bounded_checkpoint` |
| DB restart/retry/rollback | Kết nối worker mới phục hồi checkpoint; serialization retry không đếm trùng; lỗi checkpoint rollback toàn bộ: **PASS** | `test_cpu_temperature_postgres.py` |
| Quyền sở hữu revision, CLOSE, replay | Owner cũ tiếp tục xử lý sau đổi/tắt revision; closed alert bất biến; live/replay độc lập: **PASS** | `test_cpu_temperature_postgres.py` |
| Migration index | Tạo trên hypertable, chạy lại, `indisvalid=true`: **PASS** | `test_history_index_migration_on_timescaledb_is_valid_and_repeatable` |
| Black, Flake8 và diff whitespace | **PASS**, không nới cấu hình | Lệnh chạy trên toàn app, CLI và test CPU |
| CLI validate config bàn giao | **PASS**, không ghi DB | `python -m tools.cpu_temperature_rule validate --config N42-CICD/N42-66-rule.json` |

Một lần hồi quy toàn repo trong image Python 3.12 ban đầu đạt **1196 passed / 32 skipped /
4 failed**; bốn lỗi là thiếu executable Git trong image và bộ đệm UDP Linux bị hệ điều hành
giới hạn. Cả bốn test đã chạy lại trên Windows và PASS (`N42-66-environment-recheck.xml`).
Một lần kiểm tra rộng bằng Python 3.14 phát hiện QA control phụ thuộc telnetlib/Python 3.12;
không sửa QA control để né yêu cầu runtime. Kết quả hồi quy cuối cùng bằng Python 3.12 ghi bên dưới
sau khi process kết thúc. Giữ report các lần chạy để truy vết, không gộp chúng thành một lần PASS.

Package versions được lưu trong `N42-66-python312-packages.txt` (container) và
`N42-66-windows-python312-packages.txt` (Windows, direct dependencies đúng requirements).
Hash SHA-256 của blob Git index (không phụ thuộc line ending lúc checkout) cho 22 file code/config/test và base commit nằm ở `N42-66-file-manifest.json`.
Các thay đổi đang ở working tree, không gán chúng thành một commit chưa được tạo.
DB test container riêng `n42-cpu-test-db`, chỉ bind loopback; fixture tạo DB ngẫu nhiên và xóa
DB chính nó sau mỗi test. Không chạy migration/publish vào DB dùng chung hoặc production.

## Kết luận và giới hạn bàn giao

Đã chốt thiết kế và hiện thực đường chạy đầy đủ để QA test và triển khai theo contract collector.
Ngưỡng/chính sách đã được quyết định trong quyền người dùng giao, không còn câu hỏi chặn viết code.
Hướng dẫn triển khai, xác nhận worker nhận revision, monitoring, tắt luật và rollback đã có trong runbook.

- **Chưa bật production**, chưa commit/push/merge, chưa đổi trạng thái Jira.
- **Chưa có capture/chạy trên thiết bị Cisco/Juniper thật**. Đã kiểm chứng template native Cisco
  công bố bằng fixture tổng hợp và profile collector; không gắn nhãn là kiểm thử phần cứng đã nghiệm thu.
- Không công bố detection accuracy trên dữ liệu hãng hoặc KPI 1000 msg/s trong 1 giờ khi chưa đo.
- QA/đơn vị vận hành vẫn cần chạy replay trên nguồn đích, chọn ngưỡng phù hợp thiết bị và xác nhận
  deployment. Đây là điều kiện đưa môi trường đích vào hoạt động, không phải kết quả được suy ra từ unit test.

## Hồi quy cuối Python 3.12

Lệnh `python -m pytest -q --tb=short --junitxml=N42-CICD/N42-66-final-python312.xml`
đã kết thúc exit code 0: **1236 passed, 21 skipped, 3186 subtests passed**, 579.60 giây.
21 skip là các cổng kiểm thử tùy chọn theo cấu hình/nguồn, không được đổi thành PASS.
Ba warning là deprecation của thư viện telemetry, TestClient và telnetlib trên Python 3.12.

Profile native và bảy ca bổ sung được thêm sau thời điểm bộ toàn repo bắt đầu thu thập test;
bộ cuối **71 test** đã chạy trên source cuối cùng, gồm toàn bộ CPU/normalization/DB/runtime/metrics
có liên quan, **0 skip và 0 fail**, 75.37 giây. Hai report có phạm vi riêng, không cộng thành
một số test duy nhất hoặc khẳng định chúng là cùng một snapshot thu thập test.

Black kiểm tra toàn app, CLI và test CPU: PASS (114 files unchanged). Flake8 cùng phạm vi: PASS.
`git diff --check`: PASS. Worktree admin có thay đổi của người dùng vẫn nguyên trạng.
File manifest được đối chiếu lại với blob trong Git index trước commit: đủ 22 file source/config/test, không lệch hash.

**Trạng thái bàn giao: Implemented / Tested / Ready for QA và triển khai có kiểm soát theo runbook.**
Không tự chuyển Jira sang Done, không tự công bố đã nghiệm thu production.
