"""Read-only container probe for this worker instance, independent of coverage readiness."""

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
import tempfile


def instance_path():
    return Path(os.environ.get("N42_RULE_INSTANCE_FILE", str(Path(tempfile.gettempdir()) / "n42-rule-instance")))


def evaluate_health(row, owner, *, now, max_age):
    if not math.isfinite(max_age) or max_age <= 0:
        raise ValueError("health max age must be finite and positive")
    if row is None:
        return {"healthy": False, "state": "missing"}
    instance, status, heartbeat, worker = row
    age = (now - heartbeat).total_seconds()
    worker = worker if isinstance(worker, dict) else {}
    state = worker.get("state", "starting")
    return {
        "healthy": instance == owner
        and status == "running"
        and state in ("running", "waiting_coverage")
        and 0 <= age <= max_age,
        "state": state,
        "reason": worker.get("reason"),
        "heartbeat_age_seconds": age,
    }


def main():
    import psycopg2

    try:
        owner = instance_path().read_text(encoding="utf-8").strip()
        with psycopg2.connect(
            os.environ["N42_DATABASE_DSN"], connect_timeout=3, options="-c statement_timeout=2000"
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT owner_instance_id,status,heartbeat_at,details->'worker',clock_timestamp()
                    FROM pipeline_runtime_status WHERE component='correlation' AND correlation_scope=%s""",
                    (os.environ.get("N42_CORRELATION_SCOPE", "live"),),
                )
                row = cursor.fetchone()
                result = evaluate_health(
                    row[:4] if row else None,
                    owner,
                    now=row[4] if row else datetime.now(timezone.utc),
                    max_age=float(os.environ.get("N42_RULE_HEALTH_MAX_AGE", "120")),
                )
    except Exception as error:
        result = {"healthy": False, "state": "unavailable", "error_type": type(error).__name__}
    print(json.dumps(result))
    raise SystemExit(0 if result["healthy"] else 1)


if __name__ == "__main__":
    main()
