"""PostgreSQL backed local accounts, opaque web sessions and explicit permissions."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
import secrets
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
import psycopg2

COOKIE_NAME = "__Host-n42_session"
LAB_COOKIE_NAME = "n42_lab_session"
ROLES = {
    "viewer": frozenset({"event.read", "alert.read", "rule.read", "statistics.read", "stream.read"}),
    "operator": frozenset(
        {"event.read", "alert.read", "rule.read", "statistics.read", "stream.read", "alert.ack", "alert.close"}
    ),
    "auditor": frozenset(
        {
            "event.read",
            "alert.read",
            "rule.read",
            "statistics.read",
            "stream.read",
            "raw.read",
            "audit.read",
            "guard.read",
        }
    ),
    "admin": frozenset(
        {
            "event.read",
            "alert.read",
            "alert.ack",
            "alert.close",
            "rule.read",
            "statistics.read",
            "stream.read",
            "raw.read",
            "system.health.read",
            "device.read",
            "udp_source.manage",
            "ingest.import",
            "user.manage",
            "audit.read",
            "guard.read",
        }
    ),
    "guard_resolver": frozenset({"guard.read", "guard.release"}),
}
HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_DUMMY_HASH = HASHER.hash("n42-invalid-account-password")
IDLE = timedelta(minutes=30)
ABSOLUTE = timedelta(hours=8)


def is_http_loopback_origin(value: str | None) -> bool:
    if not value:
        return False
    parsed = urlsplit(value)
    try:
        return (
            parsed.scheme == "http"
            and parsed.hostname in ("127.0.0.1", "localhost")
            and parsed.port is not None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


def cookie_settings() -> tuple[str, bool]:
    if os.getenv("N42_USER_AUTH_ALLOW_HTTP_LOOPBACK") == "true" and is_http_loopback_origin(
        os.getenv("N42_USER_AUTH_ORIGIN")
    ):
        return LAB_COOKIE_NAME, False
    return COOKIE_NAME, True


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _dsn() -> str:
    value = os.getenv("N42_DATABASE_DSN") or os.getenv("DATABASE_URL")
    if not value:
        raise RuntimeError("user auth database is not configured")
    return value


def _audit(cursor, actor, action, decision, target_type=None, target_id=None, reason=None):
    cursor.execute(
        """INSERT INTO n42_security_audit(actor_user_id,action,target_type,target_id,decision,reason)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (actor, action, target_type, target_id, decision, reason),
    )


def login(username: str, password: str) -> tuple[str, str, dict] | None:
    username = username.strip().lower()
    now = datetime.now(timezone.utc)
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,password_hash,status,must_change_password,authz_version,locked_until
                   FROM n42_users WHERE username=%s FOR UPDATE""",
                (username,),
            )
            row = cursor.fetchone()
            encoded = row[1] if row else _DUMMY_HASH
            try:
                valid = HASHER.verify(encoded, password)
            except VerificationError:
                valid = False
            if row is None or not valid or row[2] != "active" or (row[5] and row[5] > now):
                if row and row[2] == "active":
                    cursor.execute(
                        """UPDATE n42_users SET failed_attempts=failed_attempts+1,
                           locked_until=CASE WHEN failed_attempts+1>=5 THEN %s ELSE locked_until END
                           WHERE id=%s""",
                        (now + timedelta(minutes=15), row[0]),
                    )
                _audit(cursor, row[0] if row else None, "login", "denied", "user", str(row[0]) if row else None)
                return None
            if row[3]:
                _audit(cursor, row[0], "login", "denied", "user", str(row[0]), "PASSWORD_CHANGE_REQUIRED")
                return None
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            cursor.execute(
                """UPDATE n42_users SET failed_attempts=0,locked_until=NULL,last_login_at=%s
                   WHERE id=%s""",
                (now, row[0]),
            )
            cursor.execute(
                """INSERT INTO n42_web_sessions
                   (id_hash,user_id,authz_version,csrf_hash,idle_expires_at,absolute_expires_at)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (_digest(token), row[0], row[4], _digest(csrf), now + IDLE, now + ABSOLUTE),
            )
            _audit(cursor, row[0], "login", "allowed", "user", str(row[0]))
            return token, csrf, {"id": str(row[0]), "username": username}


def resolve(token: str | None, *, touch: bool = True) -> dict | None:
    if not token or len(token) > 256:
        return None
    now = datetime.now(timezone.utc)
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT u.id,u.username,u.status,u.authz_version,s.authz_version,
                          s.csrf_hash,s.absolute_expires_at,s.created_at
                   FROM n42_web_sessions s JOIN n42_users u ON u.id=s.user_id
                   WHERE s.id_hash=%s AND s.revoked_at IS NULL
                     AND s.idle_expires_at>%s AND s.absolute_expires_at>%s
                   FOR UPDATE OF s""",
                (_digest(token), now, now),
            )
            row = cursor.fetchone()
            if row is None or row[2] != "active" or row[3] != row[4]:
                return None
            if touch:
                cursor.execute(
                    """UPDATE n42_web_sessions SET last_seen_at=%s,
                       idle_expires_at=LEAST(%s,absolute_expires_at) WHERE id_hash=%s""",
                    (now, now + IDLE, _digest(token)),
                )
            cursor.execute(
                "SELECT role FROM n42_user_roles WHERE user_id=%s AND correlation_scope='live' AND revoked_at IS NULL",
                (row[0],),
            )
            roles = [item[0] for item in cursor.fetchall()]
            permissions = frozenset().union(*(ROLES.get(role, frozenset()) for role in roles))
            return {
                "id": str(row[0]),
                "username": row[1],
                "roles": roles,
                "permissions": permissions,
                "csrf_hash": row[5],
                "absolute_expires_at": row[6],
                "authenticated_at": row[7],
            }


def has_permission(actor: dict, permission: str) -> bool:
    return permission in actor["permissions"]


def csrf_valid(actor: dict, supplied: str | None) -> bool:
    return bool(supplied and len(supplied) <= 256 and hmac.compare_digest(actor["csrf_hash"], _digest(supplied)))


def logout(token: str, actor: dict) -> None:
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            cursor.execute("UPDATE n42_web_sessions SET revoked_at=now() WHERE id_hash=%s", (_digest(token),))
            _audit(cursor, actor["id"], "logout", "allowed", "user", actor["id"])


class AdminAlreadyExistsError(ValueError):
    """An administrator is already assigned to another account."""


def _require_single_admin(cursor, roles, user_id=None):
    # Share the lock with role changes and disabling the last administrator.
    # Take the lock even for non-admin roles to serialize all provisioning paths.
    cursor.execute("SELECT pg_advisory_xact_lock(424242)")
    if "admin" not in roles:
        return
    cursor.execute("""SELECT user_id FROM n42_user_roles
           WHERE role='admin' AND revoked_at IS NULL""")
    if any(str(row[0]) != user_id for row in cursor.fetchall()):
        raise AdminAlreadyExistsError("an admin account already exists")


def create_user(
    username: str, display_name: str, password: str, roles: tuple[str, ...], *, dsn: str | None = None
) -> str:
    username = username.strip().lower()
    if len(username) < 3 or len(username) > 80 or not username.replace("-", "").replace("_", "").isalnum():
        raise ValueError("invalid username")
    if len(password) < 15 or len(password) > 1024:
        raise ValueError("password must contain 15 to 1024 characters")
    if not roles or any(role not in ROLES for role in roles):
        raise ValueError("invalid roles")
    with closing(psycopg2.connect(dsn or _dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            _require_single_admin(cursor, roles)
            cursor.execute(
                "INSERT INTO n42_users(username,display_name,password_hash) VALUES (%s,%s,%s) RETURNING id",
                (username, display_name, HASHER.hash(password)),
            )
            user_id = cursor.fetchone()[0]
            for role in set(roles):
                cursor.execute("INSERT INTO n42_user_roles(user_id,role) VALUES (%s,%s)", (user_id, role))
            _audit(cursor, None, "user.bootstrap", "allowed", "user", str(user_id))
            return str(user_id)


def provision_user(username: str, display_name: str, roles: tuple[str, ...], actor_id: str) -> tuple[str, str]:
    username = username.strip().lower()
    if len(username) < 3 or len(username) > 80 or not username.replace("-", "").replace("_", "").isalnum():
        raise ValueError("invalid username")
    if not roles or any(role not in ROLES for role in roles):
        raise ValueError("invalid roles")
    temporary = secrets.token_urlsafe(32)
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            _require_single_admin(cursor, roles)
            cursor.execute(
                """INSERT INTO n42_users(username,display_name,password_hash,must_change_password)
                   VALUES (%s,%s,%s,true) RETURNING id""",
                (username, display_name, HASHER.hash(temporary)),
            )
            user_id = str(cursor.fetchone()[0])
            for role in set(roles):
                cursor.execute(
                    "INSERT INTO n42_user_roles(user_id,role,granted_by) VALUES (%s,%s,%s)",
                    (user_id, role, actor_id),
                )
            _audit(cursor, actor_id, "user.create", "allowed", "user", user_id)
    return user_id, temporary


def activate_user(username: str, temporary: str, new_password: str) -> bool:
    if len(new_password) < 15 or len(new_password) > 1024:
        raise ValueError("password must contain 15 to 1024 characters")
    username = username.strip().lower()
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,password_hash,status,must_change_password,failed_attempts,locked_until
                   FROM n42_users WHERE username=%s FOR UPDATE""",
                (username,),
            )
            row = cursor.fetchone()
            try:
                valid = HASHER.verify(row[1] if row else _DUMMY_HASH, temporary)
            except VerificationError:
                valid = False
            now = datetime.now(timezone.utc)
            if not row or row[2] != "active" or not row[3] or (row[5] and row[5] > now) or not valid:
                if row and row[2] == "active":
                    cursor.execute(
                        """UPDATE n42_users SET failed_attempts=failed_attempts+1,
                           locked_until=CASE WHEN failed_attempts+1>=5 THEN %s ELSE locked_until END
                           WHERE id=%s""",
                        (now + timedelta(minutes=15), row[0]),
                    )
                _audit(cursor, row[0] if row else None, "user.activate", "denied")
                return False
            cursor.execute(
                """UPDATE n42_users SET password_hash=%s,must_change_password=false,
                   authz_version=authz_version+1,failed_attempts=0,locked_until=NULL WHERE id=%s""",
                (HASHER.hash(new_password), row[0]),
            )
            _audit(cursor, row[0], "user.activate", "allowed", "user", str(row[0]))
            return True


def change_password(actor: dict, old_password: str, new_password: str) -> bool:
    if len(new_password) < 15 or len(new_password) > 1024:
        raise ValueError("password must contain 15 to 1024 characters")
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT password_hash FROM n42_users WHERE id=%s AND status='active' FOR UPDATE", (actor["id"],)
            )
            row = cursor.fetchone()
            try:
                valid = bool(row and HASHER.verify(row[0], old_password))
            except VerificationError:
                valid = False
            if not valid:
                _audit(cursor, actor["id"], "password.change", "denied", "user", actor["id"])
                return False
            cursor.execute(
                "UPDATE n42_users SET password_hash=%s,authz_version=authz_version+1 WHERE id=%s",
                (HASHER.hash(new_password), actor["id"]),
            )
            cursor.execute(
                "UPDATE n42_web_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL", (actor["id"],)
            )
            _audit(cursor, actor["id"], "password.change", "allowed", "user", actor["id"])
            return True


def set_user_roles(user_id: str, roles: tuple[str, ...], actor_id: str) -> None:
    if not roles or any(role not in ROLES for role in roles):
        raise ValueError("invalid roles")
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            _require_single_admin(cursor, roles, user_id)
            cursor.execute("SELECT id FROM n42_users WHERE id=%s FOR UPDATE", (user_id,))
            if cursor.fetchone() is None:
                raise ValueError("user not found")
            cursor.execute(
                """SELECT count(*) FROM n42_user_roles r JOIN n42_users u ON u.id=r.user_id
                   WHERE r.user_id=%s AND r.role='admin' AND r.revoked_at IS NULL AND u.status='active'""",
                (user_id,),
            )
            was_admin = cursor.fetchone()[0] > 0
            if was_admin and "admin" not in roles:
                cursor.execute("""SELECT count(*) FROM n42_user_roles r JOIN n42_users u ON u.id=r.user_id
                       WHERE r.role='admin' AND r.revoked_at IS NULL AND u.status='active'""")
                if cursor.fetchone()[0] <= 1:
                    raise ValueError("cannot remove last admin")
            cursor.execute(
                "UPDATE n42_user_roles SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL", (user_id,)
            )
            for role in set(roles):
                cursor.execute(
                    "INSERT INTO n42_user_roles(user_id,role,granted_by) VALUES (%s,%s,%s)",
                    (user_id, role, actor_id),
                )
            cursor.execute("UPDATE n42_users SET authz_version=authz_version+1 WHERE id=%s", (user_id,))
            _audit(cursor, actor_id, "user.roles", "allowed", "user", user_id)


def list_users(*, dsn: str | None = None) -> list[dict]:
    with closing(psycopg2.connect(dsn or _dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT u.id,u.username,u.display_name,u.status,u.must_change_password,
                          u.created_at,u.last_login_at,
                          COALESCE(array_agg(r.role ORDER BY r.role) FILTER (WHERE r.role IS NOT NULL), '{}')
                   FROM n42_users u LEFT JOIN n42_user_roles r
                     ON r.user_id=u.id AND r.correlation_scope='live' AND r.revoked_at IS NULL
                   GROUP BY u.id ORDER BY u.username""",
                (),
            )
            return [
                {
                    "id": str(row[0]),
                    "username": row[1],
                    "display_name": row[2],
                    "status": row[3],
                    "must_change_password": row[4],
                    "created_at": row[5].isoformat(),
                    "last_login_at": row[6].isoformat() if row[6] else None,
                    "roles": list(row[7]),
                }
                for row in cursor.fetchall()
            ]


def disable_user(user_id: str, actor_id: str) -> None:
    if user_id == actor_id:
        raise ValueError("cannot disable self")
    with closing(psycopg2.connect(_dsn(), connect_timeout=3)) as connection:
        with connection, connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(424242)")
            cursor.execute(
                """SELECT count(*) FROM n42_user_roles r JOIN n42_users u ON u.id=r.user_id
                   WHERE r.user_id=%s AND r.role='admin' AND r.revoked_at IS NULL AND u.status='active'""",
                (user_id,),
            )
            was_admin = cursor.fetchone()[0] > 0
            if was_admin:
                cursor.execute("""SELECT count(*) FROM n42_user_roles r JOIN n42_users u ON u.id=r.user_id
                       WHERE r.role='admin' AND r.revoked_at IS NULL AND u.status='active'""")
                if cursor.fetchone()[0] <= 1:
                    raise ValueError("cannot disable last admin")
            cursor.execute(
                "UPDATE n42_users SET status='disabled',authz_version=authz_version+1 WHERE id=%s", (user_id,)
            )
            if cursor.rowcount != 1:
                raise ValueError("user not found")
            cursor.execute(
                "UPDATE n42_web_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL", (user_id,)
            )
            _audit(cursor, actor_id, "user.disable", "allowed", "user", user_id)
