"""Closed route policy for local human auth mode."""

from datetime import datetime, timedelta, timezone

from fastapi import Request
from fastapi.responses import JSONResponse
import psycopg2

from app.security import local_auth


def _permission(method: str, path: str) -> str | None:
    if path in ("/api/health", "/api/v1/events/ingest"):
        return None
    if path == "/api/pipeline/health":
        return "system.health.read"
    if path in ("/api/auth/login", "/api/auth/activate"):
        return None
    if path in ("/api/auth/me", "/api/auth/logout", "/api/auth/change-password"):
        return "authenticated"
    if path.startswith("/api/v1/users"):
        return "user.manage"
    if path == "/api/v1/udp-sources" or path.startswith("/api/v1/udp-sources/"):
        return "udp_source.manage" if method in ("GET", "POST", "PATCH") else "deny"
    if path.startswith("/api/v1/devices"):
        return "device.read" if method == "GET" else "device.manage"
    if path == "/api/v1/events/import-file":
        return "ingest.import"
    if path.startswith("/api/v1/events"):
        if path.endswith("/raws"):
            return "raw.read"
        if path.endswith("/stream"):
            return "stream.read"
        return "event.read" if method == "GET" else "deny"
    if path.startswith("/api/v1/alerts"):
        if method == "POST" and path.endswith("/ack"):
            return "alert.ack"
        if method == "POST" and path.endswith("/close"):
            return "alert.close"
        if path.endswith("/stream") or path.endswith("/changes"):
            return "stream.read"
        return "alert.read" if method == "GET" else "deny"
    if path.startswith("/api/v1/statistics"):
        return "statistics.read" if method == "GET" else "deny"
    if path.startswith("/api/v1/rules"):
        return "rule.read" if method == "GET" else "deny"
    return "deny"


async def local_auth_middleware(request: Request, call_next):
    if request.app.state.user_auth_mode != "local" or not request.url.path.startswith("/api/"):
        return await call_next(request)
    if request.url.path == "/api/pipeline/health" and request.client and request.client.host in {"127.0.0.1", "::1"}:
        return await call_next(request)
    permission = _permission(request.method, request.url.path)
    if permission is None:
        return await call_next(request)
    token = request.cookies.get(local_auth.cookie_settings()[0])
    try:
        actor = local_auth.resolve(token)
    except (psycopg2.Error, RuntimeError):
        return JSONResponse({"detail": {"code": "AUTH_STORE_UNAVAILABLE"}}, status_code=503)
    if actor is None:
        return JSONResponse({"detail": {"code": "LOGIN_REQUIRED"}}, status_code=401)
    if permission == "deny" or (permission != "authenticated" and not local_auth.has_permission(actor, permission)):
        return JSONResponse({"detail": {"code": "FORBIDDEN"}}, status_code=403)
    sensitive = permission == "user.manage" or (
        permission == "device.manage" and request.url.path.endswith("/rotate-token")
    )
    if sensitive and datetime.now(timezone.utc) - actor["authenticated_at"] > timedelta(minutes=5):
        return JSONResponse({"detail": {"code": "RECENT_LOGIN_REQUIRED"}}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("origin") != request.app.state.user_auth_origin:
            return JSONResponse({"detail": {"code": "INVALID_ORIGIN"}}, status_code=403)
        if not local_auth.csrf_valid(actor, request.headers.get("x-csrf-token")):
            return JSONResponse({"detail": {"code": "CSRF_TOKEN_REQUIRED"}}, status_code=403)
    request.state.user_actor = actor
    return await call_next(request)
