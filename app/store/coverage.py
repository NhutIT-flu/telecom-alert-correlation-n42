"""Read and lock the upstream proof without inspecting raw ingestion rows."""

import hashlib
import json

from app.services.source_coverage import CoverageStamp


def read_coverage_row(cursor, component, scope, *, lock=False):
    cursor.execute(
        """SELECT heartbeat_at,coverage_started_at,status,details,row_version
           FROM pipeline_runtime_status WHERE component=%s AND correlation_scope=%s""" + (" FOR SHARE" if lock else ""),
        (component, scope),
    )
    return cursor.fetchone()


def stamp_for(scope, component, row):
    data = json.dumps(row, default=str, sort_keys=True, separators=(",", ":"))
    return CoverageStamp(scope, component, hashlib.sha256(data.encode()).hexdigest())


def lock_current_coverage(cursor, decision, scope):
    stamp = decision.stamp
    if stamp is None:
        return True  # Direct internal decisions used by replay/lab adapters.
    if stamp.scope != scope or stamp.component == "correlation":
        return False
    row = read_coverage_row(cursor, stamp.component, stamp.scope, lock=True)
    return row is not None and stamp_for(stamp.scope, stamp.component, row) == stamp
