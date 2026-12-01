-- N42: direct bootstrap for a new PostgreSQL 16 / TimescaleDB volume.
-- Upgrade an existing database with docker/migrations/20261201_n42_storage_v2.sql.
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
SELECT 'CREATE DATABASE sonarqube'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'sonarqube')\gexec
\i /opt/n42/migrations/20261201_n42_storage_v2_fresh.sql
