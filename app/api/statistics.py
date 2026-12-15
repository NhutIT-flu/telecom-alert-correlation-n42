"""Event counts for the lab statistics chart."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query

from app.api.alerts import _read, _time

router = APIRouter(prefix="/v1/statistics", tags=["Statistics"])

BUCKET_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "6h": 21600, "12h": 43200, "1d": 86400}
SEVERITIES = ("CRITICAL", "MAJOR", "WARNING", "INFO", "DEBUG", "UNKNOWN")


def _counts():
    return {name: 0 for name in SEVERITIES}


@router.get("/events")
def event_statistics(
    from_time: str = Query(alias="from"),
    to_time: str = Query(alias="to"),
    bucket: str = "1h",
):
    start, end = _time(from_time), _time(to_time)
    if start >= end or bucket not in BUCKET_SECONDS:
        raise HTTPException(422, detail={"code": "INVALID_STATISTICS_QUERY"})
    seconds = BUCKET_SECONDS[bucket]
    first = int(start.timestamp()) // seconds * seconds
    last = int((end - timedelta(microseconds=1)).timestamp()) // seconds * seconds
    if (last - first) // seconds + 1 > 2000:
        raise HTTPException(422, detail={"code": "TOO_MANY_BUCKETS"})
    rows = _read(
        """SELECT date_bin(%s::interval,received_at,'1970-01-01T00:00:00Z'::timestamptz) AS bucket_time,
                  CASE WHEN severity BETWEEN 0 AND 2 THEN 'CRITICAL'
                       WHEN severity=3 THEN 'MAJOR' WHEN severity=4 THEN 'WARNING'
                       WHEN severity BETWEEN 5 AND 6 THEN 'INFO' WHEN severity=7 THEN 'DEBUG'
                       ELSE 'UNKNOWN' END AS level, count(*) AS count
           FROM events WHERE correlation_scope='live' AND received_at >= %s AND received_at < %s
           GROUP BY 1,2 ORDER BY 1""",
        (f"{seconds} seconds", start, end),
    )
    points = []
    summary = _counts()
    grouped = {}
    for row in rows:
        grouped.setdefault(row["bucket_time"], {})[row["level"]] = row["count"]
    for offset in range(first, last + 1, seconds):
        instant = datetime.fromtimestamp(offset, timezone.utc)
        counts = _counts()
        counts.update(grouped.get(instant, {}))
        for name in SEVERITIES:
            summary[name] += counts[name]
        points.append(
            {"timestamp": instant.isoformat().replace("+00:00", "Z"), "counts": counts, "total": sum(counts.values())}
        )
    summary["total"] = sum(summary.values())
    return {
        "from": start.isoformat().replace("+00:00", "Z"),
        "to": end.isoformat().replace("+00:00", "Z"),
        "bucket": bucket,
        "points": points,
        "summary": summary,
    }
