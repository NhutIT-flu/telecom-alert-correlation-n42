from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from app.models.raw_event import RawEvent


@dataclass(frozen=True, slots=True)
class IngressEnvelope:
    raw: RawEvent
    authenticated_device_id: UUID | None = None
    auth_method: Literal["device_token"] | None = None
    receipt_id: UUID | None = None


def ingress_raw(item):
    return item.raw if isinstance(item, IngressEnvelope) else item


@dataclass(frozen=True)
class EventReceipt:
    raw_id: UUID
    received_at: datetime
    scope: str
    raw: RawEvent
    authenticated_device_id: UUID | None = None
    auth_method: Literal["device_token"] | None = None


@dataclass(frozen=True)
class MappedNormalization:
    status: Literal["success", "partial", "failed"]
    error: str | None
    event_row: dict[str, Any] | None
    diagnostics: tuple[str, ...] = ()
