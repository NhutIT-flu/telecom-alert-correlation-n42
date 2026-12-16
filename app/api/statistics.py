"""Event statistics API endpoint (N42-39, aligned with OpenAPI review.2 & N42-41)."""

from __future__ import annotations

import os
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError

from app.schemas.statistics_contract import AlertStatisticsResponse, StatisticsQuery
from app.store.event_read import EventStoreUnavailable
from app.store.statistics_read import StatisticsReader, StatisticsReadStore

router = APIRouter(prefix="/v1/statistics", tags=["Statistics"])


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": "EVENT_STORE_UNAVAILABLE", "message": "Event store is unavailable"},
    )


def _validation_detail(exc: ValidationError) -> list[dict[str, object]]:
    return [{"loc": list(err["loc"]), "msg": err["msg"], "type": err["type"]} for err in exc.errors()]


def statistics_store() -> StatisticsReader:
    """Khởi tạo StatisticsReadStore từ biến môi trường DSN; trả 503 nếu chưa cấu hình."""
    dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        raise _unavailable()
    return StatisticsReadStore(dsn)


Store = Annotated[StatisticsReader, Depends(statistics_store)]


@router.get(
    "/events",
    response_model=AlertStatisticsResponse,
    summary="Thống kê cảnh báo theo khoảng thời gian và bucket",
)
def get_event_statistics(
    store: Store,
    from_time: str = Query(
        ...,
        alias="from",
        description="Mốc thời gian bắt đầu (ISO-8601 bắt buộc có múi giờ UTC, from < to)",
    ),
    to_time: str = Query(
        ...,
        alias="to",
        description="Mốc thời gian kết thúc (ISO-8601 bắt buộc có múi giờ UTC, from < to)",
    ),
    bucket: str = Query(
        ...,
        description="Khoảng tổng hợp thời gian: 1m, 5m, 15m, 30m, 1h, 6h, 12h, 1d",
    ),
    hostname: Optional[str] = Query(default=None, description="Lọc tùy chọn theo hostname"),
    vendor: Optional[str] = Query(default=None, description="Lọc tùy chọn theo vendor"),
    category: Optional[str] = Query(default=None, description="Lọc tùy chọn theo category"),
    severity: Optional[str] = Query(
        default=None,
        description="Lọc tùy chọn theo mức độ nghiệp vụ: CRITICAL, MAJOR, WARNING, INFO, DEBUG, UNKNOWN",
    ),
) -> AlertStatisticsResponse:
    """Thống kê số lượng cảnh báo (`correlation_scope='live'`) theo bucket thời gian và mức độ."""
    try:
        query = StatisticsQuery.model_validate(
            {
                "from": from_time,
                "to": to_time,
                "bucket": bucket,
                "hostname": hostname,
                "vendor": vendor,
                "category": category,
                "severity": severity,
            }
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc)) from None

    try:
        return store.get_event_statistics(query)
    except EventStoreUnavailable:
        raise _unavailable() from None

