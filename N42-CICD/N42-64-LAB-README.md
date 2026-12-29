# Lab riêng N42-64

Code ứng dụng: `c768c21ef826cc18c17b4e1f712870b7c079bb1c` trên nhánh `feature/N42-64-ip-conflict-rule`, được bind mount chỉ đọc vào `/app`. Image runtime có sẵn cung cấp Python/dependency; mã chạy lấy từ worktree N42-64.

## Kết quả thực chạy: PASS

Run `20261229T134017Z` kích hoạt rule lúc **2026-12-29 13:40:26 UTC**, kết thúc kiểm tra lúc **13:45:44 UTC**.

| Kiểm tra | Thực tế |
| --- | --- |
| UDP thật → parser → DB → worker → API | Đạt; bốn bản tin dương ban đầu tạo hai alert và bốn liên kết evidence. |
| VLAN100/default | Một alert với ba bằng chứng ban đầu, gồm bản tin thiếu MAC và MAC thay đổi. |
| VLAN200/tenant-B | Alert riêng cho cùng IP; một bằng chứng. |
| Quiet 300 giây thực | Cả hai RECOVER, effective_at lần lượt 13:45:28.476642 và 13:45:28.777700 UTC; workflow vẫn new. Không sửa clock/cutoff để tăng tốc. |
| Tái phát sau RECOVER | Alert VLAN100 trở lại active với cùng ID; count tích lũy tăng thành 4. |
| VLAN300 không có mapping | INVALID_FOR_RULE, không tạo alert thứ ba; diagnostic/guard được giữ lại. |
| Tổng sau các ca | 7 event gồm 1 bản tin dò nguồn Cisco và 6 DUPADDR; 2 alert, 5 evidence. |
| Sức khỏe cuối lượt | API/normalizer running, worker healthy/running; các container lab cũ vẫn Exited. |

Trạng thái dữ liệu cuối: VLAN100 active sau tái phát, VLAN200 recovered. Guard của ca âm VLAN300 có thể chặn quiet tiếp theo của thiết bị thử; xem phần lưu ý bên dưới. Đây là kết luận smoke test DEV trên lab riêng, chưa là chữ ký nghiệm thu QA.

## Dịch vụ và cấu hình

| Dịch vụ | Container / địa chỉ |
| --- | --- |
| DB PostgreSQL 16 / TimescaleDB | `n42-64-live-db`, `127.0.0.1:65464`, database `n42_64_lab` |
| API + normalization + UDP receiver | `n42-64-live-api`, [API docs](http://127.0.0.1:18064/docs) |
| Health normalization | [pipeline health](http://127.0.0.1:18064/api/pipeline/health) |
| Correlation worker | `n42-64-live-worker`; cùng DB và scope `live` của lab riêng |
| UDP Syslog | `127.0.0.1:15564` → UDP 5514 trong API container |
| Network Docker | `n42-64-live-net`; port publish chỉ bind localhost |
| Đọc sự cố | [IP conflict alerts](http://127.0.0.1:18064/api/v1/alerts?rule_key=ip_conflict) |
| Đọc revision | [rule revision 1](http://127.0.0.1:18064/api/v1/rules/ip_conflict/revisions/1) |

Thiết bị tổng hợp `nexus-n42-64-lab`, UUID `00000000-0000-4000-8000-000000000064`. Nguồn UDP đi qua Docker bridge của máy lab; IP allowlist được ghi trong evidence cấu hình, không phải địa chỉ thiết bị production.

Mapping: VLAN100 → VRF `default`; VLAN200 → VRF `tenant-B`; VLAN300 cố ý không có mapping để kiểm ca âm. File mapping có version/reference, được nạp khi API normalization khởi động.

Rule `ip_conflict`, version `1`, handler revision `1`, severity 4, cửa sổ 60 giây, ngưỡng 1, quiet 300 giây. Rule được kích hoạt **chỉ trong DB riêng này**; seed trong mã nguồn vẫn disabled.

Clock proof chỉ áp dụng nguồn tổng hợp cùng máy. Runner đo chênh lệch clock host/DB và lưu kết quả; margin cấu hình 1.000 ms. Không áp chứng cứ này cho thiết bị mạng bên ngoài.

## Evidence

Run chính: `lab-n42-64-20261229T134017Z`.

- [Kết quả và các bước thực thi](lab-n42-64-20261229T134017Z/result.json).
- [Cấu hình mapping](lab-n42-64-20261229T134017Z/network-context.json).
- [Thiết bị và nguồn UDP](lab-n42-64-20261229T134017Z/device-config.json).
- [Các bản tin được phát](lab-n42-64-20261229T134017Z/sent-inputs.json).
- [Trạng thái ACTIVE](lab-n42-64-20261229T134017Z/01-active.json).
- [Trạng thái sau quiet thực tế](lab-n42-64-20261229T134017Z/02-recovered.json).
- [Tái phát và ca VLAN không có mapping](lab-n42-64-20261229T134017Z/03-recurrence-and-unknown-domain.json).

Trong `result.json`, chỉ coi lần chạy đạt khi `status=PASS` và `phase=COMPLETE`. Các snapshot sau quiet chỉ tồn tại khi runner đã thực sự chạy tới bước đó.

Runner chờ đồng hồ thật đủ 300 giây; không sửa timestamp DB, cutoff, watermark hoặc ngưỡng để tăng tốc. Đối soát raw/event/alert/evidence/history/checkpoint trong DB và đọc lại API HTTP thật.

Hai lần chuẩn bị trước được giữ báo cáo riêng: network `internal` của Docker Desktop không publish được cổng host; mẫu generic ISO dùng dò nguồn không được parser hỗ trợ và tạo coverage gap. Chỉ container/network do các lần thử đó tạo mới bị dọn; các container lab cũ không được khởi động hoặc sửa.

- [Lần chuẩn bị lỗi port binding](lab-n42-64-20261229T133708Z/result.json).
- [Lần chuẩn bị lỗi mẫu dò nguồn](lab-n42-64-20261229T133858Z/result.json).
- [Manifest và hash artifact](N42-64-lab-manifest.json).

## Đọc log và dừng lab

```powershell
docker logs --tail 80 n42-64-live-api
docker logs --tail 80 n42-64-live-worker
docker exec n42-64-live-worker python -m app.workers.rule_health

# Khi không cần chạy thêm, chỉ dừng ba container N42-64:
docker stop n42-64-live-worker n42-64-live-api n42-64-live-db
```

Các file `app.env` và `db.env` trong thư mục run chứa credential lab tự sinh, đã được Git ignore. Không đưa hai file này vào gói evidence chia sẻ. Dùng chúng cục bộ khi cần quản trị DB lab, không sao chép credential vào báo cáo.

Sau ca âm VLAN300, một diagnostic guard không có mapping được giữ để đối soát. Guard có thể chặn quiet recovery của thiết bị thử theo chính sách an toàn; đây là trạng thái mẫu âm, không phải bằng chứng thiết bị đã an toàn. Không gỡ guard bằng cách sửa thẳng dữ liệu bằng chứng. Có thể đọc snapshot trước ca âm để kiểm chứng recovery đã chạy.

Tái lập từ đầu bằng `run_n42_64_lab.py --run-id <UTC-run-id-mới>` cần tên container/network và các cổng trên chưa bị chiếm. Script từ chối ghi đè lab đang tồn tại; dừng container chưa tự giải phóng tên. Việc xóa hoặc lưu trữ lab cũ phải được thực hiện có chủ đích sau khi giữ evidence.

Đây là smoke test tích hợp trên dữ liệu tổng hợp, chưa thay cho nghiệm thu độc lập của QA, benchmark W13 hoặc kiểm chứng Nexus thật. Người dùng đã yêu cầu commit/push script và evidence lab lên nhánh N42-64; chưa tạo PR.
