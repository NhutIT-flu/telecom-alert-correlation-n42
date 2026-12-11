"""Read DB configuration with connections independent of worker ownership."""

from contextlib import closing

import psycopg2
from psycopg2.extras import RealDictCursor


class RuleStoreUnavailable(RuntimeError):
    pass


class RuleReadStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def _query(self, statement, params, *, rule_key=None):
        try:
            with closing(psycopg2.connect(self.dsn, connect_timeout=3)) as connection:
                connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
                with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SET LOCAL statement_timeout='3s'")
                    if rule_key is not None:
                        cursor.execute("SELECT 1 FROM rules WHERE rule_key=%s LIMIT 1", (rule_key,))
                        if cursor.fetchone() is None:
                            return None
                    cursor.execute(statement, params)
                    return [dict(row) for row in cursor.fetchall()]
        except psycopg2.Error:
            raise RuleStoreUnavailable() from None

    def rules(self, limit, after):
        # Prefer the enabled revision's name; drafts/retired-only keys remain readable.
        return self._query(
            """SELECT DISTINCT ON (rule_key COLLATE "C") rule_key,name,
               max(CASE WHEN enabled THEN version END) OVER (PARTITION BY rule_key) AS enabled_revision
               FROM rules WHERE (%s::text IS NULL OR rule_key COLLATE "C">%s COLLATE "C")
               ORDER BY rule_key COLLATE "C",enabled DESC,created_at DESC,id LIMIT %s""",
            (after[0] if after else None, after[0] if after else None, limit + 1),
        )

    def revisions(self, key, limit, after):
        return self._query(
            """SELECT id,rule_key,version,name,handler_key,handler_revision,definition,alert_severity,
               enabled,activated_at,created_at FROM rules WHERE rule_key=%s
               AND (%s::text IS NULL OR (version COLLATE "C",id)>(%s COLLATE "C",%s::uuid))
               ORDER BY version COLLATE "C",id LIMIT %s""",
            (key, after[0] if after else None, after[0] if after else None, after[1] if after else None, limit + 1),
            rule_key=key,
        )

    def detail(self, key, version):
        rows = self._query(
            """SELECT id,rule_key,version,name,handler_key,handler_revision,definition,alert_severity,
               enabled,activated_at,created_at FROM rules WHERE rule_key=%s AND version=%s""",
            (key, version),
        )
        return rows[0] if rows else None
