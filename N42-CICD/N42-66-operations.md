# N42-66 — Hướng dẫn test và đưa vào vận hành

## Hợp đồng được triển khai

Luật `cpu_high_temperature`, handler revision `1`, nhận số đo đã chuẩn hóa:

```json
{
  "component_id": "RP0/CPU0",
  "sensor_id": "die0",
  "component_type": "cpu",
  "metric": "temperature",
  "temperature_value": 85.0,
  "temperature_unit": "C",
  "reported_threshold_value": 90.0,
  "reported_threshold_unit": "C"
}
```

Hai trường reported_threshold tùy chọn và không ghi đè ngưỡng luật. Giá trị âm hợp lệ
về mặt kiểu số; phạm vi vật lý phụ thuộc sensor, không tự loại bằng khoảng nhiệt độ tùy ý.
Đơn vị phải là C, tên thành phần/cảm biến phải ổn định và riêng biệt trong thiết bị.
Event DTO cơ sở không thay đổi; attributes JSONB được mở rộng tương thích ngược.
API alert list/detail thêm thuộc tính `evidence` để đọc summary nhiệt độ/ngưỡng/phiên bản.

## Profile nguồn và giới hạn hãng

Profile native `cisco-envmon-system-cpu-v1` nhận đúng mnemonic
`ENVMON-1-CPU_WARNING_OVERTEMP` và template số đo/ngưỡng CPU được mô tả trong
[Cisco IOS XE System Message Guide 17.10.x](https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/17_xe/syslogs/17-10-x/b-system-message-guide-17-10-x.html)
(mục ENVMON, sản phẩm CGS2520). Fixture số 85/80 được chọn để test; chưa phải capture thiết bị.
Profile gán `component_id=system`, `sensor_id=cpu-temperature`: đây là cảm biến CPU cấp hệ thống
được thông điệp nêu rõ, không phải suy ra slot hay số core. Không dùng profile này để gộp các CPU
vật lý có identity khác nhau. Không tuyên bố hỗ trợ mọi thông điệp Cisco IOS XR hoặc Juniper.

Thông điệp native này có số đo cao nhưng không đảm bảo luôn có số đo hạ nhiệt. Để phục hồi,
collector phải gửi số đo C của **cùng thiết bị, system/cpu-temperature** qua contract bên dưới,
hoặc bổ sung profile số đo hãng đã được kiểm chứng. Clear không có số đo không thay thế điều kiện <=75 C.

Profile `n42-cpu-observation-v1` có thể đi qua luồng syslog UDP/API/file đang có:

```text
<189>Dec 7 00:00:01 cpu-lab %N42TEMP-5-CPU_OBSERVATION: CPU component=RP0/CPU0 sensor=die0 temperature=85.0 C threshold=90.0 C
```

Đây là envelope do dự án định nghĩa cho collector gửi **số đo thực sự đã lấy được từ CPU**.
Không phải cú pháp syslog native được Cisco/Juniper chứng nhận. Collector giữ hostname thiết bị
đã đăng ký và định danh sensor thật, chuyển đổi đơn vị trước khi gửi. Không lấy chassis/inlet,
CPU utilization hoặc tình trạng sensor hỏng làm nhiệt độ CPU. Gửi số đo thấp để xác nhận phục hồi.
Ngưỡng 80/75 trong file mẫu là quyết định profile lab, không phải khuyến cáo nhiệt của hãng.

Log native ngoài profile trên không tạo sự kiện CPU chỉ vì chứa một số hay từ temperature.
Nếu triển khai trực tiếp log native, cần thêm fixture đúng thiết bị và normalizer tương ứng,
giữ nguyên contract số đo này. Kiểm chứng native/thiết bị thật chưa được thay thế bởi fixture collector.

Inventory nguồn phải xác thực được thiết bị, hostname, năm/múi giờ và clock theo cơ chế hiện có.
RFC3164 không có năm/múi giờ: test cố định ngữ cảnh; vận hành phải cập nhật reference_year khi đổi năm.
Theo dõi verified_until; không gia hạn clock trust chỉ bằng đồng hồ hiện tại.

## Kiểm thử tái lập

Python 3.12, dependencies theo requirements dự án; DB PostgreSQL/TimescaleDB riêng có quyền tạo DB test.
`N42_TEST_DB_DSN` chỉ đến DB test; fixture tự tạo/xóa database tên ngẫu nhiên của chính nó.
Không dùng DB production làm DB test. Không đưa mật khẩu vào lịch sử shell hoặc báo cáo.

```powershell
python -m pytest tests/test_cpu_temperature.py tests/test_cpu_temperature_mapping.py tests/test_cpu_temperature_postgres.py tests/test_input_metrics.py -q --junitxml=N42-CICD/N42-66-targeted-tests.xml
python -m tools.cpu_temperature_rule validate --config N42-CICD/N42-66-rule.json
```

Test tích hợp gồm raw-first normalization → events → poller → alert API; không chỉ gọi handler.
Chạy thêm regression toàn repo và kiểm tra report ở N42-66-design-and-validation.md.

## Bật trên môi trường đích

1. Deploy cùng phiên bản code API/normalizer/correlation worker. Giữ CPU rule chưa bật.
2. Kiểm tra Storage v2 đã có; áp dụng migration evidence roles dùng chung
   `docker/migrations/20261210_n42_65_evidence_roles.sql` nếu chưa có. Không chạy lại fresh schema
   trên DB đang có dữ liệu. Không xóa rule revision/checkpoint/evidence cũ.
3. Áp dụng index `docker/migrations/20261230_n42_66_cpu_history_index.sql` bằng psql ở chế độ
   autocommit, `ON_ERROR_STOP=1`. Index dùng transaction_per_chunk của TimescaleDB; mỗi chunk
   có thời gian khóa riêng, nên theo dõi tải và lock. Kiểm tra `pg_index.indisvalid` sau tạo index.
   Nếu thất bại một phần, sửa index invalid trước khi retry; IF NOT EXISTS không tự sửa index invalid.
   Tham chiếu: [TimescaleDB CREATE INDEX](https://www.tigerdata.com/docs/reference/timescaledb/hypertables/create_index).
4. Xác nhận collector phát đúng profile; inventory/clock/coverage bình thường. Gửi mẫu below/equal/above,
   lặp và recovery ở scope replay, đối chiếu evidence. Replay không sửa sự cố live.
5. Chọn ngưỡng phù hợp profile đích và lưu file config/phiên bản của nó. Kiểm tra cấu hình:

```powershell
python -m tools.cpu_temperature_rule validate --config N42-CICD/N42-66-rule.json
```

6. Đặt `N42_DATABASE_DSN` qua cơ chế secret của môi trường. Lệnh sau **ghi DB, bật revision mới**:

```powershell
python -m tools.cpu_temperature_rule publish --config N42-CICD/N42-66-rule.json --version 1 --severity 3 --actor operator-name --reason "N42-66 rollout after QA validation"
```

Tool khóa publication, kiểm tra evidence roles, schema cấu hình và grouping của owner cũ;
đổi ngưỡng phải tạo version mới. Publish giữ nguyên activation timestamp nếu retry cùng revision.
Thời điểm kích hoạt dùng UTC hiện tại; event live cũ hơn thời điểm này không mở sự cố hồi tố.
Hành động quản trị gần nhất ghi ở pipeline_runtime_status component cpu_rule_admin;
lưu stdout của mỗi lần publish/disable trong hồ sơ thay đổi để giữ lịch sử quản trị đầy đủ.

7. Worker reload registry tại batch boundary. GET `/api/v1/rules/cpu_high_temperature/revisions/1`
   để kiểm tra acceptance/heartbeat, không coi cờ enabled là bằng chứng worker đã nhận.
8. Trên API có cấu hình alert API hiện hành, GET `/api/v1/alerts?rule_key=cpu_high_temperature`;
   detail/events/history phải khớp sensor, giá trị, đơn vị, threshold, evidence và phiên bản.
   Sử dụng cơ chế auth hiện có của môi trường. Không bật chế độ lab thay cho kiểm soát truy cập production.

## Theo dõi và xử lý sự cố

- Theo dõi worker state, accepted registry, pending/failed, coverage/clock gaps, cache pressure,
  latency batch và guard samples (có component_id/sensor_id), không chỉ số lượng alert.
- `CPU_ORDERING_AMBIGUOUS`: cùng thời điểm nguồn có giá trị khác nhau. Giữ checkpoint/alert đã commit,
  không quyết định theo thứ tự nhận hay UUID. Đối soát nguồn và ghi quyết định; không tự skip event.
- `CPU_HISTORY_INCOMPLETE_OR_LIMIT`: thiếu fact so với checkpoint hoặc vượt 20.000 quan sát mỗi lần
  rebuild. Khôi phục history/đối soát có kiểm soát trước khi retry. Không reset checkpoint về rỗng.
- `CPU_GROUP_REBUILD_BARRIER`: nhóm có rebuild chưa giải quyết; nhóm sensor khác vẫn được xử lý.
- Sai kiểu/đơn vị/identity/time: xem disposition/guard và raw gốc; không tự đoán C hay CPU mặc định.
- Im lặng không phục hồi. Mất luồng đo cần cảnh báo giám sát collector/coverage riêng.
- Tín hiệu recovered không tự đóng workflow. ACK/CLOSE dùng API operator hiện có; CLOSE cần
  recovered có evidence và state_version đúng. Sự cố đã đóng giữ nguyên trước event cũ.
- Không chèn/sửa checkpoint, đổi attributes của event đã commit, hoặc xóa evidence để "làm xanh".

## Tắt/rollback

Lệnh sau **ghi DB, dừng mở nhóm mới**, vẫn giữ owner revision để xử lý sự cố chưa đóng:

```powershell
python -m tools.cpu_temperature_rule disable --actor operator-name --reason "N42-66 controlled rollback"
```

Để rollback ngưỡng, publish lại revision cũ có cùng nội dung, hoặc tạo revision mới có cấu hình
đã kiểm chứng. Không xóa revision còn được checkpoint/receipt/alert tham chiếu.
Trước rollback binary về bản chưa biết CPU handler, phải xử lý owner/checkpoint/receipt CPU và
chọn bản rollback vẫn hiểu CPU revision; không hạ code làm registry bỏ qua trạng thái bền vững.

## Điều kiện bàn giao vận hành

Đủ test tự động và QA replay; profile nguồn thực tế tương thích contract; ngưỡng thiết bị phù hợp;
API và worker cùng build; worker đã nhận revision; có monitoring/rollback và đầu mối trực vận hành.
Kết quả lab không chứng minh KPI 1.000 msg/s trong 1 giờ hay độ chính xác trên dữ liệu hãng thật.
