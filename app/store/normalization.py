"""Idempotent raw-first writer for the existing Storage v2 schema."""

import base64
import os
from uuid import UUID

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from app.models.raw_event import RawEvent
from app.pipeline.contracts import EventReceipt, MappedNormalization, IngressEnvelope


class NormalizationStore:
    def __init__(self, dsn=None, *, connection=None):
        self.dsn = dsn
        self.connection = connection
        self.owns_connection = connection is None
        self.owner_scope = None

    def _connect(self):
        if self.connection is None or self.connection.closed:
            if not self.dsn:
                raise RuntimeError("normalization database is unavailable")
            self.connection = psycopg2.connect(self.dsn, connect_timeout=5, options="-c statement_timeout=5000")
            if self.owner_scope is not None:
                self._lock_owner(self.connection, self.owner_scope)
        return self.connection

    def close(self):
        if self.owns_connection and self.connection is not None:
            self.connection.close()
        if self.owns_connection:
            self.connection = None

    def acquire_owner(self, scope):
        conn = self._connect()
        self._lock_owner(conn, scope)
        self.owner_scope = scope

    @staticmethod
    def _lock_owner(conn, scope):
        with conn, conn.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(7214,hashtext(%s))", (scope,))
            if not cursor.fetchone()[0]:
                raise RuntimeError("another normalization instance owns this scope")

    @staticmethod
    def _raw_storage(raw):
        envelope = raw if isinstance(raw, IngressEnvelope) else IngressEnvelope(raw)
        raw = envelope.raw
        try:
            text = raw.payload.decode("utf-8")
            if "\x00" in text:
                raise ValueError("NUL cannot be stored in PostgreSQL TEXT")
            encoding = "utf-8"
        except (UnicodeDecodeError, ValueError):
            text, encoding = base64.b64encode(raw.payload).decode("ascii"), "base64"
        metadata = {
            "source_ip": raw.source_ip,
            "payload_encoding": encoding,
            "payload_truncated": raw.payload_truncated,
            "original_payload_size": raw.original_payload_size,
        }
        if envelope.authenticated_device_id is not None:
            metadata.update(
                authenticated_device_id=str(envelope.authenticated_device_id), auth_method=envelope.auth_method
            )
        return text, metadata

    @staticmethod
    def _receipt(row):
        metadata = row["source_metadata"]
        payload = (
            base64.b64decode(row["raw_payload"], validate=True)
            if metadata.get("payload_encoding") == "base64"
            else row["raw_payload"].encode("utf-8")
        )
        raw = RawEvent(
            payload,
            metadata["source_ip"],
            row["received_at"],
            row["ingest_source"],
            metadata.get("payload_truncated", False),
            metadata.get("original_payload_size"),
        )
        device_id = metadata.get("authenticated_device_id")
        return EventReceipt(
            UUID(str(row["raw_id"])),
            raw.received_at,
            row["correlation_scope"],
            raw,
            UUID(device_id) if device_id else None,
            metadata.get("auth_method"),
        )

    def append_raw(self, raw, *, raw_id, scope):
        conn = self._connect()
        text, metadata = self._raw_storage(raw)
        envelope = raw if isinstance(raw, IngressEnvelope) else IngressEnvelope(raw)
        raw = envelope.raw
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """INSERT INTO raw_syslogs(raw_id,raw_payload,received_at,ingest_source,correlation_scope,
                       source_metadata,parse_status) VALUES (%s,%s,%s,%s,%s,%s,'pending')
                       ON CONFLICT(raw_id) DO NOTHING""",
                (str(raw_id), text, raw.received_at, raw.channel, scope, Json(metadata)),
            )
            cursor.execute("SELECT * FROM raw_syslogs WHERE raw_id=%s", (str(raw_id),))
            receipt = self._receipt(cursor.fetchone())
            if (
                receipt.scope != scope
                or receipt.raw != raw
                or receipt.authenticated_device_id != envelope.authenticated_device_id
                or receipt.auth_method != envelope.auth_method
            ):
                raise ValueError("raw receipt collision")
        return receipt

    def load_pending(self, scope, limit):
        conn = self._connect()
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """SELECT * FROM raw_syslogs WHERE correlation_scope=%s AND parse_status='pending'
                   ORDER BY received_at,raw_id LIMIT %s""",
                (scope, limit),
            )
            return [self._receipt(row) for row in cursor.fetchall()]

    def finalize(self, receipt: EventReceipt, mapped: MappedNormalization):
        conn = self._connect()
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SELECT * FROM raw_syslogs WHERE raw_id=%s FOR UPDATE", (str(receipt.raw_id),))
            current = cursor.fetchone()
            if current is None or self._receipt(current) != receipt:
                raise ValueError("unknown or mismatched raw receipt")
            if current["parse_status"] != "pending":
                return  # Includes uncertain commit replies: retry reads the already committed outcome.
            if mapped.event_row is not None:
                row = dict(mapped.event_row)
                row.update(
                    id=str(receipt.raw_id),
                    received_at=receipt.received_at,
                    creator_raw_id=str(receipt.raw_id),
                    correlation_scope=receipt.scope,
                )
                # JSON metadata is always valid UTF-8; parser details are encoded by Json.
                columns = list(row)
                values = []
                for column in columns:
                    value = row[column]
                    if isinstance(value, dict):
                        value = Json(value)
                    elif isinstance(value, UUID):
                        value = str(value)
                    values.append(value)
                # Column names come only from the internal mapper, never from a request.
                from psycopg2 import sql

                cursor.execute(
                    sql.SQL("INSERT INTO events ({}) VALUES ({})").format(
                        sql.SQL(",").join(map(sql.Identifier, columns)),
                        sql.SQL(",").join(sql.Placeholder() for _ in columns),
                    ),
                    values,
                )
                if receipt.scope == "live" and os.getenv("N42_ENABLE_EVENT_STREAM", "false").lower() in (
                    "true",
                    "1",
                    "yes",
                ):
                    cursor.execute("""UPDATE event_stream_counter SET last_sequence=last_sequence+1
                           WHERE correlation_scope='live' RETURNING last_sequence""")
                    sequence = cursor.fetchone()
                    if sequence is not None:
                        cursor.execute(
                            """INSERT INTO event_stream_outbox
                               (publish_sequence,event_id,event_received_at,correlation_scope)
                               VALUES (%s,%s,%s,'live')""",
                            (sequence["last_sequence"], str(receipt.raw_id), receipt.received_at),
                        )
            cursor.execute(
                """UPDATE raw_syslogs SET parse_status=%s,parse_error=%s,event_id=%s,event_received_at=%s,
                   processing_metadata=processing_metadata || %s WHERE raw_id=%s""",
                (
                    mapped.status,
                    mapped.error,
                    str(receipt.raw_id) if mapped.event_row is not None else None,
                    receipt.received_at if mapped.event_row is not None else None,
                    Json({"diagnostics": list(mapped.diagnostics)}),
                    str(receipt.raw_id),
                ),
            )

    def publish_coverage(self, scope, proof, now):
        from app.workers.coverage_publisher import PostgresCoveragePublisher

        return PostgresCoveragePublisher(self._connect(), scope=scope).publish(proof, now_utc=now)

    def mark_clock_gap(self, scope):
        """Invalidate coverage without moving either timestamp or certified cutoff."""
        conn = self._connect()
        with conn, conn.cursor() as cursor:
            cursor.execute(
                """UPDATE pipeline_runtime_status SET status='unsafe', row_version=row_version+1,
                   details=details || jsonb_build_object(
                     'clock_verified',false,'unresolved_gap',true,'gap_pending',true,'safe_since',NULL,
                     'gap_observed_at',to_char(heartbeat_at AT TIME ZONE 'UTC',
                                              'YYYY-MM-DD"T"HH24:MI:SS.US') || '+00:00',
                     'gap_epoch',COALESCE((details->>'gap_epoch')::bigint,0) +
                       CASE WHEN details->>'gap_pending'='true' THEN 0 ELSE 1 END)
                   WHERE component='normalizer' AND correlation_scope=%s""",
                (scope,),
            )
