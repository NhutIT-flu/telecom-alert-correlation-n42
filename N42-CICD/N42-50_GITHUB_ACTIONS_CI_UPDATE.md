# N42-50 — Cập nhật GitHub Actions CI: Kiểm thử đơn vị, tương quan và báo cáo theo Commit SHA

| Nội dung | Thông tin |
| --- | --- |
| Ticket | [N42-50](https://nhutp2945-1793259952237.atlassian.net/browse/N42-50) — `[BE1] [CI] - Tích hợp kiểm thử đơn vị và tương quan trên GitHub Actions (phối hợp QA)` |
| Người thực hiện | Phạm Hoàng Long (BE1) |
| Ngày cập nhật | 25/12/2026 |
| Nhánh làm việc | `feature/N42-50-github-actions-ci-update` (từ `49f4b62` trên `main`) |
| Truy vết & tham chiếu | `AC-08` · `NFR-06` · `TC-OPS-002` · `TC-SEC-001/003` · `N42-10` · `N42-37` · `N42-69` |
| Trạng thái hiện tại | **In Progress** — Hoàn tất giai đoạn đầu sprint (cấu hình workflow, công cụ tổng hợp SHA, kiểm thử local); chờ chạy xác minh Positive/Negative trên GitHub Actions và lượt chạy cuối sau `N42-44`/`N42-45` (mốc `14/01/2027`). |

> Lưu ý: Tài liệu này bổ sung phần thay đổi thuộc phạm vi **N42-50**; không ghi đè hồ sơ gốc [docs/GITHUB_ACTIONS_GUIDE.md](../docs/GITHUB_ACTIONS_GUIDE.md) của QA (`N42-10`). Không khẳng định CI GitHub Actions đã pass hoặc branch protection đã xác minh cho đến khi có run URL và SHA chạy thật trên GitHub.

---

## 1. Tóm tắt thay đổi mã nguồn & cấu hình

| Tệp | Nội dung thay đổi |
| --- | --- |
| `.github/workflows/ci.yml` | Giữ nguyên 5 job bắt buộc (`quality`, `security`, `tests`, `smoke`, `rule-db`) và check tổng hợp `Code Quality & Automated Tests`. Tách rõ báo cáo 4 nhóm test gắn Commit SHA, loại `tests/performance` khỏi merge gate, loại chạy lặp 12 file correlation bằng `--cov-append`, và mở rộng `rule-db` chạy đủ 33 file PostgreSQL/TimescaleDB. |
| `tools/ci_checks.py` | Bổ sung subcommand `summarize` parse JUnit XML, gắn Commit SHA (`GITHUB_SHA` / `git rev-parse HEAD`), xuất `reports/<group>-summary.json` và bảng Markdown vào `GITHUB_STEP_SUMMARY`, tách rõ `Passed / Failed / Errors / Skipped / XFail`, chống Markdown injection và bảo toàn mã thoát `pytest_exit` khi pytest lỗi trước lúc tạo XML. |
| `tests/test_ci_checks.py` | Bổ sung unit test hồi quy cho `summarize`: gắn SHA + lý do skip, đếm đủ nhiều `<failure>` từ `unittest.subTest` và `<testcase>` chứa cả `<failure>` + `<error>`, phân biệt `@pytest.mark.xfail` dưới `--forbid-skipped`, sanitize Markdown injection + fallback `(unnamed)`, và bảo toàn mã thoát `pytest_exit=2` khi thiếu XML. |

---

## 2. Cơ cấu phân nhóm kiểm thử trên GitHub Actions (`.github/workflows/ci.yml`)

| Job | Nhóm báo cáo (`--group`) | Phạm vi file kiểm thử | Chính sách skip / coverage | Artifact & báo cáo |
| --- | --- | --- | --- | --- |
| `quality` | — | `flake8`, `black --check`, `n42-ai-kit/scripts/validate.py` | Fail-closed (Bash `pipefail`) | `environment.json`, `flake8.txt`, `black.txt`, `ai-kit.txt` |
| `security` | — | `python tools/check_sensitive.py .` | Fail-closed (exit code != 0 chặn merge) | `environment.json`, `security-scan.txt` |
| `tests` | `correlation-unit` | 12 file tương quan không phụ thuộc DB (`test_sliding_window.py`, `test_handler_contract.py`, `test_correlation_input.py`, `test_rule_definition.py`, `test_rule_dispatcher.py`, `test_rule_read_api.py`, `test_rule_registry.py`, `test_rule_startup.py`, `test_bgp_completeness.py`, `test_bgp_history_runtime.py`, `test_bgp_normalization_mapping.py`, `test_bgp_peer_down_core.py`) | `--forbid-skipped`; ghi coverage ban đầu (`--cov=app --cov-report=`) | `correlation-junit.xml`, `correlation-unit-summary.json`, `pytest-correlation.txt` |
| `tests` | `unit-tests` | Toàn bộ `tests/` còn lại (`--ignore=tests/performance`, `--ignore` 12 file `correlation-unit` tránh chạy lặp, `--ignore` 33 file DB chạy ở `rule-db`); giữ riêng lệnh `unittest discover` từ N42-10 | Liệt kê tường minh ca `skipped` + lý do (ví dụ test cần lab ngoài `N42-35`, `N42-73`); gộp coverage đầy đủ qua `--cov=app --cov-append` | `unittest.txt`, `pytest.txt`, `junit-report.xml`, `unit-tests-summary.json`, `coverage.xml`, `coverage-html/` |
| `smoke` | — | `tools/ci_checks.py health` kiểm tra `GET /api/health` trên cổng tạm loopback | Fail-closed | `environment.json`, `uvicorn.log`, `health-check.json` |
| `rule-db` | `postgres-core` | 25 file PostgreSQL/TimescaleDB dùng `N42_TEST_DB_DSN` (12 file cũ + 13 file bổ sung: `test_statistics_postgres.py`, `test_result_committer.py`, `test_rule_health.py`, `test_input_metrics.py`, `test_correlation_history.py`, `test_device_auth_correlation.py`, `test_rule_bootstrap.py`, `test_bgp_pending_regression.py`, `test_bgp_review_regression.py`, `test_coverage.py`, `test_device_auth_channels.py`, `test_device_registry_integration.py`, `test_pr66_authorization.py`) | `--forbid-skipped` (0 ca skip trên TimescaleDB service) | `rule-db.xml`, `rule-db.txt`, `postgres-core-summary.json` |
| `rule-db` | `storage-timescaledb` | 8 file Storage/Auth/TimescaleDB (`test_user_auth.py`, `test_timescaledb_integration.py`, `test_batch_insert_timescaledb_integration.py`, `test_alert_update_stream_timescaledb_integration.py`, `test_events_query_timescaledb_integration.py`, `test_event_raws_postgres_integration.py`, `test_n42_24_cisco_xr_storage_validation.py`, `test_n42_25_juniper_storage_validation.py`) | Ghi rõ mọi ca `skipped` + lý do thực tế (nếu có, ví dụ thiếu role `n42_pipeline_app` trên DB test) | `storage-timescaledb.xml`, `storage-timescaledb.txt`, `storage-timescaledb-summary.json` |
| `quality-and-security` | Gate: `Code Quality & Automated Tests` | Yêu cầu cả 5 job (`quality`, `security`, `tests`, `smoke`, `rule-db`) đều `success` | Fail-closed; giữ nguyên tên check cho Branch Protection | `GITHUB_STEP_SUMMARY` |

### Lưu ý về bài tải (`tests/performance/`)
- `tests/performance/` (`test_bgp_rule_load.py`, `test_correlation_load.py`) được loại khỏi job `tests` bắt buộc theo yêu cầu Jira **N42-50**: *"Bài đo hiệu năng chỉ thành điều kiện hợp nhất sau quyết định của nhóm."*

---

## 3. Kết quả kiểm thử local (25/12/2026 — Windows, `.venv` Python 3.14.7)

| Hạng mục kiểm tra | Lệnh thực thi | Kết quả | Ghi chú |
| --- | --- | --- | --- |
| Flake8 | `python -m flake8 app tests tools --count --statistics` | **PASS** (`0` lỗi) | Theo `.flake8` |
| Black | `python -m black --check --diff app tests tools` | **PASS** (`224` file đạt chuẩn) | Theo `pyproject.toml` |
| Security scan (`TC-SEC-001`) | `python tools/check_sensitive.py .` | **PASS** (`726` file, an toàn) | Không lộ credential/IP thật |
| Unit test CI & Security | `python -m pytest tests/test_ci_checks.py tests/test_check_sensitive.py -q` | **PASS** (`18 passed, 3125 subtests passed`) | Gồm 4 test hồi quy cho `summarize` |
| Nhóm `correlation-unit` | `pytest <12 files> --junitxml=...` + `ci_checks.py summarize --forbid-skipped` | **PASS** (`209 passed, 0 failed, 0 skipped`) | Khớp 0 skip |
| Đối chiếu `subTest` (`tests/test_lab_control.py`) | `pytest tests/test_lab_control.py` + `ci_checks.py summarize --pytest-exit 1` | **PASS (đối chiếu đếm)** | XML `failures=33` khớp `SUMMARY failed=33`, bảo toàn exit code `1` |
| Kiểm tra YAML & overlap `ci.yml` | `yaml.safe_load` + kiểm tra 45 đường dẫn file + tập `--ignore` | **PASS** | `0` file thiếu; `12/12` file `correlation-unit` nằm trong `--ignore` của `unit-tests` |

### Phần chưa kiểm chứng ở local (cần chạy trên GitHub Actions `ubuntu-24.04`)
- Thực thi thực tế job `rule-db` (33 file PostgreSQL/TimescaleDB) và toàn bộ `unit-tests` trên runner Linux `ubuntu-24.04` Python 3.12.
- *(Ghi nhận môi trường Windows local: khi chạy thử toàn bộ `unit-tests` trên Windows có 21 ca fail thuộc môi trường/code sẵn có ở `tests/test_generator.py` (`WinError 10053`) và `tests/test_lab_control.py`, không liên quan tới 3 file thay đổi của N42-50; cần đối chiếu kết quả trên Linux runner.)*

---

## 4. Kế hoạch kiểm chứng trên GitHub Actions & phụ thuộc còn mở

### 4.1. Kiểm chứng Positive & Negative (`TC-OPS-002`, `TC-SEC-003`)
1. **Positive run:** Push nhánh `feature/N42-50-github-actions-ci-update`, mở PR vào `main`, xác nhận 5 job + gate `Code Quality & Automated Tests` đều xanh, lưu Commit SHA, run URL và Step Summary tách nhóm.
2. **Negative run 1 (`TC-OPS-002` — lỗi test):** Trên nhánh kiểm chứng riêng (`feature/N42-50-ci-negative-probe`) + Draft PR tạm (`[DO NOT MERGE]`), thêm 1 test cố tình `assert False` → xác nhận job `tests` và gate `Code Quality & Automated Tests` báo đỏ và chặn merge.
3. **Negative run 2 (`TC-SEC-003` — mẫu nhạy cảm giả):** Xóa test lỗi 1, thêm 1 file chứa chuỗi đánh dấu giả vô hại (không dùng secret/IP thật) → xác nhận job `security` thoát mã `1`, gate báo đỏ và chặn merge. Đóng Draft PR tạm sau khi lưu link run & Commit SHA.

### 4.2. Phụ thuộc chờ lượt chạy chốt cuối (mốc `14/01/2027`)
- `N42-44` (`[BE3] [Tương quan] - Phát hiện sự cố Link Flap`) — hiện `To Do` (Minh - BE3).
- `N42-45` (`[BE3] [Tương quan] - Gom cảnh báo mất nguồn điện và cảnh báo SYN Flood từ log có sẵn`) — hiện `To Do` (Minh - BE3).
- Khi BE3 merge test của `N42-44` và `N42-45` vào `main`, đồng bộ lại nhánh `N42-50` để chạy lượt cuối và bàn giao QA (`Kiệt`) kiểm độc lập trước khi đề xuất `Done`.
