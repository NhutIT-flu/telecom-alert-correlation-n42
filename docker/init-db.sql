-- N42: direct bootstrap for a new PostgreSQL 16 / TimescaleDB volume.
-- Design-stage baseline: recreate existing lab databases to apply schema changes.
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;
SELECT 'CREATE DATABASE sonarqube'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'sonarqube')\gexec
\i /opt/n42/migrations/20261201_n42_storage_v2_fresh.sql
