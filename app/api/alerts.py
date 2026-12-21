"""Lab-facing alert reads and operator lifecycle actions."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
import psycopg2
from psycopg2.extras import RealDictCursor

from app.schemas.rule_read import decode_cursor, encode_cursor
from app.services.result_committer import ResultCommitter

router = APIRouter(prefix="/v1/alerts", tags=["Alerts"])


class OperatorChange(BaseModel):
    expected_version: int = Field(ge=1, strict=True)


def _dsn():
    value = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not value:
        raise HTTPException(503, detail={"code": "ALERT_STORE_UNAVAILABLE"})
    return value


def _read(statement, params=()):
    try:
        with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
            connection.set_session(readonly=True)
            with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout='3s'")
                cursor.execute(statement, params)
                return [dict(row) for row in cursor.fetchall()]
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "ALERT_STORE_UNAVAILABLE"}) from None


def _time(value):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
            raise ValueError()
        return parsed
    except (ValueError, AttributeError, OverflowError):
        raise HTTPException(422, detail={"code": "INVALID_UTC_TIME"}) from None


def _after(cursor, scope, count):
    try:
        return decode_cursor(cursor, scope, count)
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_CURSOR"}) from None


def _page(rows, limit, scope, keys):
    page = rows[:limit]
    return {
        "items": page,
        "has_more": len(rows) > limit,
        "next_cursor": encode_cursor(scope, [str(page[-1][key]) for key in keys]) if len(rows) > limit else None,
    }


def _alert(alert_id):
    rows = _read(
        """SELECT id,incident_name,rule_key,rule_version,group_values,hostname,severity,
                  signal_status,workflow_status,state_version,first_seen,last_seen,event_count,
                  summary,evidence_review_required,created_at,updated_at
           FROM alerts WHERE id=%s AND correlation_scope='live'""",
        (str(alert_id),),
    )
    if not rows:
        raise HTTPException(404, detail={"code": "ALERT_NOT_FOUND"})
    return rows[0]


@router.get("")
def list_alerts(
    from_time: str | None = Query(None, alias="from"),
    to_time: str | None = Query(None, alias="to"),
    hostname: str | None = None,
    rule_key: str | None = None,
    signal_status: str | None = None,
    workflow_status: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    cursor: str | None = None,
):
    start, end = _time(from_time), _time(to_time)
    if start and end and start >= end:
        raise HTTPException(422, detail={"code": "INVALID_TIME_RANGE"})
    if signal_status not in (None, "active", "recovered") or workflow_status not in (
        None,
        "new",
        "acknowledged",
        "closed",
    ):
        raise HTTPException(422, detail={"code": "INVALID_ALERT_STATUS"})
    filters = [
        start.isoformat() if start else None,
        end.isoformat() if end else None,
        hostname,
        rule_key,
        signal_status,
        workflow_status,
    ]
    scope = "alerts:" + hashlib.sha256(json.dumps(filters).encode()).hexdigest()[:16]
    after = _after(cursor, scope, 2)
    where = ["correlation_scope='live'"]
    params = []
    for column, value, operator in (
        ("last_seen", start, ">="),
        ("last_seen", end, "<"),
        ("hostname", hostname, "="),
        ("rule_key", rule_key, "="),
        ("signal_status", signal_status, "="),
        ("workflow_status", workflow_status, "="),
    ):
        if value is not None:
            where.append(f"{column}{operator}%s")
            params.append(value)
    if after:
        where.append("(last_seen,id)<(%s,%s::uuid)")
        params.extend([_time(after[0]), after[1]])
    rows = _read(
        """SELECT id,incident_name,rule_key,rule_version,group_values,hostname,severity,
                  signal_status,workflow_status,state_version,first_seen,last_seen,event_count,
                  summary,evidence_review_required,created_at,updated_at
           FROM alerts WHERE """ + " AND ".join(where) + " ORDER BY last_seen DESC,id DESC LIMIT %s",
        (*params, limit + 1),
    )
    return _page(rows, limit, scope, ("last_seen", "id"))


@router.get("/{alert_id}")
def get_alert(alert_id: UUID):
    return _alert(alert_id)


@router.get("/{alert_id}/events")
def alert_events(alert_id: UUID, limit: int = Query(50, ge=1, le=100), cursor: str | None = None):
    _alert(alert_id)
    scope = f"alert-events:{alert_id}"
    after = _after(cursor, scope, 2)
    params = [str(alert_id)]
    boundary = ""
    if after:
        boundary = "AND (ae.event_received_at,ae.event_id)<(%s,%s::uuid)"
        params.extend([_time(after[0]), after[1]])
    rows = _read(
        """SELECT ae.event_id,ae.event_received_at,ae.relation_type,ae.evidence_active,
                  ae.matched_at,ae.invalidated_at,ae.invalidation_reason,
                  e.event_time,COALESCE(e.event_time,e.received_at) AS effective_ts,e.time_status,
                  e.source_ip,e.hostname,e.vendor,e.facility,e.severity,e.program,e.mnemonic,
                  e.category,e.message,e.attributes,e.normalization_status
           FROM alert_events ae
           JOIN events e
             ON e.id=ae.event_id
            AND e.received_at=ae.event_received_at
            AND e.correlation_scope=ae.correlation_scope
           WHERE ae.alert_id=%s AND ae.correlation_scope='live' """
        + boundary
        + " ORDER BY ae.event_received_at DESC,ae.event_id DESC LIMIT %s",
        (*params, limit + 1),
    )
    return _page(rows, limit, scope, ("event_received_at", "event_id"))


@router.get("/{alert_id}/history")
def alert_history(alert_id: UUID, limit: int = Query(50, ge=1, le=100), cursor: str | None = None):
    _alert(alert_id)
    scope = f"alert-history:{alert_id}"
    after = _after(cursor, scope, 1)
    try:
        version = int(after[0]) if after else None
        if version is not None and version < 1:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, detail={"code": "INVALID_CURSOR"}) from None
    rows = _read(
        """SELECT state_version,effective_at,recorded_at,actor,decision_source,reason_code,
                  before_state,after_state,changed_event_locators
           FROM alert_state_history WHERE alert_id=%s """
        + ("AND state_version<%s " if after else "")
        + "ORDER BY state_version DESC LIMIT %s",
        (str(alert_id), *([version] if version is not None else []), limit + 1),
    )
    return _page(rows, limit, scope, ("state_version",))


def _operator(token, request):
    if request.app.state.user_auth_mode == "local":
        actor = getattr(request.state, "user_actor", None)
        if actor is None:
            raise HTTPException(401, detail={"code": "LOGIN_REQUIRED"})
        return actor["id"]
    expected = os.getenv("N42_LAB_OPERATOR_TOKEN")
    if not expected:
        raise HTTPException(503, detail={"code": "ALERT_ACTIONS_DISABLED"})
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(401, detail={"code": "OPERATOR_TOKEN_REQUIRED"})
    return "lab-operator"


def _change(alert_id, body, token, action, request):
    actor = _operator(token, request)
    try:
        with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
            committer = ResultCommitter(connection, "live")
            if action == "ACK":
                committer.acknowledge(
                    alert_id, actor=actor, authorize=lambda *_: True, expected_version=body.expected_version
                )
            else:
                committer.close(
                    alert_id, actor=actor, authorize=lambda *_: True, expected_version=body.expected_version
                )
    except ValueError as error:
        if "not found" in str(error):
            raise HTTPException(404, detail={"code": "ALERT_NOT_FOUND"}) from None
        raise HTTPException(409, detail={"code": "ALERT_STATE_CONFLICT", "message": str(error)}) from None
    except psycopg2.Error:
        raise HTTPException(503, detail={"code": "ALERT_STORE_UNAVAILABLE"}) from None
    return _alert(alert_id)


@router.post("/{alert_id}/ack")
def acknowledge_alert(
    alert_id: UUID, body: OperatorChange, request: Request, x_lab_operator_token: str | None = Header(None)
):
    return _change(alert_id, body, x_lab_operator_token, "ACK", request)


@router.post("/{alert_id}/close")
def close_alert(
    alert_id: UUID, body: OperatorChange, request: Request, x_lab_operator_token: str | None = Header(None)
):
    return _change(alert_id, body, x_lab_operator_token, "CLOSE", request)
