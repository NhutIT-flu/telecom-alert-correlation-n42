import base64
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.models.raw_event import RawEvent
from app.pipeline.source_context import SourceContext
from app.pipeline.storage_mapping import map_normalized_event
from app.receiver.consumer import normalize_raw_event
from app.store.normalization import NormalizationStore
from tests.test_postgres_correlation_integration import isolated_db as _isolated_db


@pytest.fixture
def isolated_db():
    yield from _isolated_db.__wrapped__()


def test_raw_first_commit_recovery_and_idempotent_finalize(isolated_db):
    store = NormalizationStore(connection=isolated_db)
    raw = RawEvent(b"<134>Dec 14 12:00:00 lab kernel: ok", "127.0.0.1", datetime.now(timezone.utc), "api")
    raw_id = uuid4()
    receipt = store.append_raw(raw, raw_id=raw_id, scope="live")
    assert store.append_raw(raw, raw_id=raw_id, scope="live") == receipt
    pending = store.load_pending("live", 10)
    assert len(pending) == 1 and pending[0].raw == raw
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    store.finalize(receipt, mapped)
    store.finalize(receipt, mapped)
    assert store.load_pending("live", 10) == []
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM events")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT event_id,event_received_at FROM raw_syslogs WHERE raw_id=%s", (str(raw_id),))
        event_id, received_at = cursor.fetchone()
        assert str(event_id) == str(raw_id)  # Stable identity across retry/restart.
        assert received_at == raw.received_at


@pytest.mark.parametrize("payload", [b"bad\x00log", b"bad\xfflog", b"<134>Dec 14 12:00:00 lab kernel: ok"])
def test_raw_bytes_roundtrip_and_fallback(isolated_db, payload):
    store = NormalizationStore(connection=isolated_db)
    raw = RawEvent(payload, "127.0.0.1", datetime.now(timezone.utc), "udp")
    receipt = store.append_raw(raw, raw_id=uuid4(), scope="live")
    assert store.load_pending("live", 1)[0].raw == raw
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT raw_payload,source_metadata FROM raw_syslogs")
        text, metadata = cursor.fetchone()
        restored = base64.b64decode(text) if metadata["payload_encoding"] == "base64" else text.encode("utf-8")
        assert restored == payload
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    store.finalize(receipt, mapped)
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT parse_status,parse_error FROM raw_syslogs")
        status, error = cursor.fetchone()
        assert status == mapped.status
        assert error == mapped.error


def test_finalize_rollback_keeps_raw_pending(isolated_db):
    store = NormalizationStore(connection=isolated_db)
    raw = RawEvent(b"<134>Dec 14 12:00:00 lab kernel: ok", "127.0.0.1", datetime.now(timezone.utc), "udp")
    receipt = store.append_raw(raw, raw_id=uuid4(), scope="live")
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    mapped.event_row["device_id"] = uuid4()  # Missing FK target forces transaction rollback.
    with pytest.raises(Exception):
        store.finalize(receipt, mapped)
    assert len(store.load_pending("live", 1)) == 1
    with isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM events")
        assert cursor.fetchone()[0] == 0


def test_receipt_collision_does_not_reuse_different_payload(isolated_db):
    store = NormalizationStore(connection=isolated_db)
    now, raw_id = datetime.now(timezone.utc), uuid4()
    store.append_raw(RawEvent(b"first", "127.0.0.1", now, "udp"), raw_id=raw_id, scope="live")
    with pytest.raises(ValueError, match="receipt"):
        store.append_raw(RawEvent(b"second", "127.0.0.1", now, "udp"), raw_id=raw_id, scope="live")


def test_uncertain_commit_retry_reuses_receipt_and_event(isolated_db):
    store = NormalizationStore(connection=isolated_db)
    raw = RawEvent(b"<134>Dec 14 12:00:00 lab kernel: ok", "127.0.0.1", datetime.now(timezone.utc), "api")
    raw_id = uuid4()
    # Simulate losing the commit reply: discard the successful result and repeat.
    store.append_raw(raw, raw_id=raw_id, scope="live")
    receipt = store.append_raw(raw, raw_id=raw_id, scope="live")
    mapped = map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext())
    store.finalize(receipt, mapped)
    store.finalize(receipt, map_normalized_event(raw, normalize_raw_event(raw), context=SourceContext()))
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM raw_syslogs")
        assert cursor.fetchone()[0] == 1
        cursor.execute("SELECT count(*) FROM events")
        assert cursor.fetchone()[0] == 1


def test_clock_gap_is_durable_without_fabricating_new_heartbeat(isolated_db):
    from app.workers.coverage_publisher import CoverageProof

    store = NormalizationStore(connection=isolated_db)
    future = datetime.now(timezone.utc) + timedelta(seconds=30)
    assert store.publish_coverage("live", CoverageProof(future, True, False, True, 0, future), future)
    store.mark_clock_gap("live")
    with isolated_db, isolated_db.cursor() as cursor:
        cursor.execute("SELECT status,heartbeat_at,details FROM pipeline_runtime_status WHERE component='normalizer'")
        status, heartbeat, details = cursor.fetchone()
        assert status == "unsafe"
        assert heartbeat == future
        assert details["clock_verified"] is False
        assert details["gap_pending"] is True
        assert details["safe_received_through"] == future.isoformat()
