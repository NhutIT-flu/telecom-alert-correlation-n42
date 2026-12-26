# N4.2 — Hệ thống Thu thập và Phân tích Cảnh báo Mạng Viễn thông
### Telecom Alert Ingestion & Real-Time Correlation System (UTH × VNPT NET)

[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![TimescaleDB](https://img.shields.io/badge/Database-TimescaleDB%20%2F%20PostgreSQL-336791.svg?logo=postgresql&logoColor=white)](https://www.timescale.com/)
[![React 19](https://img.shields.io/badge/Frontend-React%2019%20%2F%20Vite-61DAFB.svg?logo=react&logoColor=black)](https://react.dev/)
[![Docker](https://img.shields.io/badge/Container-Docker%20Compose-2496ED.svg?logo=docker&logoColor=white)](https://www.docker.com/)
[![CI](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions/workflows/ci.yml/badge.svg)](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions)
[![Jira](https://img.shields.io/badge/Jira-N42%20Project-0052CC.svg?logo=jira&logoColor=white)](https://nhutp2945-1793259952237.atlassian.net/)

## 1. Giới thiệu đề tài

Dự án **N4.2** thuộc chương trình Học kỳ Doanh nghiệp (HK26) giữa Trường Đại học Giao thông Vận tải TP.HCM (UTH) và VNPT NET. Hệ thống hỗ trợ thu thập, chuẩn hóa, lưu trữ, tra cứu và tương quan cảnh báo mạng trong môi trường lab dùng dữ liệu giả lập.

**Trạng thái tại ngày 22/12/2026 (main `dfc5971`):** Backend tích hợp raw-first, Storage v2, REST, correlation worker, SSE và API xác thực cục bộ. Frontend React đã có dashboard truy vấn dữ liệu qua REST; việc tích hợp SSE và xác thực người dùng trên FE đang được review tại [PR #60](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/60). Theo [biên bản 23/11/2026](https://nhutp2945-1793259952237.atlassian.net/wiki/spaces/OTHER/pages/9764884), phạm vi thiết bị giả lập đã thống nhất gồm Cisco IOS XR và Juniper vMX/vJunos (Junos). Demo giữa kỳ ưu tiên Cisco IOS XR theo [N42-79](https://nhutp2945-1793259952237.atlassian.net/browse/N42-79); parser Juniper UP/DOWN đã có code và [N42-68](https://nhutp2945-1793259952237.atlassian.net/browse/N42-68) đã Done. Nghiệm thu từng định dạng theo corpus và phạm vi được duyệt.

| Thành phần | Hiện trạng |
| --- | --- |
| Thu thập | Syslog UDP, REST ingest, HTTP file import và FileTailer |
| Chuẩn hóa | Model cơ sở `Event`, parser Cisco, Juniper và RFC 3164; lưu raw khi không chuẩn hóa được |
| Lưu trữ | PostgreSQL 16/TimescaleDB, Storage v2, locator `(id, received_at)` |
| Tương quan | Worker riêng đọc event đã commit, rule revision từ DB, Link Flap, BGP peer down, evidence, checkpoint và coverage |
| API | Tra cứu event/alert, statistics, rules, device registry, raw drill-down; SSE event/alert và REST catch-up |
| Giao diện | Dashboard, lọc/tra cứu và biểu đồ kết nối API Lab; một số màn hình còn dùng dữ liệu mẫu hoặc chờ tích hợp |
| Xác thực | UDP allowlist theo IP; REST ingest dùng device token khi áp dụng xác thực nguồn; người dùng có local authentication và phân quyền riêng |
| Kiểm thử | Unit, integration PostgreSQL/TimescaleDB, smoke, CI và bằng chứng QA |

### Mục tiêu nghiệm thu

Các chỉ tiêu sau là mục tiêu theo [AC-01 đến AC-08](docs/ACCEPTANCE_CRITERIA.md):

- Tải danh định ít nhất 1.000 msg/s liên tục 1 giờ.
- Chuẩn hóa đúng corpus có nhãn theo phạm vi nghiệm thu.
- Truy vấn chuẩn dưới 2 giây với 1 triệu sự kiện trong môi trường đo đã ghi nhận.
- Tối thiểu 5 luật tương quan theo AC-05. W12 checkpoint phát hiện tương quan ít nhất 70%; W13 ít nhất 90% trên bộ kịch bản dương tính có nhãn đã chốt, báo cáo FP/FN riêng.
- Giảm nhiễu ít nhất 70% theo công thức nghiệm thu.

Bằng chứng demo hiện có: [N42-73 DB/API/UI](docs/N42-73_VALIDATION.md), [N42-76 restart receiver](docs/runbooks/N42-76_RESTART_DEMO_HANDOVER.md), [N42-79 smoke UDP đến UI](https://nhutp2945-1793259952237.atlassian.net/browse/N42-79). Các lượt smoke có phạm vi và SHA riêng; KPI tải và tương quan được đánh giá theo báo cáo đo tương ứng.

## 2. Kiến trúc triển khai

```mermaid
flowchart TD
    source["Cisco XRv / Juniper / nguồn syslog lab"] --> udp["UDP Receiver"]
    rest["REST ingest"] --> queue
    file["File import / FileTailer"] --> queue
    udp --> queue["ReceiptQueue giới hạn (RAM)"]
    queue --> raw["Tx1: commit raw receipt pending"]
    raw --> parser["Parser và normalization mapping"]
    parser --> event["Tx2: ghi event và finalize raw"]
    event --> db[("Storage v2 / TimescaleDB")]
    db --> worker["Correlation worker / coverage / rule revision"]
    worker --> db
    db --> api["FastAPI REST query"]
    db --> outbox["Event và Alert outbox"]
    outbox --> sse["SSE + REST catch-up"]
    api --> fe["React NOC Dashboard"]
    sse -. "FE tích hợp tại PR #60" .-> fe
```

Pipeline lưu raw trước chuẩn hóa. ACK HTTP xác nhận đã tiếp nhận vào RAM queue; trạng thái commit được kiểm tra riêng. Event dùng locator `(id, received_at)`, giờ nguồn ở `event_time` và truy vấn thời gian theo `effective_ts`. Alert tương quan và event chuẩn hóa có hợp đồng riêng. Vòng đời Alert có hai trục theo thiết kế đã triển khai: `signal_status` (`active`, `recovered`) phản ánh tín hiệu kỹ thuật và `workflow_status` (`new`, `acknowledged`, `closed`) phản ánh tiến trình xử lý. CLOSE yêu cầu tín hiệu đã phục hồi và người thao tác có quyền; lịch sử và evidence được lưu theo Storage v2. Rule worker đọc dữ liệu đã commit, kiểm tra scope/coverage và revision luật trước khi ghi kết quả.

Xem [thiết kế backend hiện hành](docs/BACKEND_DESIGN_CURRENT.md), [Storage v2](docs/N42_STORAGE_V2.md), [hợp đồng SSE](docs/N42-51_STREAM_CONTRACT.md) và [nhật ký quyết định](docs/DECISIONS.md).

## 3. Cấu trúc dự án

```text
telecom-alert-correlation-n42/
├── app/                          Backend FastAPI
│   ├── main.py                   Khởi tạo ứng dụng và vòng đời dịch vụ
│   ├── api/                      REST, SSE và health
│   ├── receiver/                 Nhận UDP và theo dõi tệp log
│   ├── pipeline/                 Điều phối tiếp nhận và chuẩn hóa raw-first
│   ├── services/                 Parser và logic nghiệp vụ
│   ├── handlers/                 Logic riêng của từng luật tương quan
│   ├── workers/                  Worker tương quan và tác vụ nền
│   ├── store/                    Truy cập Storage v2 và outbox
│   ├── models/                   Model dữ liệu nghiệp vụ
│   ├── schemas/                  Hợp đồng dữ liệu API
│   └── security/                 Xác thực và phân quyền
├── frontend/
│   ├── src/                      Giao diện React và kết nối API
│   └── docs/                     Hướng dẫn demo frontend
├── docker/                       Bootstrap, migrations và quyền DB
├── docker-compose.pipeline.yml   Điểm chạy lab tích hợp
├── docker-compose.yml            Hạ tầng và các profile QA
├── tests/                        Kiểm thử và dữ liệu kiểm thử
├── tools/                        Công cụ QA và tái hiện
├── docs/                         Kiến trúc, yêu cầu, quyết định dự án
│   ├── runbooks/                 Runbook vận hành và tái hiện
│   ├── handoffs/                 Tài liệu bàn giao module
│   └── evidence/                 Minh chứng kiểm thử theo ticket
├── specs/                        Đặc tả theo tính năng
├── N42-CICD/                     Kịch bản và cấu hình lab chuyên đề
├── logs/
│   └── generator/
│       └── inputs/               Mẫu đầu vào cho bộ phát
├── .github/                      Workflow CI và mẫu PR
└── n42-ai-kit/                   Hướng dẫn làm việc nội bộ
```

| Cần tìm | Điểm vào |
| --- | --- |
| Dựng demo Cisco | [Khởi chạy lab](#4-khởi-chạy-và-kiểm-chứng-trong-lab) và [guide diễn tập frontend](frontend/docs/N42-78-DEMO-GUIDE.md) |
| Kiến trúc và hợp đồng | [Thiết kế backend](docs/BACKEND_DESIGN_CURRENT.md), [OpenAPI REST](docs/openapi-v1.yaml) và [OpenAPI SSE](docs/openapi-stream-v1.yaml) |
| Yêu cầu và tiêu chí | [Tiêu chí nghiệm thu](docs/ACCEPTANCE_CRITERIA.md), [quyết định dự án](docs/DECISIONS.md) và [đặc tả theo tính năng](specs/README.md) |
| Kiểm thử và bàn giao | [Kiểm thử và vận hành](#45-kiểm-thử-và-vận-hành) và [bảng tra cứu hồ sơ QA](#46-tra-cứu-hồ-sơ-demo-và-qa) |

## 4. Khởi chạy và kiểm chứng trong lab

### 4.1 Chuẩn bị

Cài Git, Python 3.12, Node.js tương thích Vite 8, Docker Engine và Docker Compose. Clone repo và checkout SHA cần kiểm chứng.

```powershell
git clone https://github.com/NhutIT-flu/telecom-alert-correlation-n42.git
cd telecom-alert-correlation-n42
git rev-parse HEAD
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### 4.2 Backend tích hợp

Dùng `docker-compose.pipeline.yml` với DB cô lập. Tạo file `.env` cục bộ theo [hướng dẫn khởi động backend](docs/BE_STARTUP_OPERATIONS.md), gồm mật khẩu DB/app, DSN của role ứng dụng, token lab và đường dẫn inventory JSON. Các migration tự chạy trên volume mới; volume hiện có cần đối chiếu schema và phiên bản migration.

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml config -q
docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build db
docker compose -p n42-pipeline -f docker-compose.pipeline.yml up -d --build app
Invoke-RestMethod http://127.0.0.1:18080/api/health
Invoke-RestMethod http://127.0.0.1:18080/api/pipeline/health
```

Khi pipeline chạy và coverage đủ điều kiện, khởi động worker tương quan:

```powershell
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule up -d --build rule-worker
docker compose -p n42-pipeline -f docker-compose.pipeline.yml --profile rule exec -T rule-worker python -m app.workers.rule_health
```

HTTP mặc định 18080, UDP host 15514 chuyển vào container 5514. API health xác nhận liveness; pipeline health và rule-worker probe xác nhận riêng trạng thái xử lý. Kiểm tra allowlist theo IP thực tế receiver quan sát. `prototype` là chế độ mặc định dành cho lab cô lập. Khi bật `N42_USER_AUTH_MODE=local`, cần migration, tài khoản admin đầu tiên và HTTPS reverse proxy với `N42_USER_AUTH_ORIGIN` phù hợp; HTTP chỉ được phép cho loopback lab khi bật `N42_USER_AUTH_ALLOW_HTTP_LOOPBACK=true`. REST ingest dùng `X-Device-Token` hoặc Bearer khi xác thực nguồn được yêu cầu; chế độ local bắt buộc có registry. UDP dùng allowlist IP khi registry/cache và allowlist được bật. Xem [hướng dẫn xác thực](docs/USER_AUTH_OPERATIONS.md).

### 4.3 Frontend

Mở terminal mới từ thư mục repo:

```powershell
cd frontend
npm ci
$env:VITE_USE_MOCK="false"
Remove-Item Env:VITE_API_BASE_URL -ErrorAction SilentlyContinue
$env:VITE_DEV_PROXY_TARGET="http://127.0.0.1:18080"
npm run dev
```

Mở địa chỉ Vite in trên terminal, chọn API Lab trên màn hình hỗ trợ. Chế độ mock dùng cho kiểm thử giao diện. API base mặc định và proxy giúp tránh lặp tiền tố /api khi gọi thống kê.

### 4.4 Các API chính

| Nhóm | Endpoint |
| --- | --- |
| Health | `GET /api/health`, `GET /api/pipeline/health` |
| Ingest | `POST /api/v1/events/ingest`, `POST /api/v1/events/import-file` |
| Events | `GET /api/v1/events`, `GET /api/v1/events/{id}?event_timestamp=...&received_at=...`, `GET /api/v1/events/{id}/raws?received_at=...` |
| Alerts | `GET /api/v1/alerts`, `GET /api/v1/alerts/{id}`, `GET /api/v1/alerts/{id}/events`, `GET /api/v1/alerts/{id}/history`, `POST /api/v1/alerts/{id}/ack`, `POST /api/v1/alerts/{id}/close` |
| Rules | `GET /api/v1/rules`, `GET /api/v1/rules/{rule_key}/revisions`, `GET /api/v1/rules/{rule_key}/revisions/{version}` |
| Statistics | `GET /api/v1/statistics/events` |
| SSE | `GET /api/v1/events/stream`, `GET /api/v1/alerts/stream`, `GET /api/v1/alerts/changes` |
| Thiết bị và nguồn UDP | `/api/v1/devices`, `/api/v1/udp-sources` |
| Người dùng | `/api/auth/*`, `/api/v1/users` |

Chi tiết Event yêu cầu `event_timestamp` UTC; `received_at` UTC là tùy chọn để phân biệt locator trùng. Raw drill-down bắt buộc `received_at` UTC. ACK/CLOSE yêu cầu quyền và `expected_version` theo hợp đồng API.

Swagger tại `http://127.0.0.1:18080/docs`. Route tùy thuộc feature flag và quyền hiện hành. Tham khảo [hợp đồng API](docs/openapi-v1.yaml), [hợp đồng stream](docs/openapi-stream-v1.yaml) và [bàn giao backend cho FE](docs/handoffs/BACKEND_HANDOFF_FOR_FE_2026-12-21.md).

### 4.5 Kiểm thử và vận hành

```powershell
python tools/check_sensitive.py
python -m pytest tests -q -rs
cd frontend
npm run lint
npm run build
```

Integration test DB cần cấu hình test cô lập tương ứng; ghi rõ các ca skip và kiểm tra job DB trên [GitHub Actions](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/actions). Xem [hướng dẫn CI](docs/GITHUB_ACTIONS_GUIDE.md) và [kiểm thử hiệu năng](tests/performance/README.md).

Rate limit mặc định tắt. Khi khởi chạy Uvicorn trực tiếp dùng `--no-proxy-headers`; khi tin proxy cần cấu hình danh sách proxy được duyệt. Chi tiết trong [N42-40 và hướng dẫn vận hành](docs/BE_STARTUP_OPERATIONS.md).

### 4.6 Tra cứu hồ sơ demo và QA

Dùng bảng này để tìm hướng dẫn và nguồn đối soát theo ticket. Khi bổ sung kết quả, ghi SHA kiểm thử, môi trường, ngày chạy và đường dẫn tệp ngay trong hồ sơ tương ứng.

| Jira | Runbook và minh chứng |
| --- | --- |
| N42-78 | [Guide diễn tập frontend](frontend/docs/N42-78-DEMO-GUIDE.md) · [Minh chứng giao diện N42-78](docs/evidence/n42-78/) · [Hồ sơ QA N42-73](docs/N42-73_VALIDATION.md) · [Tệp đối soát N42-73](docs/evidence/n42-73/) |
| N42-83 | [Runbook ba tuyến ingest](docs/runbooks/N42-83_RUNBOOK.md) · [Log đối soát](N42-CICD/evidence/n42-83/) |
| N42-76 | [Bàn giao kiểm chứng restart receiver](docs/runbooks/N42-76_RESTART_DEMO_HANDOVER.md) |
| N42-55 | [Báo cáo kiểm tra toàn vẹn khi gián đoạn DB](docs/evidence/N42-55/DB_FAILOVER_INTEGRITY_REPORT.md) |

---
## 5. Quy chuẩn Đóng góp & Phát triển (Git Flow)

Mọi thành viên tuân thủ [Quy chuẩn Đóng góp (CONTRIBUTING.md)](CONTRIBUTING.md). Các mục CI/review là policy nhóm; trạng thái cấu hình GitHub thực tế phải được kiểm tra riêng:

1. **Nhánh phát triển**: Tạo nhánh từ ticket Jira được giao theo mẫu:
   ```bash
   feature/N42-<id>-<mo-ta-ngan>   # Ví dụ: feature/N42-10-syslog-udp-receiver
   ```
2. **Quy tắc Commit (Conventional Commits)**:
   ```bash
   feat: Bổ sung module UDP receiver lắng nghe port 5514 [N42-10]
   fix: Khắc phục lỗi tràn bộ đệm in-memory queue khi tải cao [N42-13]
   test: Bổ sung 5 ca kiểm thử bóc tách định dạng Huawei syslog [N42-12]
   ```
3. **Quy định An toàn Thông tin (RFC 5737)**: Tuyệt đối không hardcode địa chỉ IP thực, mật khẩu, token hệ thống vào code hoặc tài liệu. IP lab dùng dải riêng RFC1918, ví dụ `10.10.0.0/16`; các dải RFC5737 chỉ dùng minh họa trong tài liệu.
4. **Quy trình Mở Pull Request**: PR phải điền đầy đủ form theo `.github/PULL_REQUEST_TEMPLATE.md`, pass toàn bộ required CI checks đã cấu hình, có evidence và ít nhất **1 phê duyệt (Approved)** từ Team Leader hoặc QA Lead trước khi được merge vào `main`.

---

## 6. Ban Quản trị & Nhóm Kỹ sư Dự án

| STT | Họ và Tên | MSSV | Vai trò Trách nhiệm | Module Phụ trách |
|:---:|:---|:---:|:---|:---|
| 1 | **Phạm Minh Nhựt** | `082205017237` | **Team Leader / PM & Quản trị Dự án** | Quản trị chung, Jira/Confluence, tiến độ, điều phối |
| 2 | **Nguyễn Duy Minh** | `083205002424` | **Backend Engineer 3 (BE3)** | Correlation, grouping, rules, API liên quan và phân tích nghiệp vụ |
| 3 | **Ngô Châu Kiệt** | `083205002376` | **QA Lead** | Test Case/coverage, fixtures, scenarios, CI coordination, load/evidence tooling |
| 4 | **Phạm Hoàng Long** | `0822050103532` | **Backend Engineer 1 (BE1)** | UDP receiver và ingestion adapters |
| 5 | **Phạm Tấn Thành** | `082205009270` | **Backend Engineer 2 (BE2)** | Parser/normalization và persistence/query; phân công từng ticket theo Jira |
| 6 | **Lê Khắc Huy** | `082205014597` | **Frontend Engineer (FE)** | Dashboard và export |

---
*Dự án thuộc chương trình Học kỳ Doanh nghiệp UTH × VNPT NET. Mọi quyền sở hữu trí tuệ và bảo mật tuân thủ thỏa thuận liên kết đào tạo.*
