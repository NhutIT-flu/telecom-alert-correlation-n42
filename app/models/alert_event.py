"""Shim tương thích chuyển tiếp (DEPRECATED) cho `app.models.event`.

Quy ước từ 16/12/2026: model cơ sở chuẩn của hệ thống là `Event` trong
`app/models/event.py`. Module này chỉ giữ làm shim tương thích trong giai đoạn
chuyển tiếp (`AlertEvent is Event`); code mới phải import trực tiếp từ
`app.models.event` hoặc `app.models`. Chỉ xóa sau khi rà soát toàn repo
không còn import cũ và thông báo đầy đủ cho nhóm.
"""

from app.models.event import (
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

# Alias tương thích ngược (DEPRECATED); trỏ trực tiếp tới cùng class Event.
AlertEvent = Event

__all__ = [
    "AlertEvent",
    "Event",
    "CiscoAlertEvent",
    "JuniperAlertEvent",
    "VendorType",
    "ParseStatusType",
    "NormalizedSeverityType",
    "PortStateType",
    "SeveritySourceType",
    "TimestampMarkerType",
    "TimestampOriginType",
]
