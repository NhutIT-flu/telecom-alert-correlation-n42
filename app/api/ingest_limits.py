"""Bound request bodies before JSON/multipart parsing allocates or spools them."""

from fastapi import HTTPException
from starlette.responses import JSONResponse

MAX_MESSAGE_BYTES = 65535
MAX_FILE_BYTES = 10 * 1024 * 1024


def _record_body_limit_rejection(path: str) -> None:
    from app.api.ingest import ingest_metrics

    if path == "/api/v1/events/ingest":
        ingest_metrics.ingest_requests_total += 1
        ingest_metrics.ingest_rejected_payload_too_large_total += 1
    elif path == "/api/v1/events/import-file":
        ingest_metrics.import_requests_total += 1
        ingest_metrics.import_requests_rejected_total += 1


def _record_invalid_content_length(path: str) -> None:
    from app.api.ingest import ingest_metrics

    if path == "/api/v1/events/ingest":
        ingest_metrics.ingest_requests_total += 1
        ingest_metrics.ingest_rejected_validation_total += 1
    elif path == "/api/v1/events/import-file":
        ingest_metrics.import_requests_total += 1
        ingest_metrics.import_requests_rejected_total += 1


def _parse_content_length(headers) -> int:
    values = [value for name, value in headers if name.lower() == b"content-length"]
    if not values:
        return 0
    if len(values) > 1:
        raise ValueError("duplicate Content-Length header")
    raw = values[0].strip(b" \t")
    if not raw or not raw.isascii() or not raw.isdigit():
        raise ValueError("non-digit Content-Length header")
    return int(raw)


class IngestBodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        limits = {"/api/v1/events/ingest": 1024 * 1024, "/api/v1/events/import-file": MAX_FILE_BYTES + 65536}
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in limits:
            return await self.app(scope, receive, send)
        limit = limits[scope["path"]]
        try:
            length = _parse_content_length(scope["headers"])
        except ValueError:
            _record_invalid_content_length(scope["path"])
            return await JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)(scope, receive, send)
        if length > limit:
            _record_body_limit_rejection(scope["path"])
            return await JSONResponse({"detail": "Ingest request too large"}, status_code=413)(scope, receive, send)
        count = 0

        async def bounded_receive():
            nonlocal count
            message = await receive()
            count += len(message.get("body", b""))
            if count > limit:
                _record_body_limit_rejection(scope["path"])
                raise HTTPException(status_code=413, detail="Ingest request too large")
            return message

        return await self.app(scope, bounded_receive, send)
