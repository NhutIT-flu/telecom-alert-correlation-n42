"""Import initial SQL configuration once; never replace persisted rule revisions."""

from contextlib import closing
import os
from pathlib import Path

DEFAULT_RULES_SQL = Path(__file__).resolve().parents[2] / "docker" / "default-rules.sql"


def bootstrap_default_rules(connection, *, sql_path=None):
    """Own a short transaction and serialize all startup/configuration writers.

    An existing row, including a disabled draft or a different logical rule,
    suppresses the entire import. SQL is not read when DB configuration exists.
    """
    if connection.autocommit or connection.get_transaction_status() != 0:
        raise RuntimeError("rule bootstrap requires an idle transaction connection")
    with connection, connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout='3s'")
        cursor.execute("SET LOCAL statement_timeout='10s'")
        cursor.execute("SELECT EXISTS(SELECT 1 FROM public.rules)")
        if cursor.fetchone()[0]:
            return False
        cursor.execute("LOCK TABLE public.rules IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute("SELECT EXISTS(SELECT 1 FROM public.rules)")
        if cursor.fetchone()[0]:
            return False
        source = DEFAULT_RULES_SQL if sql_path is None else Path(sql_path)
        cursor.execute(source.read_text(encoding="utf-8-sig"))
    return True


def bootstrap_rules_from_environment():
    """API can run without a configured DB; configured DB errors stop startup."""
    dsn = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not dsn or not dsn.strip():
        return False
    import psycopg2

    with closing(psycopg2.connect(dsn, connect_timeout=3)) as connection:
        return bootstrap_default_rules(connection)
