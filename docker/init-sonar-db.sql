-- ============================================================
-- Bootstrap riêng cho SonarQube database
-- Không nằm trong migration nghiệp vụ N42-30 để rollback DDL nghiệp vụ
-- ============================================================
SELECT 'CREATE DATABASE sonarqube'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'sonarqube')\gexec;
