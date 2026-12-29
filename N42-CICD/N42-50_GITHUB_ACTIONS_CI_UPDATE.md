# N42-50 — Cập nhật GitHub Actions CI: Kiểm thử đơn vị, tương quan và báo cáo theo Commit SHA

| Nội dung | Thông tin |
| --- | --- |
| Ticket | [N42-50](https://nhutp2945-1793259952237.atlassian.net/browse/N42-50) — `[BE1] [CI] - Tích hợp kiểm thử đơn vị và tương quan trên GitHub Actions (phối hợp QA)` |
| Người thực hiện | Phạm Hoàng Long (BE1) |
| Ngày cập nhật | 29/12/2026 |
| Nhánh làm việc | `feature/N42-50-github-actions-ci-update` (đã merge `origin/main` tới `0bf3b81`) |
| Truy vết & tham chiếu | `AC-08` · `NFR-06` · `TC-OPS-002` · `TC-SEC-001/003` · `N42-10` · `N42-37` · `N42-69` · PR `#77` |
| Trạng thái hiện tại | **Ready for Re-review (giai đoạn đầu sprint)** — Đã xử lý đủ 2 điểm review PR `#77`: (1) tạo role `n42_pipeline_app` và bật `--forbid-skipped` cho `storage-timescaledb` (`test_app_role_cannot_rewrite_security_audit` **PASSED**, `46/46`, `0 skipped` tại `edd2485`), (2) hoàn tất 2 ca Negative probe độc lập trên nhánh `feature/N42-50-ci-negative-probe` / PR `#81` (đã đóng). Còn chờ QA (`Kiệt`) kiểm độc lập cấu hình required status check `Code Quality & Automated Tests` trên `main` và lượt chạy chốt cuối sau `N42-44`/`N42-45` (mốc `14/01/2027`). |

> Lưu ý: Tài liệu này bổ sung phần thay đổi thuộc phạm vi **N42-50**; không ghi đè hồ sơ gốc [docs/GITHUB_ACTIONS_GUIDE.md](../docs/GITHUB_ACTIONS_GUIDE.md) của QA (`N42-10`). Mọi số liệu GitHub Actions bên dưới được trích trực tiếp từ run URL và log thực thi thật; các hạng mục thuộc quyền Admin GitHub Settings được ghi nhận trung thực để TL/QA xác nhận độc lập.

---

## 1. Tóm tắt thay đổi mã nguồn & cấu hình

| Tệp | Nội dung thay đổi |
| --- | --- |
| `.github/workflows/ci.yml` | Giữ nguyên 5 job bắt buộc (`quality`, `security`, `tests`, `smoke`, `rule-db`) và check tổng hợp `Code Quality & Automated Tests`. Tách rõ báo cáo 4 nhóm test gắn Commit SHA, loại `tests/performance` khỏi merge gate, loại chạy lặp 12 file correlation bằng `--cov-append`, mở rộng `rule-db` chạy đủ 34 file PostgreSQL/TimescaleDB (gồm `test_n42_55_db_failover_integrity.py`), tạo role least-privilege `n42_pipeline_app` trên DB test và bật `--forbid-skipped` cho cả `postgres-core` lẫn `storage-timescaledb`. |
| `tools/ci_checks.py` | Bổ sung subcommand `summarize` parse JUnit XML, gắn Commit SHA (`GITHUB_SHA` / `git rev-parse HEAD`), xuất `reports/<group>-summary.json` và bảng Markdown vào `GITHUB_STEP_SUMMARY`, tách rõ `Passed / Failed / Errors / Skipped / XFail`, chống Markdown injection và bảo toàn mã thoát `pytest_exit` khi pytest lỗi trước lúc tạo XML. |
| `tests/test_ci_checks.py` | Bổ sung unit test hồi quy cho `summarize`: gắn SHA + lý do skip, đếm đủ nhiều `<failure>` từ `unittest.subTest` và `<testcase>` chứa cả `<failure>` + `<error>`, phân biệt `@pytest.mark.xfail` dưới `--forbid-skipped`, sanitize Markdown injection + fallback `(unnamed)`, và bảo toàn mã thoát `pytest_exit=2` khi thiếu XML. |

---

## 2. Cơ cấu phân nhóm kiểm thử trên GitHub Actions (`.github/workflows/ci.yml`)

| Job | Nhóm báo cáo (`--group`) | Phạm vi file kiểm thử | Chính sách skip / coverage | Artifact & báo cáo |
| --- | --- | --- | --- | --- |
| `quality` | — | `flake8`, `black --check`, `n42-ai-kit/scripts/validate.py` | Fail-closed (Bash `pipefail`) | `environment.json`, `flake8.txt`, `black.txt`, `ai-kit.txt` |
| `security` | — | `python tools/check_sensitive.py .` | Fail-closed (exit code != 0 chặn merge) | `environment.json`, `security-scan.txt` |
| `tests` | `correlation-unit` | 12 file tương quan không phụ thuộc DB (`test_sliding_window.py`, `test_handler_contract.py`, `test_correlation_input.py`, `test_rule_definition.py`, `test_rule_dispatcher.py`, `test_rule_read_api.py`, `test_rule_registry.py`, `test_rule_startup.py`, `test_bgp_completeness.py`, `test_bgp_history_runtime.py`, `test_bgp_normalization_mapping.py`, `test_bgp_peer_down_core.py`) | `--forbid-skipped`; ghi coverage ban đầu (`--cov=app --cov-report=`) | `correlation-junit.xml`, `correlation-unit-summary.json`, `pytest-correlation.txt` |
| `tests` | `unit-tests` | Toàn bộ `tests/` còn lại (`--ignore=tests/performance`, `--ignore` 12 file `correlation-unit` tránh chạy lặp, `--ignore` 34 file DB chạy ở `rule-db`); giữ riêng lệnh `unittest discover` từ N42-10 | Liệt kê tường minh ca `skipped` + lý do (ví dụ test cần lab ngoài `N42-35`, `N42-73`); gộp coverage đầy đủ qua `--cov=app --cov-append` | `unittest.txt`, `pytest.txt`, `junit-report.xml`, `unit-tests-summary.json`, `coverage.xml`, `coverage-html/` |
| `smoke` | — | `tools/ci_checks.py health` kiểm tra `GET /api/health` trên cổng tạm loopback | Fail-closed | `environment.json`, `uvicorn.log`, `health-check.json` |
| `rule-db` | `postgres-core` | 25 file PostgreSQL/TimescaleDB dùng `N42_TEST_DB_DSN` (12 file cũ + 13 file bổ sung: `test_statistics_postgres.py`, `test_result_committer.py`, `test_rule_health.py`, `test_input_metrics.py`, `test_correlation_history.py`, `test_device_auth_correlation.py`, `test_rule_bootstrap.py`, `test_bgp_pending_regression.py`, `test_bgp_review_regression.py`, `test_coverage.py`, `test_device_auth_channels.py`, `test_device_registry_integration.py`, `test_pr66_authorization.py`) | `--forbid-skipped` (0 ca skip trên TimescaleDB service) | `rule-db.xml`, `rule-db.txt`, `postgres-core-summary.json` |
| `rule-db` | `storage-timescaledb` | 9 file Storage/Auth/TimescaleDB (`test_user_auth.py`, `test_timescaledb_integration.py`, `test_batch_insert_timescaledb_integration.py`, `test_alert_update_stream_timescaledb_integration.py`, `test_events_query_timescaledb_integration.py`, `test_event_raws_postgres_integration.py`, `test_n42_24_cisco_xr_storage_validation.py`, `test_n42_25_juniper_storage_validation.py`, `test_n42_55_db_failover_integrity.py`); bước `db-role` khởi tạo sẵn role `n42_pipeline_app` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOLOGIN`) trước khi chạy | `--forbid-skipped` (ca `test_app_role_cannot_rewrite_security_audit` bắt buộc chạy thật và PASS, 0 ca skip) | `storage-timescaledb.xml`, `storage-timescaledb.txt`, `storage-timescaledb-summary.json` |
| `quality-and-security` | Gate: `Code Quality & Automated Tests` | Yêu cầu cả 5 job (`quality`, `security`, `tests`, `smoke`, `rule-db`) đều `success` | Fail-closed; giữ nguyên tên check cho Branch Protection | `GITHUB_STEP_SUMMARY` |

### Lưu ý về bài tải (`tests/performance/`)
- `tests/performance/` (`test_bgp_rule_load.py`, `test_correlation_load.py`) được loại khỏi job `tests` bắt buộc theo yêu cầu Jira **N42-50**: *"Bài đo hiệu năng chỉ thành điều kiện hợp nhất sau quyết định của nhóm."*

---

## 3. Kết quả kiểm thử local (29/12/2026 — Windows, `.venv` Python 3.14.7)

| Hạng mục kiểm tra | Lệnh thực thi | Kết quả | Ghi chú |
| --- | --- | --- | --- |
| Flake8 | `python -m flake8 app tests tools --count --statistics` | **PASS** (`0` lỗi) | Theo `.flake8` |
| Black | `python -m black --check --diff app tests tools` | **PASS** (`227` file đạt chuẩn) | Theo `pyproject.toml` |
| Security scan (`TC-SEC-001`) | `python tools/check_sensitive.py .` | **PASS** (`760` file, an toàn) | Không lộ credential/IP thật |
| AI Kit validation | `python n42-ai-kit/scripts/validate.py` | **PASS** (`0` lỗi) | 5 cảnh báo template sẵn có |
| Unit test CI, Security & `correlation-unit` | `python -m pytest tests/test_ci_checks.py tests/test_check_sensitive.py <12 correlation files> -q` | **PASS** (`241 passed, 3125 subtests passed, 0 skipped`) | Gồm 4 test hồi quy `summarize` + 223 test `correlation-unit` |
| Đối chiếu `subTest` (`tests/test_lab_control.py`) | `pytest tests/test_lab_control.py` + `ci_checks.py summarize --pytest-exit 1` | **PASS (đối chiếu đếm)** | XML `failures=33` khớp `SUMMARY failed=33`, bảo toàn exit code `1` |
| Kiểm tra YAML & overlap `ci.yml` | `yaml.safe_load` + `ast.parse` bước `db-role` + kiểm tra 46 đường dẫn file | **PASS** | `0` file thiếu; `12` `correlation-unit` + `25` `postgres-core` + `9` `storage-timescaledb` đều nằm trong `--ignore` của `unit-tests` |

---

## 4. Bằng chứng thực thi trên GitHub Actions (`ubuntu-24.04`, Python 3.12, TimescaleDB pg16)

### 4.1. Tổng hợp các lượt chạy Positive & Negative (`TC-OPS-002`, `TC-SEC-003`)

| Lượt chạy | Nhánh / PR | Commit SHA (Head / PR Merge SHA) | Run URL (`pull_request` / `push`) | Kết quả chi tiết & Exit code | Gate `Code Quality & Automated Tests` & Trạng thái Merge |
| --- | --- | --- | --- | --- | --- |
| **Positive (lần 1 — trước review)** | `feature/N42-50-github-actions-ci-update` / [PR #77](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/77) | `a1465f3f339c` | Run trước sửa (6/6 xanh) | `correlation-unit` 223 pass · `unit-tests` 704 pass / 15 skip · `postgres-core` 284 pass · `storage-timescaledb` 33 pass / **1 skip** (`test_app_role_cannot_rewrite_security_audit`) | **SUCCESS** — Lead Request Changes xử lý 1 skip quyền DB và bổ sung 2 ca Negative |
| **Positive (lần 2 — sau sửa Điểm 1 & đồng bộ `main`)** | `feature/N42-50-github-actions-ci-update` / [PR #77](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/77) | Head: `edd24854f3ea5aa9ad8588786a244e773caccde8`<br>PR merge: `3cdb8b36a22ce62b9049c73e87133970563c1455` | PR: [52474032914](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/52474032914)<br>Push: [52474029542](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/52474029542) | **6/6 job SUCCESS** (`0` lỗi):<br>• `correlation-unit`: **223/223 pass, 0 skip** (`--forbid-skipped`)<br>• `unit-tests`: **692 pass, 0 fail, 15 skip** (6 ca `N42-35` + 9 ca `N42-73` cần QA lab ngoài)<br>• `postgres-core`: **284/284 pass, 0 skip** (`--forbid-skipped`)<br>• `storage-timescaledb`: **46/46 pass, 0 skip** (`--forbid-skipped`), `n42_pipeline_app` đã provision và `test_app_role_cannot_rewrite_security_audit` **PASSED** | **SUCCESS** (`quality`, `security`, `tests`, `smoke`, `rule-db` đều `success`) |
| **Negative 1 (`TC-OPS-002` — Test cố tình fail)** | `feature/N42-50-ci-negative-probe` / [PR #81](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/81) *(Closed, không merge)* | Head: `952f3d66b2db5604849e974c8659e3049dd300ef`<br>PR merge: `817ca3e0dfedb2a46a65d116ff7c09be2f317910` | PR: [52475217073](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/52475217073)<br>Push: [52475057172](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/52475057172) | Chỉ `tests` fail (`tests/test_n42_50_negative_probe.py::test_intentional_ci_failure_probe FAILED`; `unit-tests`: `708 total \| 692 pass \| 1 fail \| 15 skip`; **exit code `1`**). 4 job còn lại (`quality`, `security`, `smoke`, `rule-db`) đều `success`. | **FAILURE** (**exit code `1`** — `tests: failure`). PR `#81` hiển thị **Merging is blocked** (`mergeStateStatus: BLOCKED`). |
| **Negative 2 (`TC-SEC-003` — Security scan fail với mẫu giả)** | `feature/N42-50-ci-negative-probe` / [PR #81](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/81) *(Closed, không merge)* | Head: `7338cad3602274c59e10fa3d75acea62700e1718` | PR: [52476637717](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/52476637717)<br>Push: [52476628651](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/52476628651) | Chỉ `security` fail (`[CẢNH BÁO] Lộ mật khẩu trong code tại N42-CICD/n42_50_synthetic_security_probe.txt:2` → `[!] PHÁT HIỆN: Có 1 điểm...`; **exit code `1`**). 4 job còn lại (`quality`, `tests`, `smoke`, `rule-db`) đều `success`. | **FAILURE** (**exit code `1`** — `security: failure`). PR `#81` hiển thị **Merging is blocked** (`mergeStateStatus: BLOCKED`). |

### 4.2. Trích log xác minh ca kiểm quyền Audit Log trên TimescaleDB (`edd2485`, Run [52474032914](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/runs/52474032914))
```text
PostgreSQL & TimescaleDB integration | Provision least-privilege app role in test DB:
  Provisioned least-privilege role n42_pipeline_app (NOSUPERUSER, NOCREATEDB, NOCREATEROLE).
PostgreSQL & TimescaleDB integration | Storage, auth & TimescaleDB integration tests:
  tests/test_user_auth.py::test_app_role_cannot_rewrite_security_audit PASSED [ 21%]
  ### CI Test Summary: `storage-timescaledb` (`3cdb8b36a22c`)
  | `storage-timescaledb` | `3cdb8b36a22ce62b9049c73e87133970563c1455` | 46 | 46 | 0 | 0 | 0 | 0 |
```

### 4.3. Ghi nhận trung thực về Branch Protection trên `main` (cần TL/QA kiểm tra độc lập)
- Trên PR `#81`, GitHub khóa nút **Merge pull request** (`mergeStateStatus: BLOCKED`, hiển thị **Merging is blocked**).
- Tuy nhiên, trên giao diện PR `#81` ở cả 2 ca Negative:
  - Dòng lý do chặn merge hiển thị *"New changes require approval from someone other than the last pusher"* (`Review required`).
  - **Không thấy nhãn `Required`** bên cạnh check `N42 CI Pipeline / Code Quality & Automated Tests (pull_request)`. Tài khoản BE1 không có quyền Admin đọc Branch Protection settings qua GitHub API (`branches/main/protection/required_status_checks` trả `404`, `rules/branches/main` trả `[]`).
- **Đề nghị phối hợp:** Nhờ TL (`Nhựt`) và QA (`Kiệt`) kiểm tra trực tiếp trong **GitHub Settings → Branches → Branch protection rules của `main`** để xác nhận đã bật **`Require status checks to pass before merging`** và gắn đúng check **`Code Quality & Automated Tests`** làm required status check (bật bổ sung nếu chưa tick).

### 4.4. Phụ thuộc chờ lượt chạy chốt cuối (mốc `14/01/2027`)
- `N42-44` (`[BE3] [Tương quan] - Phát hiện sự cố Link Flap`) — hiện `To Do` (Minh - BE3).
- `N42-45` (`[BE3] [Tương quan] - Gom cảnh báo mất nguồn điện và cảnh báo SYN Flood từ log có sẵn`) — hiện `To Do` (Minh - BE3).
- Khi BE3 merge test của `N42-44` và `N42-45` vào `main`, đồng bộ lại nhánh `N42-50` để chạy lượt cuối và bàn giao QA (`Kiệt`) kiểm độc lập trước khi đề xuất `Done`.
