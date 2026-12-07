"""Publish correlation coverage only from upstream proof and durable backlog checks."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class CoverageProof:
    safe_received_through: datetime
    ingress_drained: bool
    unresolved_gap: bool
    clock_verified: bool
    clock_margin_ms: int
    safe_since: datetime | None = None


class PostgresCoveragePublisher:
    def __init__(self, connection: Any, *, scope: str, component: str = "normalizer") -> None:
        self.connection = connection
        self.scope = scope
        self.component = component

    def publish(self, proof: CoverageProof, *, now_utc: datetime) -> bool:
        """Persist a fresh heartbeat and verified cutoff; return whether recovery is safe."""
        for value in (proof.safe_received_through, proof.safe_since, now_utc):
            if value is None:
                continue
            if value.tzinfo is None or value.utcoffset() != timezone.utc.utcoffset(value):
                raise ValueError("coverage timestamps must be UTC")
        if type(proof.clock_margin_ms) is not int or proof.clock_margin_ms < 0:
            raise ValueError("clock margin must be a nonnegative integer")
        if proof.safe_received_through > now_utc:
            raise ValueError("coverage cannot extend into the future")
        if proof.safe_since is not None and proof.safe_since > proof.safe_received_through:
            raise ValueError("safe_since cannot exceed coverage")
        with self.connection:
            with self.connection.cursor() as cursor:
                cursor.execute(
                    """SELECT details->>'safe_received_through' FROM pipeline_runtime_status
                       WHERE component=%s AND correlation_scope=%s FOR UPDATE""",
                    (self.component, self.scope),
                )
                row = cursor.fetchone()
                previous = datetime.fromisoformat(row[0]) if row and row[0] else None
                if previous is not None and proof.safe_received_through < previous:
                    raise ValueError("coverage cannot move backwards")
                cursor.execute(
                    """SELECT EXISTS(SELECT 1 FROM raw_syslogs
                         WHERE correlation_scope=%s AND received_at<=%s
                           AND parse_status IN ('pending','failed'))""",
                    (self.scope, proof.safe_received_through),
                )
                raw_backlog = cursor.fetchone()[0]
                cursor.execute(
                    """SELECT EXISTS(SELECT 1 FROM events
                         WHERE correlation_scope=%s AND received_at<=%s
                           AND normalization_status IN ('success','partial')
                           AND correlation_status='pending')""",
                    (self.scope, proof.safe_received_through),
                )
                event_backlog = cursor.fetchone()[0]
                safe = (
                    proof.ingress_drained
                    and not proof.unresolved_gap
                    and proof.clock_verified
                    and not raw_backlog
                    and not event_backlog
                    and proof.safe_since is not None
                )
                details = {
                    "safe_received_through": proof.safe_received_through.isoformat(),
                    "backlog_at_or_before_cutoff": raw_backlog or event_backlog or not proof.ingress_drained,
                    "unresolved_gap": proof.unresolved_gap,
                    "clock_verified": proof.clock_verified,
                    "clock_margin_ms": proof.clock_margin_ms,
                    "safe_since": proof.safe_since.isoformat() if proof.safe_since is not None else None,
                }
                cursor.execute(
                    """INSERT INTO pipeline_runtime_status
                       (component,correlation_scope,status,heartbeat_at,coverage_started_at,details)
                       VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                       ON CONFLICT (component,correlation_scope) DO UPDATE SET
                         status=EXCLUDED.status,heartbeat_at=EXCLUDED.heartbeat_at,
                         coverage_started_at=COALESCE(pipeline_runtime_status.coverage_started_at,
                                                     EXCLUDED.coverage_started_at),
                         details=EXCLUDED.details,row_version=pipeline_runtime_status.row_version+1""",
                    (
                        self.component,
                        self.scope,
                        "running" if safe else "unsafe",
                        now_utc,
                        now_utc,
                        json.dumps(details),
                    ),
                )
        return safe
