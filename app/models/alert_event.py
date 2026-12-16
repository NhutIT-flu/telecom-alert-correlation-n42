"""Module tương thích ngược tạm thời cho các import cũ từ app.models.alert_event."""

from app.models.event import (
    AlertEvent,
    CiscoAlertEvent,
    Event,
    JuniperAlertEvent,
    NormalizedSeverityType,
    ParseStatusType,
    PortStateType,
    SeveritySourceType,
    TimestampMarkerType,
    TimestampOriginType,
    VendorType,
)

__all__ = [
    "Event",
    "AlertEvent",
    "CiscoAlertEvent",
    "JuniperAlertEvent",
    "VendorType",
    "ParseStatusType",
    "NormalizedSeverityType",
    "PortStateType",
    "SeveritySourceType",
    "TimestampOriginType",
    "TimestampMarkerType",
]
