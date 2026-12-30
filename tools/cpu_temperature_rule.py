"""Validate/publish/disable N42-66 revisions. DSN comes from environment only.

python -m tools.cpu_temperature_rule validate --config N42-CICD/N42-66-rule.json
python -m tools.cpu_temperature_rule publish --config ... --version 1 --severity 3 --actor ... --reason ...
python -m tools.cpu_temperature_rule disable --actor ... --reason ...
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import psycopg2

from app.models.cpu_temperature import CpuDefinition
from app.services.rule_registry import RuleRegistry, default_registrations

KEY = "cpu_high_temperature"


def publish(connection, definition, *, version, severity, actor, reason):
    definition = CpuDefinition.model_validate(definition).model_dump(mode="json")
    if not isinstance(version, str) or not version.strip() or len(version) > 100:
        raise ValueError("nonempty revision version required")
    if type(severity) is not int or not 0 <= severity <= 7:
        raise ValueError("severity must be an integer from 0 to 7")
    if not actor.strip() or not reason.strip():
        raise ValueError("actor and reason are required")
    if connection.autocommit or connection.get_transaction_status() != 0:
        raise ValueError("publication requires an idle transaction connection")
    with connection, connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout='3s'")
        cursor.execute("SET LOCAL statement_timeout='5s'")
        cursor.execute("LOCK TABLE rules IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid='public.alert_events'::regclass AND contype='c'"
        )
        constraints = " ".join(row[0] for row in cursor.fetchall())
        if "'trigger'" not in constraints or "'recovery'" not in constraints:
            raise ValueError("apply 20261210_n42_65_evidence_roles.sql before CPU publication")
        cursor.execute(
            "SELECT id,definition,alert_severity,activated_at FROM rules WHERE rule_key=%s AND version=%s",
            (KEY, version),
        )
        existing = cursor.fetchone()
        if existing and (existing[1] != definition or existing[2] != severity):
            raise ValueError("revision content is immutable; use a new version")
        identifier = UUID(str(existing[0])) if existing else uuid4()
        cursor.execute("UPDATE rules SET enabled=false WHERE rule_key=%s AND enabled", (KEY,))
        cursor.execute(
            """INSERT INTO rules(id,rule_key,version,name,handler_key,handler_revision,enabled,
                   activated_at,alert_severity,definition)
               VALUES (%s,%s,%s,'CPU high temperature',%s,'1',true,%s,%s,%s::jsonb)
               ON CONFLICT(rule_key,version) DO UPDATE SET enabled=true,
                   activated_at=COALESCE(rules.activated_at,EXCLUDED.activated_at)""",
            (str(identifier), KEY, version, KEY, datetime.now(timezone.utc), severity, json.dumps(definition)),
        )
        cursor.execute(
            "SELECT id,rule_key,version,name,handler_key,handler_revision,"
            "enabled,activated_at,alert_severity,definition FROM rules"
        )
        columns = [x[0] for x in cursor.description]
        publications = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
        for row in publications:
            row["id"] = UUID(str(row["id"]))
        snapshot = RuleRegistry(default_registrations()).load(publications, scope="live")
        cursor.execute(
            """SELECT DISTINCT r.id FROM alerts a JOIN rules r ON r.rule_key=a.rule_key AND r.version=a.rule_version
               WHERE a.workflow_status<>'closed'"""
        )
        from app.services.revision_owner import RevisionOwner

        RevisionOwner.validate_grouping(snapshot, {UUID(str(row[0])) for row in cursor.fetchall()})
        _audit(cursor, "publish", version, actor, reason)
    return str(identifier)


def disable(connection, *, actor, reason):
    if not actor.strip() or not reason.strip():
        raise ValueError("actor and reason are required")
    if connection.autocommit or connection.get_transaction_status() != 0:
        raise ValueError("disable requires an idle transaction connection")
    with connection, connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout='3s'")
        cursor.execute("SET LOCAL statement_timeout='5s'")
        cursor.execute("LOCK TABLE rules IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute("UPDATE rules SET enabled=false WHERE rule_key=%s AND enabled RETURNING version", (KEY,))
        versions = [x[0] for x in cursor.fetchall()]
        _audit(cursor, "disable", versions, actor, reason)
    return versions


def _audit(cursor, action, version, actor, reason):
    audit = {
        "action": action,
        "version": version,
        "actor": actor[:255],
        "reason": reason[:2000],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    cursor.execute(
        """INSERT INTO pipeline_runtime_status(component,correlation_scope,status,details)
           VALUES ('cpu_rule_admin','live','running',%s::jsonb)
           ON CONFLICT(component,correlation_scope) DO UPDATE
           SET details=EXCLUDED.details,row_version=pipeline_runtime_status.row_version+1,heartbeat_at=now()""",
        (json.dumps({"last_publication_action": audit}),),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "publish", "disable"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--severity", type=int)
    parser.add_argument("--actor")
    parser.add_argument("--reason")
    args = parser.parse_args()
    definition = None
    if args.action != "disable":
        if args.config is None:
            parser.error("--config is required")
        definition = CpuDefinition.model_validate_json(args.config.read_text(encoding="utf-8-sig")).model_dump(
            mode="json"
        )
    if args.action == "validate":
        print(json.dumps({"valid": True, "rule_key": KEY, "definition": definition}))
        return
    if not args.actor or not args.reason:
        parser.error("--actor and --reason are required for mutations")
    dsn = os.environ.get("N42_DATABASE_DSN")
    if not dsn:
        parser.error("N42_DATABASE_DSN is required; never pass credentials in arguments")
    if args.action == "publish" and (args.version is None or args.severity is None):
        parser.error("--version and --severity are required")
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as connection:
        if args.action == "publish":
            result = publish(
                connection,
                definition,
                version=args.version,
                severity=args.severity,
                actor=args.actor,
                reason=args.reason,
            )
        else:
            result = disable(connection, actor=args.actor, reason=args.reason)
    print(json.dumps({"action": args.action, "result": result}))


if __name__ == "__main__":
    main()
