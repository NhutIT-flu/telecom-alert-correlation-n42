"""Mô hình dữ liệu Event (trước đây là AlertEvent) theo chuẩn Pydantic v2.

Căn cứ: docs/N42-15_DESIGN.md và n42-ai-kit/docs/INTERFACES.md.
"""

from __future__ import annotations

import ipaddress
from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

VendorType = Literal["cisco", "juniper", "huawei", "fortinet", "linux", "unknown"]
ParseStatusType = Literal["parsed", "partial", "fallback"]
NormalizedSeverityType = Literal["CRITICAL", "MAJOR", "WARNING", "INFO", "DEBUG", "UNKNOWN"]
PortStateType = Literal["UP", "DOWN"]
SeveritySourceType = Literal["PRI", "VENDOR", "UNKNOWN"]
TimestampOriginType = Literal["PARSED", "INFERRED", "RECEIVED_FALLBACK"]
TimestampMarkerType = Literal["*", "."]


class Event(BaseModel):
    """Thực thể dữ liệu chuẩn hóa đại diện cho một sự kiện cảnh báo viễn thông (khớp DDL bảng events)."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=False,
        validate_assignment=True,
    )

    id: UUID = Field(default_factory=uuid4, description="Định danh duy nhất của sự kiện")
    schema_version: Literal["1.0"] = "1.0"
    received_at: datetime = Field(description="Thời điểm hệ thống tiếp nhận (UTC)")
    event_timestamp: datetime = Field(description="Thời điểm xảy ra sự kiện theo log (UTC)")
    timestamp_inferred: bool = Field(
        default=True,
        description="True nếu năm/múi giờ được suy diễn (mặc định True với RFC 3164 và fallback)",
    )
    source_ip: str = Field(description="Địa chỉ IP nguồn gửi bản tin (transport IP)")
    hostname: str = Field(description="Tên thiết bị bóc tách từ header hoặc IP nguồn khi thiếu hostname")
    facility: Optional[int] = Field(
        default=None,
        ge=0,
        le=23,
        description="Mã phân loại dịch vụ theo RFC 5424 (0-23); None nếu bản tin không có PRI",
    )
    severity: Optional[int] = Field(
        default=None,
        ge=0,
        le=7,
        description="Mức độ nghiêm trọng theo Syslog PRI RFC 5424 (0-7); None nếu không có PRI",
    )
    vendor: VendorType = Field(description="Hãng thiết bị viễn thông hoặc unknown")
    program: Optional[str] = Field(default=None, description="Tên tiến trình/tag phát sinh cảnh báo")
    mnemonic: Optional[str] = Field(default=None, description="Mã nhận dạng sự kiện của hãng")
    category: str = Field(default="unknown", description="Phân loại nghiệp vụ chuẩn hóa")
    message: str = Field(default="", description="Nội dung thông điệp cảnh báo đã bóc tách")
    raw_payload: str = Field(default="", description="Bản tin gốc đầy đủ nguyên trạng")
    parse_status: ParseStatusType = Field(
        default="parsed",
        description="Trạng thái bóc tách (parsed, partial hoặc fallback)",
    )
    parse_error: Optional[str] = Field(
        default=None,
        description="Mã lỗi khi parse_status là partial hoặc fallback",
    )

    @field_validator("facility", "severity", mode="before")
    @classmethod
    def validate_strict_int(cls, v: object) -> Optional[int]:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("Boolean values are not allowed for facility/severity")
        if not isinstance(v, int):
            raise ValueError("facility and severity must be integers")
        return v

    @field_validator("received_at", "event_timestamp", mode="before")
    @classmethod
    def validate_timezone_aware(cls, v: object) -> datetime:
        if not isinstance(v, datetime):
            raise ValueError("Value must be a datetime object")
        if v.tzinfo is None or v.tzinfo.utcoffset(v) is None:
            raise ValueError("Datetime must be timezone-aware")
        try:
            return v.astimezone(timezone.utc)
        except OverflowError as e:
            raise ValueError("Datetime overflows UTC range") from e

    @field_validator("source_ip", mode="before")
    @classmethod
    def validate_ip(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError("source_ip must be a string")
        try:
            ip = ipaddress.ip_address(v.strip())
            return str(ip)
        except ValueError as e:
            raise ValueError(f"Invalid IP address: {v}") from e

    @property
    def timestamp(self) -> datetime:
        """Thuộc tính tương thích ngược trỏ về event_timestamp."""
        return self.event_timestamp

    @property
    def raw_log(self) -> str:
        """Thuộc tính tương thích ngược trỏ về raw_payload."""
        return self.raw_payload


class CiscoEvent(Event):
    """Mô hình mở rộng của Event cho kết quả bóc tách cảnh báo Cisco IOS XR / IOS / Nexus (N42-23)."""

    timestamp_origin: Optional[TimestampOriginType] = Field(
        default=None,
        description="Nguồn gốc thời gian sự kiện (PARSED, INFERRED, RECEIVED_FALLBACK)",
    )
    timestamp_marker: Optional[TimestampMarkerType] = Field(
        default=None,
        description="Ký hiệu trạng thái đồng hồ Cisco IOS trước timestamp ('*' chưa đồng bộ, '.' mất NTP)",
    )
    card_location: Optional[str] = Field(
        default=None,
        description="Vị trí card/module phần cứng (ví dụ LC/0/1/CPU0), tách riêng khỏi hostname",
    )
    vendor_severity: Optional[int] = Field(
        default=None,
        ge=0,
        le=7,
        description="Mức độ nghiêm trọng gốc do hãng ghi trong mã cảnh báo (0-7)",
    )
    normalized_severity: Optional[NormalizedSeverityType] = Field(
        default=None,
        description="Mức độ nghiệp vụ chuẩn hóa (CRITICAL/MAJOR/WARNING/INFO/DEBUG/UNKNOWN)",
    )
    severity_conflict: bool = Field(
        default=False,
        description="True nếu mức từ PRI mâu thuẫn với mức gốc của hãng",
    )
    severity_source: Optional[SeveritySourceType] = Field(
        default=None,
        description="Nguồn xác định mức độ nghiêm trọng chuẩn hóa (PRI, VENDOR, UNKNOWN)",
    )
    interface: Optional[str] = Field(
        default=None,
        description="Tên cổng/giao diện mạng được chuẩn hóa (ví dụ TenGigE0/1/0/4, GigabitEthernet0/1)",
    )
    state: Optional[PortStateType] = Field(
        default=None,
        description="Trạng thái vận hành của cổng (UP hoặc DOWN)",
    )
    duplicate_ip: Optional[str] = Field(
        default=None,
        description="Địa chỉ IP trùng lặp trong cảnh báo xung đột IP (ví dụ %IP-4-DUPADDR)",
    )
    mac_address: Optional[str] = Field(
        default=None,
        description="Địa chỉ MAC nguồn trong cảnh báo xung đột IP",
    )

    @field_validator("vendor_severity", mode="before")
    @classmethod
    def validate_strict_vendor_severity(cls, v: object) -> Optional[int]:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("Boolean values are not allowed for vendor_severity")
        if not isinstance(v, int):
            raise ValueError("vendor_severity must be an integer")
        return v

    def to_event(self) -> Event:
        """Chuyển về thực thể Event chuẩn 17 trường để lưu xuống bảng events."""
        base_data = {name: getattr(self, name) for name in Event.model_fields}
        return Event(**base_data)

    def to_alert_event(self) -> Event:
        """Alias tương thích ngược tạm thời cho to_event()."""
        return self.to_event()


class JuniperEvent(Event):
    """Mô hình mở rộng của Event cho kết quả bóc tách cảnh báo Juniper vMX và vJunos (N42-68)."""

    timestamp_origin: Optional[TimestampOriginType] = Field(
        default=None,
        description="Nguồn gốc thời gian sự kiện (PARSED, INFERRED, RECEIVED_FALLBACK)",
    )
    timestamp_marker: Optional[TimestampMarkerType] = Field(
        default=None,
        description="Ký hiệu trạng thái đồng hồ Cisco IOS trước timestamp ('*' chưa đồng bộ, '.' mất NTP)",
    )
    vendor_severity: Optional[int] = Field(
        default=None,
        ge=0,
        le=7,
        description="Mức độ nghiêm trọng gốc do hãng ghi trong mã cảnh báo (0-7)",
    )
    normalized_severity: Optional[NormalizedSeverityType] = Field(
        default=None,
        description="Mức độ nghiệp vụ chuẩn hóa (CRITICAL/MAJOR/WARNING/INFO/DEBUG/UNKNOWN)",
    )
    severity_conflict: bool = Field(
        default=False,
        description="True nếu mức từ PRI mâu thuẫn với mức gốc của hãng",
    )
    severity_source: Optional[SeveritySourceType] = Field(
        default=None,
        description="Nguồn xác định mức độ nghiêm trọng chuẩn hóa (PRI, VENDOR, UNKNOWN)",
    )
    interface: Optional[str] = Field(
        default=None,
        description="Tên cổng/giao diện mạng trích từ ifName (ví dụ ge-3/2/4, ge-2/2/5)",
    )
    state: Optional[PortStateType] = Field(
        default=None,
        description="Trạng thái vận hành của cổng trích từ ifOperStatus (UP hoặc DOWN)",
    )
    if_admin_status: Optional[str] = Field(
        default=None,
        description="Trạng thái quản trị tách riêng từ ifAdminStatus (UP, DOWN, TESTING...)",
    )
    if_index: Optional[int] = Field(
        default=None,
        ge=0,
        description="Chỉ số giao diện SNMP trích từ ifIndex",
    )

    @field_validator("vendor_severity", "if_index", mode="before")
    @classmethod
    def validate_strict_optional_ints(cls, v: object) -> Optional[int]:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("Boolean values are not allowed for integer fields")
        if not isinstance(v, int):
            raise ValueError("Value must be an integer")
        return v

    def to_event(self) -> Event:
        """Chuyển về thực thể Event chuẩn 17 trường để lưu xuống bảng events."""
        base_data = {name: getattr(self, name) for name in Event.model_fields}
        return Event(**base_data)

    def to_alert_event(self) -> Event:
        """Alias tương thích ngược tạm thời cho to_event()."""
        return self.to_event()


# Alias tương thích ngược tạm thời trong giai đoạn chuyển tiếp AlertEvent -> Event
AlertEvent = Event
CiscoAlertEvent = CiscoEvent
JuniperAlertEvent = JuniperEvent
