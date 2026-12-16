"""Hợp đồng dữ liệu cho API thống kê cảnh báo (N42-39).

Căn cứ:
  - Confluence Đặc tả API (3408022) - OpenAPI review.2: GET /api/v1/statistics/events
  - frontend/src/types/statistics.ts (N42-41)
  - app/schemas/event_contract.py (N42-62 / N42-67)
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.event_contract import _parse_timezone_aware_datetime

NormalizedSeverity = Literal["CRITICAL", "MAJOR", "WARNING", "INFO", "DEBUG", "UNKNOWN"]
StatisticsBucket = Literal["1m", "5m", "15m", "30m", "1h", "6h", "12h", "1d"]

SEVERITY_ORDER: tuple[NormalizedSeverity, ...] = (
    "CRITICAL",
    "MAJOR",
    "WARNING",
    "INFO",
    "DEBUG",
    "UNKNOWN",
)

VALID_NORMALIZED_SEVERITIES: frozenset[str] = frozenset(SEVERITY_ORDER)

BUCKET_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 5 * 60,
    "15m": 15 * 60,
    "30m": 30 * 60,
    "1h": 60 * 60,
    "6h": 6 * 60 * 60,
    "12h": 12 * 60 * 60,
    "1d": 24 * 60 * 60,
}

MAX_STATISTICS_BUCKETS = 1000


def _validate_optional_non_empty(v: object, field_name: str) -> Optional[str]:
    """Chuẩn hóa chuỗi bộ lọc tùy chọn; từ chối chuỗi rỗng hoặc chỉ chứa khoảng trắng."""
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError(f"{field_name} must be a string")
    stripped = v.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be empty or whitespace")
    return stripped


class StatisticsQuery(BaseModel):
    """Tham số truy vấn cho endpoint GET /api/v1/statistics/events."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_time: datetime = Field(alias="from", description="Mốc thời gian bắt đầu (UTC, bắt buộc có múi giờ)")
    to_time: datetime = Field(alias="to", description="Mốc thời gian kết thúc (UTC, bắt buộc có múi giờ)")
    bucket: StatisticsBucket = Field(description="Kích thước khoảng tổng hợp thời gian")
    hostname: Optional[str] = Field(default=None, description="Lọc tùy chọn theo tên thiết bị")
    vendor: Optional[str] = Field(default=None, description="Lọc tùy chọn theo hãng thiết bị")
    category: Optional[str] = Field(default=None, description="Lọc tùy chọn theo phân loại nghiệp vụ")
    severity: Optional[NormalizedSeverity] = Field(
        default=None,
        description="Lọc tùy chọn theo mức độ nghiệp vụ chuẩn hóa",
    )

    @field_validator("from_time", "to_time", mode="before")
    @classmethod
    def validate_query_datetimes(cls, v: object) -> datetime:
        return _parse_timezone_aware_datetime(v)

    @field_validator("hostname", mode="before")
    @classmethod
    def validate_hostname(cls, v: object) -> Optional[str]:
        return _validate_optional_non_empty(v, "hostname")

    @field_validator("vendor", mode="before")
    @classmethod
    def validate_vendor(cls, v: object) -> Optional[str]:
        return _validate_optional_non_empty(v, "vendor")

    @field_validator("category", mode="before")
    @classmethod
    def validate_category(cls, v: object) -> Optional[str]:
        return _validate_optional_non_empty(v, "category")

    @model_validator(mode="after")
    def validate_time_range_and_bucket_limit(self) -> StatisticsQuery:
        if self.from_time >= self.to_time:
            raise ValueError("'from' must be strictly less than 'to'")
        step_seconds = BUCKET_SECONDS[self.bucket]
        total_seconds = (self.to_time - self.from_time).total_seconds()
        bucket_count = math.ceil(total_seconds / step_seconds)
        if bucket_count > MAX_STATISTICS_BUCKETS:
            raise ValueError(
                f"Requested time range produces {bucket_count} buckets, "
                f"exceeding maximum of {MAX_STATISTICS_BUCKETS}"
            )
        return self


class SeverityCounts(BaseModel):
    """Số lượng cảnh báo theo từng mức độ nghiệp vụ."""

    model_config = ConfigDict(extra="forbid")

    CRITICAL: int = Field(default=0, ge=0)
    MAJOR: int = Field(default=0, ge=0)
    WARNING: int = Field(default=0, ge=0)
    INFO: int = Field(default=0, ge=0)
    DEBUG: int = Field(default=0, ge=0)
    UNKNOWN: int = Field(default=0, ge=0)


class StatisticsSummary(SeverityCounts):
    """Tổng hợp số lượng cảnh báo toàn khoảng [from, to)."""

    total: int = Field(default=0, ge=0)


class AlertStatisticsPoint(BaseModel):
    """Một điểm thống kê tại mốc đầu của bucket thời gian."""

    model_config = ConfigDict(extra="forbid")

    timestamp: datetime = Field(description="Mốc thời gian bắt đầu của bucket (UTC)")
    counts: SeverityCounts
    total: int = Field(ge=0)


class AlertStatisticsResponse(BaseModel):
    """Phản hồi API thống kê cảnh báo theo thời gian (N42-39 / N42-41)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_time: datetime = Field(alias="from", serialization_alias="from")
    to_time: datetime = Field(alias="to", serialization_alias="to")
    bucket: StatisticsBucket
    points: list[AlertStatisticsPoint] = Field(default_factory=list)
    summary: StatisticsSummary

