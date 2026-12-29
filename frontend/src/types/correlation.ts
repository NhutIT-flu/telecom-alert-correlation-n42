export type AlertSignalStatus = 'active' | 'recovered';
export type AlertWorkflowStatus = 'new' | 'acknowledged' | 'closed';

export interface CorrelationAlert {
  id: string;
  incident_name: string;
  rule_key: string;
  rule_version: string | number;
  group_values: Record<string, unknown> | null;
  hostname: string;
  severity: number | null;
  signal_status: AlertSignalStatus;
  workflow_status: AlertWorkflowStatus;
  state_version: number;
  first_seen: string;
  last_seen: string;
  event_count: number;
  summary: string | null;
  evidence_review_required: boolean;
  created_at: string;
  updated_at: string;
}

export interface CursorPage<T> {
  items: T[];
  has_more: boolean;
  next_cursor: string | null;
}

export interface CorrelationAlertEvent {
  event_id: string;
  event_received_at: string;
  relation_type: string;
  evidence_active: boolean;
  matched_at: string | null;
  invalidated_at: string | null;
  invalidation_reason: string | null;
  event_time: string | null;
  effective_ts: string;
  time_status: string | null;
  source_ip: string | null;
  hostname: string;
  vendor: string;
  facility: number | null;
  severity: number | null;
  program: string | null;
  mnemonic: string | null;
  category: string | null;
  message: string | null;
  attributes: Record<string, unknown> | null;
  normalization_status: string | null;
}

export interface AlertStateHistoryItem {
  state_version: number;
  effective_at: string;
  recorded_at: string;
  actor: string | null;
  decision_source: string | null;
  reason_code: string | null;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  changed_event_locators: unknown[] | null;
}

export interface RuleSummary {
  rule_key: string;
  name?: string;
  description?: string;
  enabled?: boolean;
  latest_version?: string | number;
}

export interface RuleRevision {
  id?: string;
  rule_key: string;
  version: string | number;
  definition?: {
    window_seconds?: number;
    quiet_period_seconds?: number;
    recovery?: {
      quiet_period_seconds?: number;
      timeout_seconds?: number;
      strategy?: string;
    };
    recovery_seconds?: number;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export interface PipelineHealthSnapshot {
  state: 'running' | 'degraded' | 'disabled' | string;
  raw_committed?: number;
  device_registry?: {
    status?: string;
    active_devices?: number;
    disabled_devices?: number;
    active_udp_ips?: number;
    total_devices?: number;
    allowed_udp_ips?: number;
    [key: string]: unknown;
  };
  udp_receiver?: {
    accepted_packets?: number;
    rejected_packets?: number;
    [key: string]: unknown;
  };
  raw_writer?: {
    committed_raws?: number;
    raw_committed?: number;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export type DeviceChannel = 'udp' | 'api' | 'file';
export type DeviceStatus = 'active' | 'disabled';

export interface DeviceTimePolicy {
  timezone_name?: string;
  clock_verified?: boolean;
  reference_year?: number | null;
  verified_until?: string | null;
}

export interface DeviceRecord {
  device_id: string;
  hostname: string;
  status: DeviceStatus;
  vendor: string;
  description: string | null;
  allowed_ips: string[];
  channels: DeviceChannel[];
  token_prefix: string | null;
  time_policy: DeviceTimePolicy;
  interface_layer?: string | null;
  created_at: string;
  updated_at: string | null;
}

export interface DeviceCreatedRecord extends DeviceRecord {
  device_token: string;
}

export interface TokenRotatedRecord {
  device_id: string;
  hostname: string;
  token_prefix: string;
  device_token: string;
}

export interface DeviceCreatePayload {
  hostname: string;
  vendor: string;
  description?: string;
  allowed_ips: string[];
  channels: DeviceChannel[];
  timezone_name?: string;
  clock_verified?: boolean;
}

export interface DeviceUpdatePayload {
  status?: DeviceStatus;
  vendor?: string;
  description?: string;
  allowed_ips?: string[];
  channels?: DeviceChannel[];
  timezone_name?: string;
  clock_verified?: boolean;
}
