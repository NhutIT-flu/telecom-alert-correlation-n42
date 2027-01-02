# Hồ sơ kiểm chứng nâng cấp migration Storage v2 trên dữ liệu hiện hữu (N42-113)

- **Ticket Jira:** `N42-113` — `[BE2] [Lưu trữ] - Kiểm chứng nâng cấp migration Storage v2 trên dữ liệu hiện hữu`
- **Pull Request:** PR `#80` — nhánh `feature/N42-113-storage-v2-migration-upgrade`
- **Phụ thuộc & Truy vết:** `N42-30`, `N42-62`, `N42-84` · `FR-06` · `NFR-07` · Bàn giao migration đã kiểm chứng cho `N42-87` (QA) và ghi nhận lưu ý khôi phục cho `N42-89`
- **Base Commit SHA khi chạy kiểm chứng:** `3664f08b4d4c15c32765c6b6685e75bc1d4c4bef`
- **SHA-256 nguồn kiểm chứng thực tế:**
  - `app/store/migration_runner.py`: `6c56eb59d1c516ab6959fe97e35b86b8e069ddf30332806528b28f3e6b39b263`
  - `docs/evidence/N42-113/reconcile_storage_v2.sql`: `598632d882dc2e5878ca57efa791e1c257739ace67e749d2d95587f434d7b016`
- **Môi trường kiểm chứng:** Windows Docker Desktop, container cô lập từ image ghim trong Compose `timescale/timescaledb:latest-pg16@sha256:322ae364eca3321cf2a48f1ef31213b87843413b3cf8feeebf54e999a26bb731` (PostgreSQL `16.15`, TimescaleDB `2.31.0`)
- **Người thực hiện:** Phạm Tấn Thành (BE2)
- **Thời gian chạy thực tế (UTC):** `2026-12-30T13:54:14Z` → `2026-12-30T13:54:56Z`
- **Tệp bằng chứng đi kèm:**
  - [result.json](result.json): Kết quả máy đọc được (`overall_status: PASS`), danh mục SHA-256 của 9 tệp migration, số dòng, MD5 digest dữ liệu trước/sau và kết quả đầy đủ 4 kịch bản A/B/C/D (gồm 7 ca từ chối baseline thiếu/sai định nghĩa khóa, index, biểu thức `CHECK` và 4 ca từ chối lịch sử sai).
  - [transcript.txt](transcript.txt): Nhật ký thực thi đầy đủ và kết quả SQL đối soát trước/sau trên các bản sao DB lab (đã khử mọi thông tin xác thực, chỉ dùng dữ liệu giả lập).
  - [reconcile_storage_v2.sql](reconcile_storage_v2.sql): Bộ truy vấn SQL chỉ đọc dùng để đối soát lịch sử phiên bản (`contiguous_from_step1`), bảng, hypertable/chunk, chỉ mục, toàn bộ khóa chính / khóa locator / FK bắt buộc, định nghĩa biểu thức `CHECK` (`pg_get_constraintdef`), số bản ghi, quan hệ toàn vẹn và MD5 digest trước/sau nâng cấp.

---

## 1. Danh mục phiên bản Migration Storage v2 đã kiểm chứng (Bàn giao cho QA / N42-87)

Trình chạy nâng cấp [app/store/migration_runner.py](../../../app/store/migration_runner.py) (CLI: [tools/migrate_storage_v2.py](../../../tools/migrate_storage_v2.py)) lưu lịch sử phiên bản tại bảng riêng `n42_meta.schema_migrations` (chỉ tạo sau khi vượt qua đầy đủ bước kiểm tra preflight, tách khỏi `public` để giữ nguyên hợp đồng 9 bảng của `20261201_n42_storage_v2_verify.sql` khi bootstrap mới và ngăn role ứng dụng sửa lịch sử migration). Mỗi bước thực thi SQL và ghi nhận phiên bản trong **cùng một transaction PostgreSQL nguyên tử**.

Trước khi thực thi bất kỳ câu SQL hay tạo bảng tracking nào, runner thực hiện **2 cổng kiểm tra preflight nghiêm ngặt**:
1. **Preflight lịch sử migration (`validate_migration_history`):** Từ chối ngay bằng `MigrationHistoryError` / `MigrationChecksumError` (giữ nguyên schema và lịch sử đã ghi) nếu phát hiện version lạ không thuộc manifest, trùng `sequence_no`, sai thứ tự `sequence_no` / `applied_at`, lịch sử không bắt đầu từ bước 1 hoặc bị khuyết bước ở giữa (ví dụ đã có bước 5 nhưng mất dòng bước 4), `execution_mode` không hợp lệ, hoặc sai lệch SHA-256.
2. **Preflight ràng buộc baseline (`inspect_baseline_state`):** Chỉ cho phép ghi nhận `baseline_adopted` khi DB hiện hữu có đủ:
   - 9 bảng cốt lõi Storage v2 (không có bảng/cột legacy N42-16), domain `public.n42_correlation_scope` và hypertable `events(received_at)`.
   - Toàn bộ **15 khóa chính / khóa locator `UNIQUE`** đúng tập cột & thứ tự (gồm `pk_events_v2`, `uq_events_scope_v2`, `uq_raw_creator_identity_v2`, `pk_alert_events_v2`, `uq_alert_id_scope`, `uq_rules_key_version`).
   - Toàn bộ **10 khóa ngoại (`FOREIGN KEY`)** đã `convalidated=true` (trong đó `fk_event_creator_v2` bắt buộc `DEFERRABLE INITIALLY DEFERRED`).
   - Toàn bộ **3 unique partial indexes** (`uq_raw_creator_per_event`, `uq_rules_one_enabled_revision`, `uq_alerts_open_group`) khớp đầy đủ access method `btree`, danh sách/thứ tự cột key và biểu thức điều kiện `WHERE` (`pg_get_expr`).
   - Toàn bộ **15 ràng buộc `CHECK` đặt tên (`ck_*`)** và **11 biểu thức `CHECK` cấp cột/bảng** đều phải `convalidated=true`, `NOT connoinherit` và **khớp chính xác biểu thức thực tế** (`pg_get_constraintdef`), đặc biệt bảo vệ:
     - **Vòng đời & bằng chứng `alerts`:** `ck_alert_close_requires_recovery`, `ck_alert_signal_status`, `ck_alert_workflow_status`, `ck_alert_seen_order`, `ck_alert_evidence_object`, `event_count >= 1`, `state_version > 0`.
     - **Cặp locator `event_id` / `event_received_at` & `last_event_id` / `last_event_received_at`:** `ck_raw_event_locator_v2` (`(event_id IS NULL) = (event_received_at IS NULL)`), `ck_raw_parse_link_v2`, `ck_raw_creator_time_v2`, `ck_rule_group_locator_v2` (`(last_event_id IS NULL) = (last_event_received_at IS NULL)`).
     - **Thời gian, bằng chứng & cấu hình luật:** `ck_events_v2_time`, `ck_events_v2_json`, `ck_alert_events_effective_v2`, `ck_rules_enabled_config`, `ck_raw_failed_reason`, `ck_raw_processing_metadata_v2`.

| Thứ tự | Mã phiên bản (`version`) | Tệp SQL trong repo | SHA-256 thực tế | Vai trò |
|---:|---|---|---|---|
| 1 | `20261201_01_storage_v2_fresh` | `docker/migrations/20261201_n42_storage_v2_fresh.sql` | `a704a4ea8fccf821570c1cf13466e0ab1aa4cebbd03a04373377fbcac1f1a413` | Baseline 9 bảng gốc Storage v2 + hypertable `events(received_at)` (`baseline_adopted` khi vượt qua kiểm tra đủ khóa/FK/index/biểu thức CHECK) |
| 2 | `20261210_01_n42_38_activation_guard` | `docker/migrations/20261210_n42_38_activation_guard.sql` | `611f6dd1460068a5e5b9041286e75a8e8a1110db266fef683d25506e96c8ce49` | Trigger khóa bất biến `rules.activated_at` lần kích hoạt đầu |
| 3 | `20261210_02_n42_38_seed_rules` | `docker/migrations/20261210_n42_38_seed_rules.sql` | `e20566db9904ed684493e3da8770f8c78bcd0a92637af10baa3f785e5b4f5fd2` | Seed cấu hình luật `interface_link_flap` v1 (bảo toàn luật khác sẵn có) |
| 4 | `20261210_03_n42_65_evidence_roles` | `docker/migrations/20261210_n42_65_evidence_roles.sql` | `94687c3c3ae290424d8cdec4c6a690c23262b15ab9314878d16c94b91a559d99` | Mở rộng `relation_type` (`correlated`, `trigger`, `supporting_down`, `recovery`, `supporting_reason`), view `alert_evidence_counts`, `ck_alert_evidence_object` |
| 5 | `20261213_01_n42_67_events_query_index` | `docker/migrations/20261213_n42_67_events_query_index.sql` | `4bd16dfafd79095876f74754cd642e0926bd1e0371f3e105d721563d7ba18b9b` | Cột sinh `effective_ts` `STORED` + 2 partial indexes phân trang trên `public.events` |
| 6 | `20261213_02_default_rules` | `docker/default-rules.sql` | `2f3c29ca0d14e078c30c9c4aa87474d06fb64983e58bf6290c10121276b8fc75` | Bootstrap rule mặc định khi `public.rules` còn trống (no-op nếu đã có rule) |
| 7 | `20261215_01_n42_004_event_stream` | `docker/migrations/20261215_n42_004_event_stream.sql` | `48a5852a36da3f2a2c889898530e11ee7dccfa8481aebd338ff617eef3ddae90` | Bảng `event_stream_counter` và `event_stream_outbox` cho SSE event |
| 8 | `20261215_02_n42_alert_stream` | `docker/migrations/20261215_n42_alert_stream.sql` | `1b66790fa4475540cff7f68c92eb637e322dcfeabc81a319ab30b07350e79c21` | Bảng `alert_stream_counter`, `alert_stream_outbox` và trigger `trg_alert_stream_publish` |
| 9 | `20261215_03_n42_user_auth` | `docker/migrations/20261215_n42_user_auth.sql` | `969464312be025134833aa36ea57dc7d7814a2a3dc66389987abdcc63051741d` | Bảng `n42_users`, `n42_user_roles`, `n42_web_sessions`, `n42_security_audit` |
| Hậu kiểm | `docker/init-app-role.sh` | `docker/init-app-role.sh` | Đồng bộ quyền least-privilege | Cấp quyền tối thiểu cho `n42_app` / `n42_pipeline_app` trên toàn bộ 17 bảng `public` |

---

## 2. Bảng đối chiếu Expected / Actual theo Acceptance Criteria & Review PR #80 (Bàn giao QA / N42-87)

| Tiêu chí / Ca kiểm thử | Nội dung kiểm tra trên bản sao TimescaleDB | Expected | Actual (`result.json`, `transcript.txt` & `pytest`) | Kết luận |
|---|---|---|---|---|
| **AC1 · Nâng cấp trên dữ liệu hiện hữu & chạy lại lần hai (Idempotency)** | **Kịch bản A** (clone chỉ đọc từ volume lab `telecom-alert-correlation-n42_n42-db-data`: 10 `raw_syslogs` + 10 `events`) & **Kịch bản B** (DB lab cô lập dựng từ `20261201_n42_storage_v2_fresh.sql`, nạp dữ liệu đa chunk 3 ngày trên đủ 9 bảng) | Trước: `not_initialized` (9 bảng `public`). Sau: ghi đủ 9 version + SHA-256 liên tục `1..9` (`contiguous_from_step1 = t`), nâng lên đủ 17 bảng `public`. Chạy lại lần 2 skip an toàn; sửa nội dung file đã áp bị từ chối | Cả Kịch bản A & B đạt `9 -> 17` bảng `public`, `recorded_count=9, min_seq=1, max_seq=9, contiguous_from_step1=t`. Chạy lại lần 2 qua runner: 9/9 bước `skipped_already_applied` (`0 ms`), digest không đổi. Chạy lại trực tiếp 8 file forward SQL qua `psql -v ON_ERROR_STOP=1`: 8/8 `exit_code=0`, digest không đổi. Sửa thử file bước 2 đã áp: chặn đúng bằng `MigrationChecksumError` | **Đạt (PASS)** |
| **AC2 · Đối soát bản ghi, locator, quan hệ raw/event, evidence, constraints, hypertable & index** | So khớp snapshot + chạy `reconcile_storage_v2.sql` trước/sau nâng cấp và sau `docker restart` | Bảo toàn 100% số bản ghi và MD5 digest dữ liệu; 0 vi phạm FK/locator/scope; hypertable `events` giữ nguyên số chunk; `effective_ts = COALESCE(event_time, received_at)` đúng cho cả `parsed` và `unknown`; đủ 2 partial indexes `N42-67`; đủ 53 PK/UQ/FK `convalidated=t`; role ứng dụng đúng quyền | **Kịch bản A:** `raw_syslogs=10` (`8220a82708b234441e0303dc3728e966`), `events=10` (`c3e0e1e6b88cc55a46c93a32fa28327d`) khớp tuyệt đối trước/sau; `indexes: 39 -> 56`; `0` constraint chưa validate. **Kịch bản B:** giữ nguyên 3 chunk (`events=4`, `raw_syslogs=7` đủ 5 trạng thái; `alerts=2` mở/đóng; `alert_events=3` active/invalidated; `alert_state_history=4`; `rules: 1 -> 2`); toàn bộ 6 MD5 digest khớp 100% qua restart; toàn bộ chỉ số lỗi quan hệ `= 0` | **Đạt (PASS)** |
| **AC3 · Rollback khi migration lỗi & tiếp tục sau khi sửa lỗi** | **Kịch bản C:** Sao lưu `pg_dump -Fc` trước nâng cấp; tiêm lỗi trùng bảng (`SQLSTATE=42P07`) ở cuối bước 5 sau khi đã `ALTER TABLE` thêm cột tạm trong cùng bước | Bước 5 bị lỗi rollback hoàn toàn (không lọt cột tạm, không ghi version 5); `schema_migrations` dừng ở bước 4; dữ liệu hiện hữu không hỏng. Kiểm chứng cả restore về baseline và sửa lỗi rồi chạy tiếp từ bước 5 | Bắt đúng `MigrationExecutionError` tại `20261213_01_n42_67_events_query_index` (`SQLSTATE=42P07`); cột tạm và `effective_ts` được rollback sạch; lịch sử dừng đúng ở 4 version đầu; digest nguyên vẹn. **(C1) Rollback về baseline:** restore `pre_upgrade.dump` khớp 100% 9 bảng, số dòng, constraints và MD5 digests. **(C2) Fix & Resume:** chạy lại bộ SQL chuẩn bỏ qua bước 1..4 và áp bước 5..9 thành công | **Đạt (PASS)** |
| **Preflight Guard 1A · Từ chối baseline thiếu FK / PK / Index hoặc Index đúng tên sai định nghĩa** | **Kịch bản D (5 ca khóa & chỉ mục):** Bỏ `fk_event_creator_v2`, bỏ `pk_alert_events_v2`, bỏ `uq_raw_creator_per_event`, tạo `uq_raw_creator_per_event` đúng tên nhưng sai cột `(event_id)`, tạo `uq_rules_one_enabled_revision` đúng tên nhưng sai `WHERE (NOT enabled)` | Runner từ chối bằng `MigrationIntegrityError`, **không tạo/ghi `baseline_adopted`** (`tracking_table_created=false`, `0` bản ghi), giữ nguyên schema và digest dữ liệu | Cả 5 ca đều `rejected=true`, `tracking_table_created=false`, `recorded_migrations_count=0`, `schema_and_data_preserved=true` | **Đạt (PASS)** |
| **Preflight Guard 1B (Review PR #80) · Từ chối `CHECK` đúng tên nhưng sai biểu thức / `NO INHERIT`** | **Kịch bản D & Pytest (`test_baseline_tampered_check_expression_is_rejected_without_recording`):** (1) Thay `alerts.ck_alert_close_requires_recovery` bằng `CHECK (true)`; (2) Thay `raw_syslogs.ck_raw_event_locator_v2` bằng `CHECK (event_id IS NULL OR event_received_at IS NOT NULL)`; (3) Gắn `NO INHERIT` lên `ck_raw_event_locator_v2`; (4) Khôi phục biểu thức chuẩn rồi chạy nâng cấp | Các ca sai biểu thức / `NO INHERIT` bị từ chối bằng `MigrationIntegrityError` (`sai biểu thức CHECK`), không tạo `n42_meta.schema_migrations`, giữ nguyên schema, constraints và digest dữ liệu; sau khi khôi phục chuẩn thì nâng cấp đủ 9 bước | Cả 3 ca giả mạo `CHECK` đều bị từ chối đúng lỗi (`tracking_table_created=false`, `recorded_migrations_count=0`, `schema_and_data_preserved=true`); sau khi khôi phục biểu thức chuẩn, `run_storage_v2_migrations` ghi nhận `baseline_adopted` + 8 bước `applied` thành công | **Đạt (PASS)** |
| **Preflight Guard 2 · Từ chối lịch sử migration sai trước khi chạy SQL** | **Kịch bản D (4 ca lịch sử):** Trên bản sao đã áp bước 1..5, thử: (1) version lạ `20261299_99_unknown_patch`, (2) còn bước 5 nhưng mất dòng bước 4 `[1,2,3,5]`, (3) mất bước 1 baseline `[2,3,4,5]`, (4) hoán đổi sai thứ tự `sequence_no` bước 2 và 3 | Cả 4 ca dừng ngay bằng `MigrationHistoryError` **trước khi chạy bất kỳ câu SQL nào**, giữ nguyên 9 bảng hiện có ở mốc bước 5 và giữ nguyên lịch sử trong `n42_meta.schema_migrations` | Cả 4 ca đều `caught=true`, `schema_and_history_preserved=true` (không chạy bước 4 hay bước 6..9) | **Đạt (PASS)** |
| **Bộ kiểm thử tự động Pytest (`13/13` ca)** | `python -m pytest -v -rs tests/test_n42_113_storage_v2_migration_upgrade.py` (7 unit tests + 6 ca tích hợp Docker/TimescaleDB thật) | `13 passed, 0 skipped` | `13 passed in 66.75s` (`0 skipped`) | **Đạt (PASS)** |

---

## 3. Hướng dẫn lệnh thực thi từng bước (Bàn giao vận hành Lab, QA & N42-87)

> **Quy tắc an toàn:** Luôn dừng `rule-worker` và `app` trước khi nâng cấp schema trên DB lab theo `docs/BE_STARTUP_OPERATIONS.md` §5.3, và tạo bản sao lưu trước khi chạy lệnh làm thay đổi dữ liệu/schema. Không truyền mật khẩu trực tiếp trên dòng lệnh; nạp DSN qua biến môi trường `MIGRATION_DATABASE_URL`.

### Bước 1 — Kiểm tra trạng thái phiên bản & đối soát trước nâng cấp (**Chỉ đọc — không thay đổi dữ liệu**)

```powershell
# 1. Kiểm tra trạng thái và tính hợp lệ của lịch sử migration hiện tại (exit 1 nếu lịch sử bị sai/khuyết)
python tools/migrate_storage_v2.py status

# 2. Chụp snapshot đối soát JSON trước nâng cấp
python tools/migrate_storage_v2.py reconcile --output reports/n42-113-before.json

# 3. (Tùy chọn) Chạy SQL đối soát chỉ đọc trực tiếp qua psql trong container DB
docker exec -i <TEN_CONTAINER_DB> psql -X -U <OWNER_USER> -d <DB_NAME> -v ON_ERROR_STOP=1 < docs/evidence/N42-113/reconcile_storage_v2.sql
```

### Bước 2 — Sao lưu DB trước khi nâng cấp (**Chỉ đọc DB nguồn, tạo tệp dump trên host**)

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
docker exec <TEN_CONTAINER_DB> pg_dump -U <OWNER_USER> -Fc -f "/tmp/pre_upgrade_$stamp.dump" <DB_NAME>
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }
docker exec <TEN_CONTAINER_DB> pg_restore --list "/tmp/pre_upgrade_$stamp.dump" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "pg_restore --list failed" }
docker cp "<TEN_CONTAINER_DB>:/tmp/pre_upgrade_$stamp.dump" ".\pre_upgrade_$stamp.dump"
if ($LASTEXITCODE -ne 0) { throw "docker cp failed" }
docker exec <TEN_CONTAINER_DB> rm -f "/tmp/pre_upgrade_$stamp.dump"
```

### Bước 3 — Thực thi nâng cấp Migration Storage v2 & đồng bộ quyền Role (**Có thay đổi schema DB**)

```powershell
# 1. Chạy nâng cấp tuần tự qua 9 bước (preflight khóa/FK/index/biểu thức CHECK + lịch sử -> transaction nguyên tử từng bước)
python tools/migrate_storage_v2.py upgrade --output reports/n42-113-upgrade-run.json

# 2. Đồng bộ quyền least-privilege cho role ứng dụng trên các bảng mới (stream outbox, local auth)
docker compose exec -T db sh /docker-entrypoint-initdb.d/30-init-app-role.sh
```

### Bước 4 — Đối soát sau nâng cấp & kiểm tra chạy lại (**Chỉ đọc / No-op khi đã đồng bộ**)

```powershell
# 1. Kiểm tra history_valid=true và toàn bộ 9 bước đã applied/baseline_adopted, khớp SHA-256
python tools/migrate_storage_v2.py status

# 2. Xuất snapshot đối soát sau nâng cấp (exit code 0 xác nhận 0 vi phạm toàn vẹn)
python tools/migrate_storage_v2.py reconcile --output reports/n42-113-after.json
```

### Bước 5 — Xử lý khi một bước migration thất bại (Rollback về bản trước nâng cấp hoặc Sửa & Chạy tiếp)

- **Trạng thái ngay sau lỗi:** Do mỗi bước được bọc trong một transaction cùng bản ghi `n42_meta.schema_migrations`, bước $k$ gặp lỗi sẽ tự rollback hoàn toàn về trạng thái nhất quán cuối bước $k-1$ (kiểm tra bằng `python tools/migrate_storage_v2.py status`).
- **Cách 1 — Sửa nguyên nhân và chạy tiếp (Resume forward):** Khi lỗi do dữ liệu/cấu hình hoặc tệp bước $k$ chưa hợp lệ và các bước $1 \dots k-1$ vẫn đúng chuẩn, sau khi khắc phục chỉ cần chạy lại `python tools/migrate_storage_v2.py upgrade`; runner kiểm tra lại tiền tố $1 \dots k-1$ rồi bỏ qua (`skipped_already_applied`) và thực thi tiếp từ bước $k$ tới bước 9.
- **Cách 2 — Quay hẳn về bản nhất quán trước nâng cấp từ `pre_upgrade_<stamp>.dump`:** Khôi phục vào database sạch theo quy trình tách 4 FK hypertable trong pha `timescaledb_pre_restore()` rồi gắn và validate lại sau `SELECT timescaledb_post_restore();` (chi tiết lệnh đã kiểm chứng tự động trong `tools/verify_n42_113_upgrade.py` Kịch bản C).

### Lệnh tái chạy toàn bộ bài kiểm chứng tự động cô lập & bộ kiểm thử Pytest cho QA (`N42-87`)

```powershell
# 1. Chạy toàn bộ Kịch bản A + B + C + D trên container/volume tạm (không ghi vào volume lab gốc)
python tools/verify_n42_113_upgrade.py --output-dir docs/evidence/N42-113

# 2. Chạy bộ 13 bài kiểm thử đơn vị và tích hợp TimescaleDB của N42-113 (yêu cầu Docker Desktop đang chạy)
python -m pytest -v -rs tests/test_n42_113_storage_v2_migration_upgrade.py
```

---

## 4. Các hạn chế kỹ thuật & lưu ý bàn giao cho N42-87 và N42-89

1. **Hạn chế của `pg_restore` với Foreign Key tham chiếu hypertable TimescaleDB 2.31.0 khi DB đã có dữ liệu (Lưu ý bàn giao cho `N42-89`):**
   - Khi bảng `events` (hypertable) và các bảng tham chiếu (`raw_syslogs`, `alert_events`, `rule_group_states`, và sau nâng cấp có thêm `event_stream_outbox`) **đã có dữ liệu trong chunk**, lệnh `pg_restore --exit-on-error` đơn thuần bên trong `SELECT timescaledb_pre_restore();` sẽ gặp lỗi `SQLSTATE 23503` tại bước `ALTER TABLE ONLY ... ADD CONSTRAINT fk_*_event_v2`. Nguyên nhân là `timescaledb_pre_restore()` tạm tắt DDL event trigger của TimescaleDB, làm `ALTER TABLE ONLY` của PostgreSQL chỉ kiểm tra bảng cha rỗng `ONLY public.events` thay vì các chunk con.
   - **Quy trình khôi phục nhất quán đã kiểm chứng ở Kịch bản C:** Dùng `pg_restore -l` tạo danh sách TOC loại trừ các dòng `FK CONSTRAINT` nối tới hypertable `events` khi chạy `pg_restore --exit-on-error -L` trong pha `pre_restore`, sau đó gọi `SELECT timescaledb_post_restore();` để kích hoạt lại hook TimescaleDB rồi chạy `ALTER TABLE ... ADD CONSTRAINT` gắn và validate lại đủ các FK này (hoặc sao lưu/khôi phục nguyên volume vật lý khi đã dừng container DB).
2. **Migration một chiều (Forward-only) & ranh giới với schema N42-16 cũ:**
   - Repo không duy trì script `DOWN` tự động để xóa bảng/cột đã commit nhằm bảo vệ dữ liệu kiểm toán. Muốn quay hẳn về schema trước khi chạy bước 1..$k-1$ cần khôi phục từ bản sao lưu tạo ở Bước 2.
   - Runner chủ động chặn schema N42-16 cũ (`incidents` / `incident_events` hoặc `events.event_timestamp`) và chặn mọi bản sao Storage v2 bị thiếu hoặc sai định nghĩa khóa locator / FK / partial unique index / biểu thức `CHECK` cốt lõi bằng `MigrationIntegrityError`.
3. **Khóa ghi khi thêm cột sinh `effective_ts` `STORED` (`N42-67` — Lưu ý cho `N42-87`):**
   - Bước `20261213_01_n42_67_events_query_index` tính toán và ghi vật lý cột `effective_ts` `STORED` trên mọi chunk hiện có của `public.events` (~321 ms trên 3 chunk nhỏ ở Kịch bản B, nhưng sẽ giữ khóa DDL lâu hơn nếu nâng cấp trên DB hàng triệu bản ghi). Do đó ở `N42-87`, cần áp dụng đầy đủ chuỗi migration này **trước** khi nạp tập dữ liệu 1 triệu sự kiện hoặc thực hiện trong cửa sổ bảo trì đã dừng ingest/worker.
4. **Đồng bộ quyền cho tên role ứng dụng khác nhau giữa hai cấu hình Compose:**
   - Tệp `20261215_n42_user_auth.sql` chỉ tự cấp quyền nếu role tên là `n42_pipeline_app` (`docker-compose.pipeline.yml`). Với môi trường `docker-compose.yml` dùng role `n42_app`, bắt buộc chạy lại `docker/init-app-role.sh` sau khi nâng cấp (như đã kiểm chứng ở Kịch bản A) để `n42_app` có quyền hợp lệ trên các bảng mới mà vẫn bị chặn `UPDATE/DELETE` trên `n42_security_audit` và bị chặn hoàn toàn khỏi `n42_meta.schema_migrations`.
