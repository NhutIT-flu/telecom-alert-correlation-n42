"""Shared Server-Sent Events (SSE) framing, resource limits and slow-subscriber guards (N42-51)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import math
import os
import time
from typing import Any, AsyncIterator, Callable, Optional

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from app.security import local_auth
from app.store.event_read import EventStoreUnavailable
from app.store.event_stream import StreamCursorExpired

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, *, min_value: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as err:
        raise ValueError(f"{name} không hợp lệ: '{raw}'") from err
    if value < min_value:
        raise ValueError(f"{name} phải >= {min_value}, nhận được: {value}")
    return value


def _env_float(name: str, default: float, *, min_value: float = 0.001) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as err:
        raise ValueError(f"{name} không hợp lệ: '{raw}'") from err
    if not math.isfinite(value) or value < min_value:
        raise ValueError(f"{name} phải là số hữu hạn >= {min_value}, nhận được: '{raw}'")
    return value


def validate_sse_env_config() -> tuple[int, int, float, float]:
    """Kiểm tra cấu hình N42_SSE_* lúc khởi động ứng dụng để fail-fast thay vì 500 giữa request."""
    return (
        _env_int("N42_SSE_MAX_STREAMS", 20, min_value=1),
        _env_int("N42_SSE_MAX_FRAME_BYTES", 65536, min_value=256),
        _env_float("N42_SSE_KEEPALIVE_SECONDS", 1.0, min_value=0.01),
        _env_float("N42_SSE_SLOW_CLIENT_TIMEOUT_SECONDS", 15.0, min_value=0.01),
    )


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


class _SlotBoundStream:
    """Bọc async generator SSE để đảm bảo giải phóng slot ngay cả khi aclose() trước anext() đầu."""

    def __init__(self, inner: AsyncIterator[str], limiter: StreamSlotLimiter) -> None:
        self._inner = inner
        self._limiter = limiter
        self._released = False

    def __aiter__(self) -> _SlotBoundStream:
        return self

    async def _release_once(self) -> None:
        if not self._released:
            self._released = True
            await self._limiter.release()

    async def __anext__(self) -> str:
        try:
            return await anext(self._inner)
        except StopAsyncIteration:
            await self._release_once()
            raise
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        try:
            close_fn = getattr(self._inner, "aclose", None)
            if close_fn is not None:
                await close_fn()
        finally:
            await self._release_once()


def _format_data_frame(
    event_name: str,
    cursor_token: str,
    batch: list[dict[str, Any]],
    removed: Optional[list[dict[str, Any]]] = None,
) -> str:
    payload: dict[str, Any] = {"items": batch, "count": len(batch)}
    if removed is not None:
        payload["removed"] = removed
    return f"id: {cursor_token}\nevent: {event_name}\ndata: {json.dumps(payload)}\n\n"


def _frame_byte_size(
    event_name: str,
    cursor_token: str,
    batch: list[dict[str, Any]],
    removed: Optional[list[dict[str, Any]]] = None,
) -> int:
    return len(_format_data_frame(event_name, cursor_token, batch, removed).encode("utf-8"))


def _format_reset_frame(code: str, after: Optional[str] = None) -> str:
    body: dict[str, Any] = {"code": code}
    if after is not None:
        body["after"] = after
    return f"event: reset\ndata: {json.dumps(body)}\n\n"


def _is_slow_delivery(deliver_started: float, slow_timeout_seconds: float, event_name: str, cursor_seq: int) -> bool:
    if time.monotonic() - deliver_started > slow_timeout_seconds:
        logger.warning("Closing slow %s SSE subscriber at cursor=%s", event_name, cursor_seq)
        return True
    return False


class TimedStreamingResponse(StreamingResponse):
    """Bound network sends and always close the iterator holding the quota slot."""

    def __init__(self, *args, send_timeout: float, **kwargs):
        super().__init__(*args, **kwargs)
        self.send_timeout = send_timeout

    async def stream_response(self, send):
        async def timed_send(message):
            await asyncio.wait_for(send(message), timeout=self.send_timeout)

        try:
            await super().stream_response(timed_send)
        except TimeoutError:
            logger.warning("Closing SSE subscriber after send timeout")
        finally:
            close = getattr(self.body_iterator, "aclose", None)
            if close is not None:
                await close()


async def build_sse_response(
    *,
    request: Request,
    limiter: StreamSlotLimiter,
    resume_position: Optional[int],
    read_initial: Callable[[], tuple[list[tuple[Any, int]], bool, int]],
    unavailable_code: str,
    unavailable_message: str,
    expired_message: str,
    encode_cursor: Callable[[int], str],
    read_page: Callable[[int], tuple[list[tuple[Any, int]], bool, int]],
    serialize_item: Callable[[Any], dict[str, Any]],
    event_name: str,
    oversized_code: str,
    include_removed: bool = False,
    is_removed: Optional[Callable[[Any], bool]] = None,
) -> StreamingResponse:
    """Khởi tạo StreamingResponse SSE; giữ slot quota trước khi chạm DB để bảo vệ tải."""
    _, max_frame_bytes, keepalive_seconds, slow_timeout_seconds = validate_sse_env_config()
    await limiter.acquire()

    try:
        try:
            _, _, watermark = await asyncio.to_thread(read_initial)
        except StreamCursorExpired:
            raise HTTPException(
                status_code=410,
                detail={"code": "CURSOR_EXPIRED", "message": expired_message},
            ) from None
        except EventStoreUnavailable:
            raise HTTPException(
                status_code=503,
                detail={"code": unavailable_code, "message": unavailable_message},
            ) from None
        if resume_position is not None and resume_position > watermark:
            raise HTTPException(
                status_code=410,
                detail={"code": "CURSOR_EXPIRED", "message": expired_message},
            )
    except BaseException:
        await limiter.release()
        raise

    initial_position = resume_position if resume_position is not None else watermark

    async def frames() -> AsyncIterator[str]:
        current = initial_position
        auth_state = getattr(getattr(request, "app", None), "state", None)
        auth_token = (
            request.cookies.get(local_auth.cookie_settings()[0])
            if getattr(auth_state, "user_auth_mode", None) == "local"
            else None
        )
        next_auth_check = 0.0
        yield f"event: ready\ndata: {json.dumps({'cursor': encode_cursor(current)})}\n\n"
        while not await request.is_disconnected():
            if auth_token and time.monotonic() >= next_auth_check:
                try:
                    actor = await asyncio.to_thread(local_auth.resolve, auth_token, touch=False)
                except Exception:
                    return
                if actor is None or not local_auth.has_permission(actor, "stream.read"):
                    yield _format_reset_frame("AUTH_EXPIRED")
                    return
                next_auth_check = time.monotonic() + 10
            try:
                items, more, watermark = await asyncio.to_thread(read_page, current)
            except StreamCursorExpired:
                yield _format_reset_frame("CURSOR_EXPIRED", encode_cursor(current))
                return
            except EventStoreUnavailable:
                return
            if current > watermark:
                yield _format_reset_frame("CURSOR_EXPIRED", encode_cursor(watermark))
                return

            if items:
                batch: list[dict[str, Any]] = []
                removed_batch: list[dict[str, Any]] = []
                batch_last = current
                for raw_item, sequence in items:
                    item = serialize_item(raw_item)
                    item_is_removed = include_removed and is_removed is not None and is_removed(raw_item)
                    seq_cursor = encode_cursor(sequence)
                    single_items = [] if item_is_removed else [item]
                    single_removed = [item] if item_is_removed else ([] if include_removed else None)
                    if _frame_byte_size(event_name, seq_cursor, single_items, single_removed) > max_frame_bytes:
                        if batch or removed_batch:
                            deliver_started = time.monotonic()
                            yield _format_data_frame(
                                event_name,
                                encode_cursor(batch_last),
                                batch,
                                removed_batch if include_removed else None,
                            )
                            current = batch_last
                            batch = []
                            removed_batch = []
                            if _is_slow_delivery(deliver_started, slow_timeout_seconds, event_name, current):
                                return
                        yield _format_reset_frame(oversized_code, encode_cursor(current))
                        return
                    next_items = batch if item_is_removed else batch + [item]
                    next_removed = (
                        (removed_batch + [item] if item_is_removed else removed_batch) if include_removed else None
                    )
                    if (batch or removed_batch) and _frame_byte_size(
                        event_name, seq_cursor, next_items, next_removed
                    ) > max_frame_bytes:
                        frame = _format_data_frame(
                            event_name,
                            encode_cursor(batch_last),
                            batch,
                            removed_batch if include_removed else None,
                        )
                        deliver_started = time.monotonic()
                        yield frame
                        current = batch_last
                        if _is_slow_delivery(deliver_started, slow_timeout_seconds, event_name, current):
                            return
                        batch = []
                        removed_batch = []
                    if item_is_removed:
                        removed_batch.append(item)
                    else:
                        batch.append(item)
                    batch_last = sequence
                if batch or removed_batch:
                    frame = _format_data_frame(
                        event_name,
                        encode_cursor(batch_last),
                        batch,
                        removed_batch if include_removed else None,
                    )
                    deliver_started = time.monotonic()
                    yield frame
                    current = batch_last
                    if _is_slow_delivery(deliver_started, slow_timeout_seconds, event_name, current):
                        return

            if not more and watermark > current:
                current = watermark
                cursor_token = encode_cursor(current)
                yield f"id: {cursor_token}\nevent: ready\ndata: {json.dumps({'cursor': cursor_token})}\n\n"

            if not items and not more:
                yield ": keep-alive\n\n"
                await asyncio.sleep(keepalive_seconds)

    stream_iterator = _SlotBoundStream(frames(), limiter)
    try:
        return TimedStreamingResponse(
            stream_iterator,
            send_timeout=slow_timeout_seconds,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
    except BaseException:
        await stream_iterator.aclose()
        raise
