"""Kiểm thử tương thích import và alias chuyển tiếp cho model Event (PR #54)."""

from app.models import AlertEvent as PkgAlertEvent
from app.models import CiscoAlertEvent as PkgCiscoAlertEvent
from app.models import Event as PkgEvent
from app.models import JuniperAlertEvent as PkgJuniperAlertEvent
from app.models.alert_event import (
    AlertEvent,
)
from app.models.alert_event import CiscoAlertEvent as ShimCiscoAlertEvent
from app.models.alert_event import Event as ShimEvent
from app.models.alert_event import JuniperAlertEvent as ShimJuniperAlertEvent
from app.models.event import CiscoAlertEvent, Event, JuniperAlertEvent


def test_canonical_exports_match_event_module() -> None:
    """Package `app.models` export đúng các class chuẩn và alias tương thích."""
    assert PkgEvent is Event
    assert PkgAlertEvent is Event
    assert PkgCiscoAlertEvent is CiscoAlertEvent
    assert PkgJuniperAlertEvent is JuniperAlertEvent


def test_legacy_alert_event_shim_is_exact_alias_of_event() -> None:
    """Shim `app.models.alert_event` không định nghĩa class mới mà trỏ đúng `Event`."""
    assert AlertEvent is Event
    assert ShimEvent is Event
    assert ShimCiscoAlertEvent is CiscoAlertEvent
    assert ShimJuniperAlertEvent is JuniperAlertEvent


def test_vendor_subclasses_inherit_from_event() -> None:
    """Các model chuyên biệt theo hãng kế thừa trực tiếp `Event`."""
    assert issubclass(CiscoAlertEvent, Event)
    assert issubclass(JuniperAlertEvent, Event)
