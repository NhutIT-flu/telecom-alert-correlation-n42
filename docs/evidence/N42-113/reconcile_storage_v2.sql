-- =============================================================================
-- N42-113: SQL đối soát chỉ đọc (Read-only Reconciliation SQL) cho Storage v2
-- Mục đích: Chạy trước và sau khi nâng cấp migration trên bản sao DB lab để
--           đối soát phiên bản migration, tính liên tục lịch sử, bảng,
--           hypertable/chunk, chỉ mục, khóa locator/FK bắt buộc, số bản ghi
--           và quan hệ toàn vẹn dữ liệu.
-- Lưu ý bảo mật: Không xuất raw_payload, password_hash hay token ra kết quả.
-- =============================================================================

-- 1. Phiên bản PostgreSQL & Extensions
SELECT current_database() AS database_name, current_user AS checked_by, version() AS pg_version;
SELECT extname, extversion FROM pg_extension ORDER BY extname;

-- 2. Trạng thái bảng lịch sử phiên bản migration
SELECT CASE
         WHEN to_regclass('n42_meta.schema_migrations') IS NOT NULL THEN 'present'
         ELSE 'not_initialized'
       END AS migration_tracking_table;

-- Khi bảng n42_meta.schema_migrations đã tồn tại, tự động in danh sách phiên bản & kiểm tra tính liên tục 1..k:
SELECT 'SELECT sequence_no, version, execution_mode, left(checksum_sha256, 16) AS sha256_prefix, applied_by, execution_ms FROM n42_meta.schema_migrations ORDER BY sequence_no;'
WHERE to_regclass('n42_meta.schema_migrations') IS NOT NULL \gexec

SELECT 'SELECT count(*) AS recorded_count, COALESCE(min(sequence_no), 0) AS min_seq, COALESCE(max(sequence_no), 0) AS max_seq, (count(*) = 0 OR (min(sequence_no) = 1 AND max(sequence_no) = count(*))) AS contiguous_from_step1 FROM n42_meta.schema_migrations;'
WHERE to_regclass('n42_meta.schema_migrations') IS NOT NULL \gexec

-- 3. Danh sách bảng và view trong schema public
SELECT table_name
FROM information_schema.tables
WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
ORDER BY table_name;

SELECT table_name AS view_name
FROM information_schema.views
WHERE table_schema = 'public'
ORDER BY table_name;

-- 4. Kiểm tra Hypertable, Dimension phân vùng và số lượng Chunks của events
SELECT h.hypertable_schema,
       h.hypertable_name,
       h.compression_enabled,
       d.column_name AS partition_column,
       d.time_interval::text AS chunk_interval,
       (SELECT count(*)
        FROM timescaledb_information.chunks c
        WHERE c.hypertable_schema = h.hypertable_schema
          AND c.hypertable_name = h.hypertable_name) AS chunk_count
FROM timescaledb_information.hypertables h
LEFT JOIN timescaledb_information.dimensions d
  ON d.hypertable_schema = h.hypertable_schema
 AND d.hypertable_name = h.hypertable_name
 AND d.dimension_number = 1
WHERE h.hypertable_schema = 'public'
ORDER BY h.hypertable_name;

-- 5. Kiểm tra cột sinh effective_ts và các chỉ mục trên public.events
SELECT column_name, data_type, is_nullable, is_generated
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'events'
ORDER BY ordinal_position;

SELECT tablename, indexname
FROM pg_indexes
WHERE schemaname = 'public'
ORDER BY tablename, indexname;

-- 6. Kiểm tra khóa locator, 10 khóa ngoại (FK) bắt buộc, biểu thức CHECK cốt lõi và constraints chưa validate
SELECT rel.relname AS table_name,
       con.conname,
       con.contype::text,
       con.convalidated,
       con.condeferrable,
       con.condeferred
FROM pg_constraint con
JOIN pg_class rel ON rel.oid = con.conrelid
JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
WHERE nsp.nspname = 'public'
  AND con.contype IN ('p', 'u', 'f')
ORDER BY rel.relname, con.contype, con.conname;

SELECT rel.relname AS table_name,
       con.conname,
       con.convalidated,
       con.connoinherit,
       pg_get_constraintdef(con.oid) AS check_definition
FROM pg_constraint con
JOIN pg_class rel ON rel.oid = con.conrelid
JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
WHERE nsp.nspname = 'public'
  AND con.contype = 'c'
ORDER BY rel.relname, con.conname;

SELECT rel.relname AS table_name, con.conname, con.contype::text, con.convalidated
FROM pg_constraint con
JOIN pg_class rel ON rel.oid = con.conrelid
JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
WHERE nsp.nspname = 'public' AND NOT con.convalidated
ORDER BY rel.relname, con.conname;

-- 7. Kiểm đếm số bản ghi trên 9 bảng cốt lõi Storage v2
SELECT 'devices' AS table_name, count(*) AS row_count FROM public.devices
UNION ALL SELECT 'raw_syslogs', count(*) FROM public.raw_syslogs
UNION ALL SELECT 'events', count(*) FROM public.events
UNION ALL SELECT 'rules', count(*) FROM public.rules
UNION ALL SELECT 'rule_group_states', count(*) FROM public.rule_group_states
UNION ALL SELECT 'alerts', count(*) FROM public.alerts
UNION ALL SELECT 'alert_events', count(*) FROM public.alert_events
UNION ALL SELECT 'alert_state_history', count(*) FROM public.alert_state_history
UNION ALL SELECT 'pipeline_runtime_status', count(*) FROM public.pipeline_runtime_status
ORDER BY table_name;

-- Phân bố trạng thái parse_status của raw_syslogs
SELECT correlation_scope, parse_status, count(*) AS row_count
FROM public.raw_syslogs
GROUP BY correlation_scope, parse_status
ORDER BY correlation_scope, parse_status;

-- 8. Đối soát toàn vẹn quan hệ (Mọi cột *_violations kỳ vọng = 0)
SELECT
  (SELECT count(*)
   FROM public.events e
   LEFT JOIN public.raw_syslogs r
     ON r.raw_id = e.creator_raw_id
    AND r.event_id = e.id
    AND r.event_received_at = e.received_at
    AND r.correlation_scope = e.correlation_scope
    AND r.parse_status = e.normalization_status
   WHERE r.raw_id IS NULL) AS orphan_events_missing_creator,

  (SELECT count(*)
   FROM public.raw_syslogs r
   LEFT JOIN public.events e
     ON e.id = r.event_id
    AND e.received_at = r.event_received_at
    AND e.correlation_scope = r.correlation_scope
   WHERE r.parse_status IN ('success', 'partial', 'reused')
     AND e.id IS NULL) AS linked_raws_missing_event,

  (SELECT count(*)
   FROM public.raw_syslogs
   WHERE parse_status IN ('pending', 'failed')
     AND (event_id IS NOT NULL OR event_received_at IS NOT NULL)) AS unlinked_raws_with_locator,

  (SELECT count(*)
   FROM public.alert_events ae
   LEFT JOIN public.alerts a
     ON a.id = ae.alert_id
    AND a.correlation_scope = ae.correlation_scope
   WHERE a.id IS NULL) AS alert_events_missing_alert_or_scope,

  (SELECT count(*)
   FROM public.alert_events ae
   LEFT JOIN public.events e
     ON e.id = ae.event_id
    AND e.received_at = ae.event_received_at
    AND e.correlation_scope = ae.correlation_scope
   WHERE e.id IS NULL) AS alert_events_missing_event_or_scope,

  (SELECT count(*)
   FROM public.alerts a
   WHERE a.event_count <> (
     SELECT count(*) FROM public.alert_events ae WHERE ae.alert_id = a.id
   )) AS alert_event_count_mismatch,

  (SELECT count(*)
   FROM public.alert_evidence_counts v
   JOIN public.alerts a ON a.id = v.alert_id
   WHERE v.current_evidence_count <> (
     SELECT count(*) FROM public.alert_events ae WHERE ae.alert_id = a.id AND ae.evidence_active
   )) AS alert_evidence_view_mismatch;

-- 9. Digest MD5 định danh bất biến (không in dữ liệu nhạy cảm) để so khớp trước/sau
SELECT
  COALESCE((SELECT md5(string_agg(concat_ws('|', raw_id::text,
    to_char(received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
    ingest_source, correlation_scope::text, parse_status,
    COALESCE(event_id::text, 'NULL'),
    COALESCE(to_char(event_received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'), 'NULL'),
    md5(raw_payload)), E'\n' ORDER BY raw_id)) FROM public.raw_syslogs), 'empty') AS raw_syslogs_digest,

  COALESCE((SELECT md5(string_agg(concat_ws('|', id::text,
    to_char(received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
    creator_raw_id::text, correlation_scope::text, time_status,
    COALESCE(to_char(event_time AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'), 'NULL'),
    normalization_status, COALESCE(device_id::text, 'NULL'),
    COALESCE(hostname, 'NULL'), COALESCE(severity::text, 'NULL'), category,
    md5(COALESCE(message, ''))), E'\n' ORDER BY received_at, id)) FROM public.events), 'empty') AS events_digest,

  COALESCE((SELECT md5(string_agg(concat_ws('|', alert_id::text, event_id::text,
    to_char(event_received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
    correlation_scope::text, relation_type, evidence_active::text),
    E'\n' ORDER BY alert_id, event_received_at, event_id)) FROM public.alert_events), 'empty') AS alert_events_digest;
