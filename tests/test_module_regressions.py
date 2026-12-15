"""Regression checks for ingestion boundaries and malformed parser inputs."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.models.raw_event import RawEvent
from app.receiver.consumer import normalize_raw_event
from app.services.cisco_parser import parse_cisco_syslog
from app.services.juniper_parser import parse_juniper_syslog
from app.services.parser import parse_syslog_rfc3164

RECEIVED = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
PARSERS = [parse_syslog_rfc3164, parse_cisco_syslog, parse_juniper_syslog]


@pytest.mark.parametrize("parser", PARSERS)
@pytest.mark.parametrize("pri", ["1\u0663\u0664", "1\uff13\uff14"])
def test_pri_requires_ascii_digits(parser, pri):
    body = (
        "mib2d[1]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: ifName ge-0/0/1"
        if parser is parse_juniper_syslog
        else "%LINK-3-UPDOWN: Interface Gi0/1, changed state to down"
    )
    raw = f"<{pri}>Dec 13 12:00:00 lab-host {body}"
    event = parser(raw, received_at=RECEIVED)
    assert event.parse_status == "fallback"
    assert event.parse_error == "invalid_pri"
    assert event.raw_payload == raw


@pytest.mark.parametrize("parser", PARSERS)
def test_del_is_rejected_as_a_control_character(parser):
    body = "mib2d[1]: %DAEMON-4-SNMP_TRAP_LINK_DOWN: bad" if parser is parse_juniper_syslog else "%LINK-3-UPDOWN: bad"
    raw = f"<134>Dec 13 12:00:00 lab-host {body}\x7f"
    event = parser(raw, received_at=RECEIVED)
    assert event.parse_status == "fallback"
    assert event.parse_error == "malformed_header"


def test_rfc3164_hostname_requires_ascii():
    raw = "<134>Dec 13 12:00:00 thi\u1ebft-b\u1ecb kernel: ok"
    event = parse_syslog_rfc3164(raw, received_at=RECEIVED)
    assert event.parse_status == "fallback"
    assert event.parse_error == "malformed_header"


@pytest.mark.parametrize("parser", PARSERS)
def test_unpaired_surrogate_returns_fallback_instead_of_raising(parser):
    raw = "<134>Dec 13 12:00:00 lab-host kernel: \ud800"
    event = parser(raw, received_at=RECEIVED)
    assert event.parse_status == "fallback"
    assert event.parse_error == "malformed_header"
    assert event.raw_payload == raw


@pytest.mark.parametrize("truncated", [True, False])
def test_consumer_fallback_keeps_all_received_payload(truncated):
    payload = b"x" * 8191 + (b"x" if truncated else b"\xff")
    raw = RawEvent(
        payload=payload,
        source_ip="127.0.0.1",
        received_at=RECEIVED,
        channel="udp",
        payload_truncated=truncated,
        original_payload_size=8193 if truncated else None,
    )
    event = normalize_raw_event(raw)
    assert event.parse_status == "fallback"
    assert event.parse_error == ("payload_truncated" if truncated else "invalid_encoding")
    assert event.raw_payload == payload.decode("utf-8", errors="replace")
    assert raw.payload == payload


def test_rest_rejects_unpaired_surrogate_without_server_error(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "false")
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        response = client.post(
            "/api/v1/events/ingest",
            content=b'{"raw_message":"\\ud800"}',
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_failed_startup_closes_already_started_receiver(monkeypatch):
    monkeypatch.setenv("N42_ENABLE_UDP_RECEIVER", "true")
    monkeypatch.setenv("N42_UDP_HOST", "127.0.0.1")
    monkeypatch.setenv("N42_UDP_PORT", "0")
    monkeypatch.setenv("N42_ENABLE_UDP_CONSUMER", "true")
    monkeypatch.setenv("N42_ENABLE_FILE_TAILER", "true")
    monkeypatch.setenv("N42_FILE_TAILER_PATH", "lab.log")
    monkeypatch.setenv("N42_FILE_TAILER_POLL_INTERVAL", "invalid")
    app = create_app()
    try:
        with pytest.raises(ValueError, match="N42_FILE_TAILER_POLL_INTERVAL"):
            async with app.router.lifespan_context(app):
                pytest.fail("invalid configuration must fail startup")
        assert app.state.syslog_receiver.is_running is False
        assert app.state.udp_consumer.is_running is False
    finally:
        # Release resources even when running against the unfixed implementation.
        if hasattr(app.state, "udp_consumer"):
            await app.state.udp_consumer.stop()
        if hasattr(app.state, "syslog_receiver"):
            await app.state.syslog_receiver.stop()
