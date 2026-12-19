# N42-82 Admin API Protection Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent unauthenticated callers from managing devices or importing files when the application uses its default prototype authentication mode, while keeping isolated lab operation possible by explicit opt-in.

**Architecture:** Fail closed at the shared admin dependency used by the device registry and file import routes. Default prototype mode denies administrative access; local authenticated mode keeps existing session and permission checks. A dedicated lab-only opt-in may be retained only when the request is loopback and the service is bound to loopback.

**Tech Stack:** Python 3.12+, FastAPI, pytest, Docker Compose.

**Spec:** Jira N42-82; `docs/USER_AUTHENTICATION_AUTHORIZATION_DESIGN.md`; `docs/USER_AUTH_OPERATIONS.md`.

## Global Constraints

- Do not add full user RBAC or SSO to the demo scope.
- Keep device token authentication for REST ingest, UDP allowlisting, and device cache TTL unchanged.
- Never trust `X-Forwarded-For` or other caller-controlled headers for the loopback admin check.
- Keep pipeline HTTP/UDP host ports bound to `127.0.0.1`.
- Do not log device tokens or raw credentials.

## Review Focus

- Every device admin operation and file import is denied in default prototype mode without changing DB state or ingest queue state.
- Loopback access cannot be spoofed through forwarded headers.
- Explicit lab opt-in works only for loopback callers and remains disabled by default.
- Local auth still enforces session validity and `device.manage` permission.
- Failure to parse auth configuration fails closed at startup or request time.

---

### Task 1: Pin default-deny behavior for all admin routes

**Files:**
- Test: create `tests/test_admin_api_default_denied.py`
- Test: extend `tests/test_device_registry.py`, `tests/test_device_auth_channels.py`
- Routes under test: `app/api/devices.py`, `app/api/ingest.py`

**Interfaces:**
- Admin dependency is `require_admin_actor(request: Request) -> str` in `app/api/admin_auth.py`.
- Device registry operations and `POST /api/v1/events/import-file` must share the same decision.

- [ ] **Step 1: Enumerate protected operations in tests.** Cover device create, list/read, update, disable/delete if exposed, token rotation, and file import.
- [ ] **Step 2: Assert default prototype mode denies each unauthenticated operation.** Assert `403` or `404` consistently and verify no device row, token digest, audit mutation, or queued raw event is created.
- [ ] **Step 3: Add a forwarded-header spoof case.** A request with a non-loopback socket peer and `X-Forwarded-For: 127.0.0.1` must remain denied.
- [ ] **Step 4: Add an explicit loopback opt-in case.** With the opt-in enabled, a real loopback client may perform the limited lab operation; a non-loopback client is still denied.
- [ ] **Step 5: Add local-auth cases.** A valid local admin session with `device.manage` is accepted; no session, expired session, and a valid session without permission are rejected.

### Task 2: Enforce the shared admin policy

**Files:**
- Modify: `app/api/admin_auth.py`
- Modify: `app/security/http_policy.py`
- Modify: `app/main.py`
- Modify: `app/api/devices.py`, `app/api/ingest.py` only if a route is missing the shared dependency

**Interfaces:**
- `N42_USER_AUTH_MODE=local` uses the current authenticated actor and permission policy.
- Prototype admin opt-in defaults to false and is not a substitute for local authentication outside the isolated lab.

- [ ] **Step 1: Replace the unconditional `prototype-admin` return.** Default prototype mode raises `HTTPException(403, detail={"code":"ADMIN_AUTH_REQUIRED"})`.
- [ ] **Step 2: If lab opt-in is retained, require both explicit configuration and loopback socket peer.** Use `request.client.host` parsed as an IP address; reject missing/invalid peers and ignore forwarded headers.
- [ ] **Step 3: Preserve local-auth permission checks.** Resolve the authenticated actor from request state and require `device.manage` for device administration and file import.
- [ ] **Step 4: Fail closed on invalid settings.** Reject unsafe combinations at application startup where possible; do not silently downgrade local mode to prototype.
- [ ] **Step 5: Verify every protected route uses the same dependency.** Avoid a route that bypasses authorization through a direct router or alternate endpoint.

### Task 3: Make lab configuration explicit and document operations

**Files:**
- Modify: `docker-compose.pipeline.yml`
- Modify: `docs/USER_AUTH_OPERATIONS.md`
- Modify: `docs/BE_STARTUP_OPERATIONS.md`

- [ ] **Step 1: Set prototype admin opt-in explicitly to false in the pipeline compose environment.** Keep published HTTP and UDP ports bound to `127.0.0.1`.
- [ ] **Step 2: Document how an operator can enable the local-only lab path.** State the required loopback binding, exact environment variable, expected 403 behavior when disabled, and that the option must not be used on a shared/LAN deployment.
- [ ] **Step 3: Document the recommended `local` auth mode for any access beyond loopback.** Preserve HTTPS origin requirements and do not claim production readiness without proxy/CORS/RBAC controls.

### Task 4: Verify and close N42-82

**Files:**
- Tests: `tests/test_admin_api_default_denied.py`, `tests/test_device_registry.py`, `tests/test_device_auth_channels.py`, `tests/test_user_auth.py`
- Security scan: `tools/check_sensitive.py`

- [ ] **Step 1: Run the focused admin/device/import/auth tests.** Expected: all default-deny, loopback-opt-in, local-session, and device-token tests pass.
- [ ] **Step 2: Run `python tools/check_sensitive.py .`.** Expected: no credentials or non-synthetic sensitive data are found.
- [ ] **Step 3: Inspect the final route map and compose port bindings.** Expected: every admin/import route is protected and HTTP/UDP publish addresses are loopback-only.
- [ ] **Step 4: Attach the final SHA, test output, and configuration evidence to Jira N42-82.** Keep the issue In Progress until the acceptance owner verifies the default-deny behavior.
