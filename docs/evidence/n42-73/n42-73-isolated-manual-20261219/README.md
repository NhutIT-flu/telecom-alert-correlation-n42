# N42-73 – Kiểm thử TimescaleDB cô lập trên Ubuntu lab

Ngày 19/12/2026, QA Ngô Châu Kiệt tạo DB riêng `n42_73_test_20261219130158` trong container `n42-db`, trên Ubuntu lab `192.168.79.130`. Áp dụng hai migration `20261201_n42_storage_v2_fresh.sql` và `20261213_n42_67_events_query_index.sql` thành công; cấp quyền ghi cho `n42_35_writer` và quyền đọc cho `n42_vscode_kiet`. SHA nền checkout N42-73 `58321465eb986bfeb77d41161282b2d5c9919073`.

## Kết quả pytest do QA chạy và cung cấp qua ảnh terminal

```powershell
$env:N42_DATABASE_DSN = 'postgresql://n42_35_writer@192.168.79.130:5432/n42_73_test_20261219130158'
.\.venv\Scripts\python.exe -m pytest tests/test_events_query_timescaledb_integration.py -k "not performance_benchmark" -v -s
```

Ảnh terminal cung cấp kết quả sau (bản ghi lại từ ảnh):

```text
test_events_query_api_timescaledb_integration PASSED
test_events_query_cross_chunk_boundary_pagination PASSED
2 passed, 1 deselected, 1 warning in 2.64s
```

Warning là deprecation từ Starlette TestClient. Không chạy lại hai test tạo dữ liệu trên cùng DB vì một phần ID fixture cố định có thể trùng. Nếu cần rerun, dùng DB test mới.

## Kiểm chứng độc lập sau khi chạy

- [isolated-database-expected.json](isolated-database-expected.json) – đọc bằng `n42_vscode_kiet`, PostgreSQL 16.15/TimescaleDB 2.31.0, 64 sự kiện trong scope `live`, 60 sự kiện khớp hostname `r-core-01` và khoảng `[2026-11-10T00:00:00Z,2026-11-11T23:59:59Z)`, danh sách đầy đủ theo thứ tự keyset.
- [isolated-readonly-api.json](isolated-readonly-api.json) – Agent dùng FastAPI TestClient cùng DB đã seed với quyền đọc, xác nhận lại TC-73-07 qua hai trang (bốn locator theo đúng thứ tự), TC-73-12 trả 409 AMBIGUOUS_EVENT_LOCATOR nếu thiếu `received_at` và 200 trả đúng trạng thái UP khi định vị đầy đủ. Không phát sinh thao tác ghi.

Hai ca DB cô lập PASS. Tập 60 dòng đã được sử dụng để kiểm thử UI nhiều trang qua API Lab.

## Kiểm thử HTTP và UI nhiều trang (TC-73-10)

Backend `http://127.0.0.1:18000`, frontend `http://localhost:18173`, nguồn API Lab, SHA checkout QA `5832146`. DB test riêng `n42_73_test_20261219130158`. Bộ lọc hostname `r-core-01`, khoảng UTC `[2026-11-10T00:00:00Z,2026-11-11T23:59:59Z)`, vendor/severity Tất cả, limit 5. QA thao tác thủ công và cung cấp ảnh trang 1, trang 2, lùi về trang 1, đổi hostname không tồn tại khi ở trang 2 và thấy trang 1 / 0 record; Agent tái hiện trên Chrome headless profile riêng, đối chiếu toàn bộ 12 trang với SQL và lưu bằng chứng.

| Bằng chứng | Kết quả |
| --- | --- |
| [isolated-http-pagination.json](isolated-http-pagination.json) | HTTP qua Vite, đủ 12 trang, 60 locator khớp thứ tự SQL, không trùng, cuối `has_more=false`, `next_cursor=null` |
| [ui-api-page-1.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-page-1.png`), [ui-api-page-2.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-page-2.png`) | Trang đầu và trang 2, mỗi trang đúng 5 UUID |
| [ui-api-back-page-1.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-back-page-1.png`) | Quay trang 1 đúng nhóm 5 UUID ban đầu |
| [ui-api-reset-cursor.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-reset-cursor.png`) | Từ trang 2 đổi hostname, reset về trang 1 / 0 record |
| [ui-api-page-12.png](../N42-73_EVIDENCE_INDEX.md#image-archive) (ZIP `n42-73/n42-73-isolated-manual-20261219/ui-api-page-12.png`) | Trang cuối đúng 5 UUID, nút Trang sau disabled |
| [isolated-ui-network.json](isolated-ui-network.json) | Network thật trên browser gồm cursor từng trang, reset không truyền cursor cũ; chuỗi 60 UUID khớp SQL |
| [isolated-ui-results.json](isolated-ui-results.json) | Kết quả từng thao tác và toàn bộ 12 trang PASS |

Kết luận 12/12 trang và reset/lùi trang PASS trên API Lab thực tế. Môi trường test cô lập không thay đổi dữ liệu live của N42-35. Còn xác nhận bản dựng tích hợp khi PR #60 merge.
