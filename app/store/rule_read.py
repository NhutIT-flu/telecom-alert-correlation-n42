"""Read DB configuration with connections independent of worker ownership."""

from contextlib import contextmanager
from threading import Lock
from time import monotonic

import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool, PoolError


class RuleStoreUnavailable(RuntimeError):
    pass


class RuleReadStore:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self._pool = None
        self._pool_lock = Lock()
        self._closed = False
        self._initializing = False
        self._retry_at = 0.0

    def _get_pool(self):
        with self._pool_lock:
            if self._closed:
                raise PoolError("rule read store is closed")
            if self._pool is not None:
                return self._pool
            if self._initializing or monotonic() < self._retry_at:
                raise PoolError("rule read pool temporarily unavailable")
            self._initializing = True
        # Network I/O must not hold the state lock: concurrent readers fail fast.
        try:
            pool = ThreadedConnectionPool(1, 5, self.dsn, connect_timeout=3)
        except BaseException:
            with self._pool_lock:
                self._initializing = False
                self._retry_at = monotonic() + 3.0
            raise
        with self._pool_lock:
            self._initializing = False
            if self._closed:
                pool.closeall()
                raise PoolError("rule read store is closed")
            self._pool = pool
            return pool

    def close(self):
        with self._pool_lock:
            if not self._closed:
                self._closed = True
                if self._pool is not None:
                    self._pool.closeall()

    @contextmanager
    def _connection(self):
        pool = self._get_pool()
        connection = pool.getconn()
        try:
            yield connection
        finally:
            pool.putconn(connection, close=bool(connection.closed))

    def _query(self, statement, params):
        try:
            with self._connection() as connection:
                connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
                with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute("SET LOCAL statement_timeout='3s'")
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
        rows = self._query(
            """WITH key_status AS (
                   SELECT EXISTS(SELECT 1 FROM rules WHERE rule_key=%s) AS _key_exists
               ), revision_page AS (
                   SELECT id,rule_key,version,name,handler_key,handler_revision,definition,alert_severity,
                          enabled,activated_at,created_at FROM rules WHERE rule_key=%s
                   AND (%s::text IS NULL OR (version COLLATE "C",id)>(%s COLLATE "C",%s::uuid))
                   ORDER BY version COLLATE "C",id LIMIT %s
               )
               SELECT key_status._key_exists,revision_page.*
               FROM key_status LEFT JOIN revision_page ON true
               ORDER BY revision_page.version COLLATE "C",revision_page.id""",
            (
                key,
                key,
                after[0] if after else None,
                after[0] if after else None,
                after[1] if after else None,
                limit + 1,
            ),
        )
        if not rows[0]["_key_exists"]:
            return None
        for row in rows:
            row.pop("_key_exists")
        return [row for row in rows if row["id"] is not None]

    def detail(self, key, version):
        rows = self._query(
            """SELECT id,rule_key,version,name,handler_key,handler_revision,definition,alert_severity,
               enabled,activated_at,created_at FROM rules WHERE rule_key=%s AND version=%s""",
            (key, version),
        )
        return rows[0] if rows else None
