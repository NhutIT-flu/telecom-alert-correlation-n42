"""Shared Server-Sent Events (SSE) framing, resource limits and slow-subscriber guards (N42-51)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
import time
from typing import Any, Callable, Optional

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import StreamCursorExpired


def _env_int(name: str, default: int, *, min_value: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw)
    return max(min_value, value)


def _env_float(name: str, default: float, *, min_value: float = 0.001) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = float(raw)
    return max(min_value, value)


def parse_utc_datetime(raw: str) -> datetime:
    """Parse chuỗi ISO-8601 bắt buộc có múi giờ và quy đổi về UTC."""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("missing timezone")
        return parsed.astimezone(timezone.utc)
    except (ValueError, AttributeError, OverflowError):
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_TIME_RANGE", "message": "Timestamps must be valid ISO-8601 with timezone"},
        ) from None


def get_store_dsn(unavailable_code: str) -> str:
    """Lấy DSN PostgreSQL/TimescaleDB từ biến môi trường hoặc trả 503."""
    dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        raise HTTPException(
            status_code=503,
            detail={"code": unavailable_code, "message": "Database store is unavailable"},
        )
    return dsn


class StreamSlotLimiter:
    """Giới hạn số lượng kết nối SSE đồng thời trên một tiến trình."""

    def __init__(self, *, env_var: str = "N42_SSE_MAX_STREAMS", default_limit: int = 20) -> None:
        self._env_var = env_var
        self._default_limit = default_limit
        self._active = 0
        self._lock = asyncio.Lock()

    @property
    def active_count(self) -> int:
        return self._active

    async def acquire(self) -> None:
        limit = _env_int(self._env_var, self._default_limit, min_value=1)
        async with self._lock:
            if self._active >= limit:
                raise HTTPException(
                    status_code=429,
                    detail={"code": "TOO_MANY_STREAMS", "message": "Concurrent stream limit exceeded"},
                )
            self._active += 1

    async def release(self) -> None:
        async with self._lock:
            if self._active > 0:
                self._active -= 1


def _format_data_frame(event_name: str, cursor_token: str, batch: list[dict[str, Any]]) -> str:
    payload = {"items": batch, "count": len(batch)}
    return f"id: {cursor_token}\nevent: {event_name}\ndata: {json.dumps(payload)}\n\n"


def _format_reset_frame(code: str, after: Optional[str] = None) -> str:
    body: dict[str, Any] = {"code": code}
    if after is not None:
        body["after"] = after
    return f"event: reset\ndata: {json.dumps(body)}\n\n"


async def build_sse_response(
    *,
    request: Request,
    limiter: StreamSlotLimiter,
    initial_position: int,
    encode_cursor: Callable[[int], str],
    read_page: Callable[[int], tuple[list[tuple[Any, int]], bool, int]],
    serialize_item: Callable[[Any], dict[str, Any]],
    event_name: str,
    oversized_code: str,
) -> StreamingResponse:
    """Khởi tạo StreamingResponse SSE với batching giới hạn, heartbeat và slow-subscriber guard."""
    max_frame_bytes = _env_int("N42_SSE_MAX_FRAME_BYTES", 65536, min_value=256)
    keepalive_seconds = _env_float("N42_SSE_KEEPALIVE_SECONDS", 1.0, min_value=0.01)
    slow_timeout_seconds = _env_float("N42_SSE_SLOW_CLIENT_TIMEOUT_SECONDS", 15.0, min_value=0.01)

    await limiter.acquire()

    async def frames():
        current = initial_position
        try:
            yield f"event: ready\ndata: {json.dumps({'cursor': encode_cursor(current)})}\n\n"
            while not await request.is_disconnected():
                try:
                    items, more, watermark = await asyncio.to_thread(read_page, current)
                except StreamCursorExpired:
                    yield _format_reset_frame("CURSOR_EXPIRED", encode_cursor(current))
                    return
                except EventStoreUnavailable:
                    return

                if items:
                    batch: list[dict[str, Any]] = []
                    batch_last = current
                    for raw_item, sequence in items:
                        item = serialize_item(raw_item)
                        if len(json.dumps({"items": [item]}).encode("utf-8")) > max_frame_bytes:
                            yield _format_reset_frame(oversized_code, encode_cursor(current))
                            return
                        if batch and len(json.dumps({"items": batch + [item]}).encode("utf-8")) > max_frame_bytes:
                            deliver_started = time.monotonic()
                            yield _format_data_frame(event_name, encode_cursor(batch_last), batch)
                            current = batch_last
                            if time.monotonic() - deliver_started > slow_timeout_seconds:
                                yield _format_reset_frame("SLOW_SUBSCRIBER", encode_cursor(current))
                                return
                            batch = []
                        batch.append(item)
                        batch_last = sequence
                    if batch:
                        deliver_started = time.monotonic()
                        yield _format_data_frame(event_name, encode_cursor(batch_last), batch)
                        current = batch_last
                        if time.monotonic() - deliver_started > slow_timeout_seconds:
                            yield _format_reset_frame("SLOW_SUBSCRIBER", encode_cursor(current))
                            return

                if not more and watermark > current:
                    current = watermark
                    cursor_token = encode_cursor(current)
                    yield f"id: {cursor_token}\nevent: ready\ndata: {json.dumps({'cursor': cursor_token})}\n\n"

                if not items and not more:
                    yield ": keep-alive\n\n"
                    await asyncio.sleep(keepalive_seconds)
        finally:
            await limiter.release()

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
