from datetime import datetime, timezone
from uuid import uuid4
import asyncio

import pytest

from app.models.raw_event import RawEvent
from app.pipeline.contracts import IngressEnvelope
from app.pipeline.runtime import NormalizationRuntime
from app.schemas.event_contract import EventListQuery
from app.store.event_read import _row_to_event_view, compute_filter_hash
from tests.test_events_query_api import _make_db_row
from tests.test_normalization_runtime import MemoryStore


@pytest.mark.asyncio
async def test_registry_committed_change_reports_refresh_failure_as_service_error():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from app.api.devices import operation

    cache = SimpleNamespace(reload_from_db=AsyncMock(side_effect=ValueError("invalid cached metadata")))
    store = SimpleNamespace(update=lambda: {"committed": True})
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(device_registry_store=store, device_registry_cache=cache))
    )
    with pytest.raises(HTTPException) as caught:
        await operation(request, "update", refresh=True)
    assert caught.value.status_code == 503
    assert "committed" in caught.value.detail


def test_query_reads_canonical_fields_and_legacy_fields():
    row = _make_db_row(attributes={"interface_name": "Gi0/1", "interface_state": "DOWN"})
    row["source_metadata"] = {"parser_details": {"vendor_severity": 3}}
    view = _row_to_event_view(row)
    assert (view.interface, view.state, view.vendor_severity) == ("Gi0/1", "DOWN", 3)
    row["attributes"] = {"interface": "Gi0/2", "state": "UP", "vendor_severity": 4}
    view = _row_to_event_view(row)
    assert (view.interface, view.state, view.vendor_severity) == ("Gi0/2", "UP", 4)


def test_vendor_case_has_same_query_and_cursor_filter_hash():
    args = {"from": "2026-12-14T00:00:00Z", "to": "2026-12-15T00:00:00Z"}
    upper = EventListQuery(**args, vendor=" CISCO ")
    lower = EventListQuery(**args, vendor="cisco")
    assert upper.vendor == lower.vendor == "cisco"
    assert compute_filter_hash(upper) == compute_filter_hash(lower)


@pytest.mark.asyncio
async def test_ingress_receipt_id_survives_runtime_and_database_retry():
    store = MemoryStore()
    store.failures = 1
    runtime = NormalizationRuntime(store, retry_base=0.001)
    receipt_id = uuid4()
    raw = RawEvent(b"<134>Dec 14 12:00:00 lab kernel: test", "127.0.0.1", datetime.now(timezone.utc), "api")
    await runtime.start()
    try:
        runtime.queue.put_nowait(IngressEnvelope(raw, receipt_id=receipt_id))
        await asyncio.wait_for(runtime.queue.join(), 3)
        assert list(store.raws) == list(store.events) == [receipt_id]
    finally:
        await runtime.stop()


def test_tcp_is_rejected_at_ingress_contract_boundary():
    with pytest.raises(ValueError, match="unsupported ingestion channel"):
        RawEvent(b"test", "127.0.0.1", datetime.now(timezone.utc), "tcp")


def test_reference_year_uses_device_timezone_at_new_year():
    from app.pipeline.source_context import SourceContext
    from app.pipeline.storage_mapping import map_normalized_event
    from app.receiver.consumer import normalize_raw_event
    from datetime import timedelta

    received = datetime(2026, 12, 31, 17, 0, tzinfo=timezone.utc)
    raw = RawEvent(b"<134>Jan 01 00:00:00 lab kernel: hello", "127.0.0.1", received, "udp")
    context = SourceContext(
        device_id=uuid4(),
        hostname="lab",
        timezone_name="+07:00",
        reference_year=2027,
        reference="test",
        clock_margin_ms=500,
        verified_until=received + timedelta(hours=1),
    )
    event = normalize_raw_event(raw, source_timezone=context.source_timezone)
    row = map_normalized_event(raw, event, context=context).event_row
    assert row["time_status"] == "inferred"
    assert row["event_time"] == received


@pytest.mark.parametrize("interface,expected", [("ge-3/2/4", "physical"), ("ge-3/2/4.0", None), ("ae0", None)])
def test_juniper_physical_layer_only_for_supported_ports(interface, expected):
    from app.pipeline.source_context import SourceContext
    from app.pipeline.storage_mapping import map_normalized_event
    from app.receiver.consumer import normalize_raw_event

    payload = (
        "Nov 4 23:55:38.522 2026 MX2010_RE0 mib2d[11256]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: "
        f"ifIndex 1646, ifAdminStatus up(1), ifOperStatus down(2), ifName {interface}"
    ).encode()
    raw = RawEvent(payload, "192.0.2.20", datetime(2026, 11, 4, 17, tzinfo=timezone.utc), "udp")
    context = SourceContext(device_id=uuid4(), hostname="MX2010_RE0", timezone_name="+07:00", reference="test")
    event = normalize_raw_event(raw, source_timezone=context.source_timezone)
    row = map_normalized_event(raw, event, context=context).event_row
    assert row["attributes"].get("interface_layer") == expected
