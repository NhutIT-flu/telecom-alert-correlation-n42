-- N42: direct bootstrap for a new PostgreSQL 16 / TimescaleDB volume.
-- Design-stage baseline: recreate existing lab databases to apply schema changes.
\i /opt/n42/migrations/20261201_n42_storage_v2_fresh.sql
\i /opt/n42/migrations/20261210_n42_38_activation_guard.sql

\i /opt/n42/migrations/20261210_n42_65_evidence_roles.sql

\i /opt/n42/default-rules.sql
