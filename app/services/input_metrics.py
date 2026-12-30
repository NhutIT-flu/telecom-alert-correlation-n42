"""Read-only, scope-local snapshot of committed input state, not execution attempts.

Event IDs, physical locators and rule dispositions have different units. Bucket
lists are bounded; totals include omitted buckets. Results describe current DB
state, not a cumulative history of past DEFER decisions or released guards.
"""


def read_input_metrics(cursor, scope):
    cursor.execute("SET LOCAL statement_timeout='2s'")
    cursor.execute(
        """WITH source AS MATERIALIZED (
          SELECT id,received_at,correlation_status AS status,correlation_details AS details
          FROM events WHERE correlation_scope=%s AND normalization_status IN ('success','partial')
        ), inputs AS MATERIALIZED (
          SELECT *, CASE WHEN jsonb_typeof(details->'rule_dispositions')='array'
            THEN details->'rule_dispositions' ELSE '[]'::jsonb END AS dispositions FROM source
        ), disposition AS MATERIALIZED (
          SELECT DISTINCT id,received_at,d->>'rule_id' AS rule_id,
             COALESCE(d->>'kind','UNKNOWN') AS kind,COALESCE(d->>'reason_code','UNSPECIFIED') AS reason
          FROM inputs CROSS JOIN LATERAL jsonb_array_elements(dispositions) d
        ), disposition_counts AS MATERIALIZED (
          SELECT rule_id,kind,reason,count(*) AS locators,count(DISTINCT id) AS event_ids
          FROM disposition GROUP BY rule_id,kind,reason
        ), guards AS MATERIALIZED (
          SELECT DISTINCT id,received_at,g->>'rule_id' AS rule_id,
            COALESCE(g->>'scope_kind','unknown') AS scope_kind,
            COALESCE(g->>'reason_code','UNSPECIFIED') AS reason,
            g->>'device_id' AS device_id,g->>'interface_name' AS interface_name,g->>'source_ip' AS source_ip,
            g->>'component_id' AS component_id,g->>'sensor_id' AS sensor_id
          FROM inputs CROSS JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(details->'guards')='array' THEN details->'guards'
                 WHEN jsonb_typeof(details->'guard')='object' THEN jsonb_build_array(details->'guard')
                 ELSE '[]'::jsonb END) g
          WHERE g->>'kind'='BLOCKED_FOR_QUIET' AND g->>'released_at' IS NULL
        ), guard_counts AS MATERIALIZED (
          SELECT rule_id,scope_kind,reason,count(*) AS open
          FROM guards GROUP BY rule_id,scope_kind,reason
        )
        SELECT jsonb_build_object(
          'schema_version',1,'scope',%s,'observed_at',statement_timestamp(),
          'unique_event_ids',(SELECT count(DISTINCT id) FROM inputs),
          'locators',(SELECT jsonb_build_object('input',count(*),
            'processed',count(*) FILTER (WHERE status='processed'),
            'pending',count(*) FILTER (WHERE status='pending'),
            'failed',count(*) FILTER (WHERE status='failed'),
            'skipped',count(*) FILTER (WHERE status='skipped'),
            'oldest_pending_seconds',EXTRACT(EPOCH FROM statement_timestamp()-min(received_at)
              FILTER (WHERE status='pending'))) FROM inputs),
          'awaiting_evaluation_locators',(SELECT count(*) FROM inputs
             WHERE status='pending' AND jsonb_array_length(dispositions)=0),
          'no_candidate_locators',(SELECT count(*) FROM inputs
             WHERE details->'input_result'->>'reason_code'='NO_CANDIDATE_RULE'),
          'dispositions',jsonb_build_object(
            'total',(SELECT count(*) FROM disposition),
            'total_buckets',(SELECT count(*) FROM disposition_counts),
            'truncated',(SELECT count(*)>128 FROM disposition_counts),
            'buckets',COALESCE((SELECT jsonb_agg(jsonb_build_object(
              'rule_id',left(rule_id,128),'kind',left(kind,64),'reason_code',left(reason,256),
              'labels_truncated',COALESCE(length(rule_id)>128,false) OR length(kind)>64 OR length(reason)>256,
              'locators',locators,'event_ids',event_ids)) FROM (
                SELECT * FROM disposition_counts ORDER BY rule_id,kind,reason LIMIT 128) b),'[]'::jsonb)),
          'guards',jsonb_build_object(
            'open',(SELECT count(*) FROM guards),
            'affected_event_ids',(SELECT count(DISTINCT id) FROM guards),
            'affected_locators',(SELECT count(DISTINCT (id,received_at)) FROM guards),
            'group_guard_targets',(SELECT count(DISTINCT
                (rule_id,device_id,interface_name,component_id,sensor_id)) FROM guards
              WHERE scope_kind='group' AND device_id IS NOT NULL
                AND (interface_name IS NOT NULL OR (component_id IS NOT NULL AND sensor_id IS NOT NULL))),
            'total_buckets',(SELECT count(*) FROM guard_counts),
            'truncated',(SELECT count(*)>128 FROM guard_counts),
            'buckets',COALESCE((SELECT jsonb_agg(jsonb_build_object(
              'rule_id',left(rule_id,128),'scope_kind',left(scope_kind,64),'reason_code',left(reason,256),
              'labels_truncated',COALESCE(length(rule_id)>128,false) OR length(scope_kind)>64 OR length(reason)>256,
              'open',open)) FROM (
                SELECT * FROM guard_counts ORDER BY rule_id,scope_kind,reason LIMIT 128) b),'[]'::jsonb),
            'samples',COALESCE((SELECT jsonb_agg(jsonb_build_object(
               'event_id',id,'received_at',received_at,'rule_id',left(rule_id,128),
               'scope_kind',left(scope_kind,64),'reason_code',left(reason,256),
               'device_id',left(device_id,128),'interface_name',left(interface_name,256),
               'component_id',left(component_id,256),'sensor_id',left(sensor_id,256)))
               FROM (SELECT * FROM guards ORDER BY received_at,id,rule_id,scope_kind,reason,
                     device_id,interface_name,source_ip LIMIT 20) s),'[]'::jsonb)))""",
        (scope, scope),
    )
    return cursor.fetchone()[0]
