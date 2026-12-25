# Vận hành tài khoản admin và nguồn UDP của PR #66

Áp dụng cho schema `docker/migrations/20261215_n42_user_auth.sql` và nhánh `feature/admin-without-device-management`. Chính sách được bổ sung theo [review của Technical Lead](https://github.com/NhutIT-flu/telecom-alert-correlation-n42/pull/66#pullrequestreview-6444283365).

Task liên quan là [N42-82 — Bảo vệ API quản trị thiết bị và kiểm soát cache xác thực](https://nhutp2945-1793259952237.atlassian.net/browse/N42-82). Task này bao quát kiểm soát truy cập, cache và yêu cầu request bị từ chối giữ nguyên dữ liệu. Theo mô tả Jira hiện có, hệ thống tài khoản đầy đủ thuộc phạm vi cần TL chốt riêng. Liên kết này ghi quan hệ kỹ thuật, việc nghiệm thu phần chính sách một admin trong PR #66 cần TL xác nhận phạm vi.

## Chính sách một admin

Các luồng bootstrap, tạo user và thay role của ứng dụng chỉ cho phép một tài khoản có role admin chưa bị thu hồi. Giới hạn kiểm tra cả tài khoản disabled còn role admin. Vì vậy, khi xử lý tài khoản dư cần thu hồi role admin của chúng.

Trong DB phát triển cá nhân, từng thành viên tự dọn tài khoản admin dư và giữ lại tài khoản đang sử dụng. Với DB demo dùng chung, người vận hành DB phối hợp người phụ trách demo chọn đúng tài khoản cần giữ, xác nhận đăng nhập thành công và lưu bản sao DB trước khi xử lý. Lưu tên môi trường, thời điểm, người thực hiện, ID được giữ và kết quả xác minh trong bằng chứng nội bộ.

## Kiểm tra DB demo dùng chung

Chạy truy vấn bằng kết nối đến đúng DB demo. Không đưa password hash hoặc token vào báo cáo.

```sql
SELECT current_database(), current_user;
SELECT u.id, u.username, u.status, u.must_change_password,
       u.locked_until, u.last_login_at, r.correlation_scope
FROM n42_users u JOIN n42_user_roles r ON r.user_id=u.id
WHERE r.role='admin' AND r.revoked_at IS NULL
ORDER BY u.username, r.correlation_scope;
```

Nếu chưa có admin, dùng bootstrap trong tài liệu bàn giao. Nếu đã có đúng một role admin `live` thuộc tài khoản đăng nhập được, giữ tài khoản đó. Nếu có nhiều admin, chọn ID tài khoản đang hoạt động bằng kết quả truy vấn và xác nhận trực tiếp với người phụ trách demo. Dùng tài khoản này đăng nhập qua `POST /api/auth/login`, sau đó kiểm tra `/api/auth/me` trả role `admin` trước khi xử lý.

Sao lưu bằng `pg_dump` với cơ chế thông tin kết nối đã cấu hình của môi trường, bảo đảm người vận hành có thể khôi phục bản sao. Trong thời gian dọn dữ liệu, tạm dừng thao tác quản trị tài khoản từ ứng dụng.

## Thu hồi các admin dư trong một giao dịch

Chạy bằng `psql` với `ON_ERROR_STOP` và quyền người vận hành DB. Thay UUID ví dụ trong biến `keep_admin` bằng ID đã xác nhận. SQL giữ dữ liệu lịch sử và bản ghi tài khoản để bảo toàn các liên kết. Các tài khoản dư bị vô hiệu hóa, role admin bị thu hồi và mọi phiên của chúng bị thu hồi. Các role khác của tài khoản được giữ tiếp tục tồn tại.

Lần đầu chạy giữ `ROLLBACK` ở cuối để xem trước. Kiểm tra đầu ra, sau đó chạy lại cùng script với `COMMIT` thay cho `ROLLBACK` để áp dụng. Giao dịch báo lỗi sẽ dừng, người vận hành chạy `ROLLBACK` trước khi thử lại.

```sql
\set ON_ERROR_STOP on
\set keep_admin '11111111-1111-4111-8111-111111111111'
BEGIN;
SELECT pg_advisory_xact_lock(424242);
LOCK TABLE n42_users, n42_user_roles, n42_web_sessions IN SHARE ROW EXCLUSIVE MODE;
CREATE TEMP TABLE pr66_keep_admin ON COMMIT DROP AS
SELECT id FROM n42_users WHERE id=:'keep_admin'::uuid;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM n42_users u JOIN pr66_keep_admin k ON k.id=u.id
        JOIN n42_user_roles r ON r.user_id=u.id
        WHERE u.status='active' AND NOT u.must_change_password
          AND (u.locked_until IS NULL OR u.locked_until<=now())
          AND r.role='admin' AND r.correlation_scope='live' AND r.revoked_at IS NULL
    ) THEN
        RAISE EXCEPTION 'Selected account must be an active, usable live admin';
    END IF;
END $$;
CREATE TEMP TABLE pr66_extra_admins ON COMMIT DROP AS
SELECT DISTINCT user_id FROM n42_user_roles
WHERE role='admin' AND revoked_at IS NULL
  AND user_id<>(SELECT id FROM pr66_keep_admin);
UPDATE n42_user_roles SET revoked_at=now()
WHERE role='admin' AND revoked_at IS NULL
  AND (user_id IN (SELECT user_id FROM pr66_extra_admins) OR correlation_scope<>'live');
UPDATE n42_users SET status='disabled', authz_version=authz_version+1
WHERE id IN (SELECT user_id FROM pr66_extra_admins);
UPDATE n42_web_sessions SET revoked_at=now()
WHERE revoked_at IS NULL AND user_id IN (SELECT user_id FROM pr66_extra_admins);
INSERT INTO n42_security_audit(actor_user_id,action,target_type,target_id,decision,reason)
SELECT (SELECT id FROM pr66_keep_admin),'user.admin_cleanup','user',user_id::text,
       'allowed','PR66 shared demo duplicate admin cleanup'
FROM pr66_extra_admins;
DO $$
BEGIN
    IF (SELECT count(*) FROM n42_user_roles WHERE role='admin' AND revoked_at IS NULL)<>1 THEN
        RAISE EXCEPTION 'Expected exactly one remaining admin role';
    END IF;
END $$;
SELECT u.id,u.username,u.status,r.correlation_scope
FROM n42_users u JOIN n42_user_roles r ON r.user_id=u.id
WHERE r.role='admin' AND r.revoked_at IS NULL;
ROLLBACK;
```

Sau COMMIT, đăng nhập lại bằng tài khoản được giữ và kiểm tra `/api/auth/me`. Đăng nhập các tài khoản dư phải bị từ chối, phiên cũ của chúng phải trả `401 LOGIN_REQUIRED`. Chạy lại truy vấn kiểm tra để xác nhận chỉ còn một role admin `live`. Nếu xác minh thất bại, người vận hành giữ cửa sổ bảo trì và dùng bản sao đã kiểm tra để khôi phục theo quy trình DB demo.

## Kiểm thử quyền và bằng chứng

`tests/test_pr66_authorization.py` kiểm tra bằng tài khoản DB thật và cookie từ endpoint login. Admin gọi ACK/CLOSE thành công và lịch sử lưu đúng actor. Viewer gọi ACK/CLOSE bị `403`, dữ liệu alert, bằng chứng và lịch sử giữ nguyên. Các request quản lý UDP không hợp lệ hoặc thiếu quyền giữ nguyên thiết bị, token và ánh xạ cache. Bản ghi nhiều kênh UDP/API nhận `409 UDP_SOURCE_ONLY` khi admin sửa qua endpoint UDP. API xoay token nhận `403`.

Chạy lại nhóm test sau với `N42_TEST_DB_DSN` trỏ tới TimescaleDB cô lập. Fixture tự tạo database riêng cho từng ca rồi dọn database đó. Người chạy phải có quyền tạo database trên instance test.

```powershell
python -m pytest tests/test_pr66_authorization.py tests/test_user_auth.py tests/test_device_auth_channels.py tests/test_device_registry.py tests/test_pr51_closure.py tests/test_alert_api_lab.py -q -rs --junitxml=reports/pr66-review.xml
```

Đính kèm SHA, kết quả pytest, Black/Flake8 và CI của HEAD mới vào PR. Quy trình SQL bên trên là hướng dẫn vận hành, việc thực thi trên DB demo dùng chung do người vận hành môi trường thực hiện.

## Kết quả xác minh lần bổ sung review

Nhóm sáu file test ở lệnh trên đạt **63 passed, 0 skipped** trên TimescaleDB/PostgreSQL 16 cô lập. Mười ca mới nằm trong `tests/test_pr66_authorization.py`. SQL trong tài liệu được chạy trực tiếp bởi test ở cả nhánh ROLLBACK và COMMIT. Kết quả xác nhận admin được giữ tiếp tục đăng nhập và dùng phiên, admin dư mất quyền đăng nhập và phiên sau COMMIT, còn ROLLBACK giữ dữ liệu như trước khi chạy.

Báo cáo máy đọc được lưu tại [pr66-review-tests.xml](../../N42-CICD/pr66-review-tests.xml). Có hai cảnh báo deprecation từ dependency FastAPI/Starlette. Black, Flake8 và kiểm tra whitespace đều đạt. Việc này xác minh trên DB test riêng, trạng thái DB demo dùng chung cần được người vận hành ghi lại sau khi thực thi.
