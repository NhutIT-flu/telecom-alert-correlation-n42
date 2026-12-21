"""Kiểm thử export chuẩn và quan hệ kế thừa của model Event."""

from app.models import CiscoAlertEvent as PkgCiscoAlertEvent
from app.models import Event as PkgEvent
from app.models import JuniperAlertEvent as PkgJuniperAlertEvent
from app.models.event import CiscoAlertEvent, Event, JuniperAlertEvent


def test_canonical_exports_match_event_module() -> None:
    """Package `app.models` export đúng các class chuẩn từ `app.models.event`."""
    assert PkgEvent is Event
    assert PkgCiscoAlertEvent is CiscoAlertEvent
    assert PkgJuniperAlertEvent is JuniperAlertEvent


def test_vendor_subclasses_inherit_from_event() -> None:
    """Các model chuyên biệt theo hãng kế thừa trực tiếp `Event`."""
    assert issubclass(CiscoAlertEvent, Event)
    assert issubclass(JuniperAlertEvent, Event)
