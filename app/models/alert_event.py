"""DEPRECATED: Module shim tương thích ngược tạm thời cho `app.models.alert_event`.

Module chuẩn hiện tại là `app.models.event` (`Event`, `CiscoAlertEvent`,
`JuniperAlertEvent`). File này chỉ re-export để tránh gãy import cũ trong giai
đoạn chuyển tiếp và tuyệt đối không định nghĩa lại model tại đây. Chỉ xóa sau
khi rà soát toàn repo không còn import cũ và thông báo đầy đủ cho nhóm.
"""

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
