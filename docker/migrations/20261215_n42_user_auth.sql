-- Local human accounts. Apply as database owner before N42_USER_AUTH_MODE=local.
CREATE TABLE IF NOT EXISTS n42_users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username TEXT NOT NULL UNIQUE CHECK (username = lower(username) AND length(username) BETWEEN 3 AND 80),
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    must_change_password BOOLEAN NOT NULL DEFAULT false,
    authz_version BIGINT NOT NULL DEFAULT 1,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS n42_user_roles (
    user_id UUID NOT NULL REFERENCES n42_users(id),
    role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'auditor', 'admin', 'guard_resolver')),
    correlation_scope TEXT NOT NULL DEFAULT 'live',
    granted_by UUID REFERENCES n42_users(id),
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (user_id, role, correlation_scope, granted_at)
);
CREATE UNIQUE INDEX IF NOT EXISTS n42_user_roles_active ON n42_user_roles(user_id, role, correlation_scope)
    WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS n42_web_sessions (
    id_hash CHAR(64) PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES n42_users(id),
    authz_version BIGINT NOT NULL,
    csrf_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    idle_expires_at TIMESTAMPTZ NOT NULL,
    absolute_expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS n42_web_sessions_user ON n42_web_sessions(user_id) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS n42_security_audit (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_user_id UUID,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    decision TEXT NOT NULL,
    reason TEXT,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The app role is intentionally unable to delete audit rows.
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n42_pipeline_app') THEN
        GRANT SELECT, INSERT, UPDATE ON n42_users, n42_user_roles, n42_web_sessions TO n42_pipeline_app;
        GRANT SELECT, INSERT ON n42_security_audit TO n42_pipeline_app;
        GRANT USAGE, SELECT ON SEQUENCE n42_security_audit_id_seq TO n42_pipeline_app;
        REVOKE UPDATE, DELETE ON n42_security_audit FROM n42_pipeline_app;
    END IF;
END $$;
