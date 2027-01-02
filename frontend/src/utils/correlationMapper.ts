import type {
  AlertStateHistoryItem,
  AlertSummaryView,
  CorrelationAlert,
  CorrelationAlertEvent,
  EvidenceLocatorRef,
  EvidenceLocatorView,
  LifecycleTag,
  LifecycleTransitionView,
  ResourceErrorInfo,
  TimestampPair,
} from '../types/correlation';

export const SIGNAL_LABELS: Record<string, string> = {
  active: 'Đang lỗi (Active)',
  recovered: 'Đã phục hồi (Recovered)',
};

export const WORKFLOW_LABELS: Record<string, string> = {
  new: 'Mới',
  acknowledged: 'Đã xác nhận (ACK)',
  closed: 'Đã đóng (CLOSED)',
};

export const REASON_LABELS: Record<string, string> = {
  THRESHOLD_REACHED: 'Đạt ngưỡng kích hoạt cảnh báo',
  LINK_FLAP_THRESHOLD: 'Đạt ngưỡng Link Flap',
  LINK_FLAP_EXTENDED: 'Ghi nhận thêm dao động cổng',
  LINK_FLAP_QUIET_PERIOD: 'Hết thời gian im lặng (Phục hồi)',
  RULE_TRIGGERED: 'Luật tương quan kích hoạt',
  RECOVERY_CONDITION_MET: 'Đạt điều kiện phục hồi',
  AUTO_RECOVERED: 'Tự động phục hồi',
  OPERATOR_ACK: 'Operator xác nhận (ACK)',
  OPERATOR_CLOSE: 'Operator đóng cảnh báo (CLOSE)',
  EVIDENCE_UPDATED: 'Cập nhật bằng chứng mới',
  EVIDENCE_INVALIDATED: 'Hủy hiệu lực bằng chứng',
  REOPENED: 'Mở lại cảnh báo',
};

const ACTIVATE_REASONS = new Set([
  'THRESHOLD_REACHED',
  'LINK_FLAP_THRESHOLD',
  'RULE_TRIGGERED',
  'REOPENED',
]);

const RECOVER_REASONS = new Set([
  'LINK_FLAP_QUIET_PERIOD',
  'RECOVERY_CONDITION_MET',
  'AUTO_RECOVERED',
]);

const OPERATOR_REASONS = new Set(['OPERATOR_ACK', 'OPERATOR_CLOSE']);

/**
 * Format an ISO timestamp into both local (`vi-VN`, UTC+7) and canonical UTC string.
 */
export function formatTimestampPair(iso?: string | null): TimestampPair {
  if (!iso) {
    return { raw: null, local: '—', utc: '—' };
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return { raw: iso, local: iso, utc: iso };
  }
  const local = date.toLocaleString('vi-VN', {
    hour12: false,
    timeZone: 'Asia/Ho_Chi_Minh',
  });
  const utc = date.toISOString().replace(/\.\d{3}Z$/, 'Z');
  return { raw: iso, local, utc };
}

export function formatGroupValues(
  groupValues: Record<string, unknown> | null,
  short: boolean = false
): string {
  if (!groupValues) return '—';
  if (short) {
    const priorityKeys = [
      'interface_name',
      'interface',
      'neighbor_ip',
      'bgp_peer',
      'peer_ip',
      'port',
      'vrf',
      'service',
    ];
    for (const key of priorityKeys) {
      if (groupValues[key] !== undefined && groupValues[key] !== null && groupValues[key] !== '') {
        return String(groupValues[key]);
      }
    }
    const entries = Object.entries(groupValues).filter(
      ([k]) => !/^(device_id|probe_id|tenant_id|id)$/i.test(k)
    );
    return entries.length ? entries.map(([, v]) => String(v)).join(' · ') : '—';
  }
  const entries = Object.entries(groupValues).filter(
    ([k]) => !/^(device_id|probe_id|tenant_id)$/i.test(k)
  );
  const list = entries.length ? entries : Object.entries(groupValues);
  if (!list.length) return '—';
  return list.map(([k, v]) => `${k}: ${String(v)}`).join(' · ');
}

export function mapAlertSummary(alert: CorrelationAlert): AlertSummaryView {
  const ruleVersion = String(alert.rule_version);
  return {
    id: alert.id,
    incidentName: alert.incident_name || alert.rule_key,
    ruleKey: alert.rule_key,
    ruleVersion,
    ruleLabel: `${alert.rule_key} · v${ruleVersion}`,
    targetLabel: formatGroupValues(alert.group_values, true),
    hostname: alert.hostname,
    severity: alert.severity ?? null,
    signalStatus: alert.signal_status,
    signalLabel: SIGNAL_LABELS[alert.signal_status] ?? alert.signal_status,
    workflowStatus: alert.workflow_status,
    workflowLabel: WORKFLOW_LABELS[alert.workflow_status] ?? alert.workflow_status,
    stateVersion: alert.state_version,
    firstSeen: formatTimestampPair(alert.first_seen),
    lastSeen: formatTimestampPair(alert.last_seen),
    eventCount: alert.event_count,
    summary: alert.summary ?? null,
    evidenceReviewRequired: Boolean(alert.evidence_review_required),
  };
}

export function mapEvidenceLocator(ev: CorrelationAlertEvent): EvidenceLocatorView {
  const eventReceivedAt = formatTimestampPair(ev.event_received_at);
  const effectiveAt = formatTimestampPair(ev.effective_ts ?? ev.event_time ?? ev.event_received_at);
  const isActive = ev.evidence_active !== false;
  return {
    eventId: ev.event_id,
    eventReceivedAt,
    effectiveAt,
    locatorKey: `${ev.event_id}@${eventReceivedAt.utc}`,
    relationType: ev.relation_type,
    isActive,
    matchedAt: formatTimestampPair(ev.matched_at),
    invalidatedAt: formatTimestampPair(ev.invalidated_at),
    invalidationReason: ev.invalidation_reason ?? null,
    statusLabel: isActive ? 'Còn hiệu lực' : 'Đã vô hiệu hóa',
  };
}

function normalizeLocatorRef(entry: unknown): EvidenceLocatorRef {
  if (typeof entry === 'string') {
    return { label: entry };
  }
  if (entry && typeof entry === 'object') {
    const record = entry as Record<string, unknown>;
    const eventId =
      typeof record.event_id === 'string'
        ? record.event_id
        : typeof record.id === 'string'
          ? record.id
          : undefined;
    const receivedRaw =
      typeof record.event_received_at === 'string'
        ? record.event_received_at
        : typeof record.received_at === 'string'
          ? record.received_at
          : undefined;
    const receivedUtc = receivedRaw ? formatTimestampPair(receivedRaw).utc : undefined;
    if (eventId) {
      return {
        label: receivedUtc ? `${eventId}@${receivedUtc}` : eventId,
        eventId,
        eventReceivedAt: receivedUtc,
      };
    }
    return { label: JSON.stringify(entry) };
  }
  return { label: String(entry) };
}

function resolveLifecycleTag(item: AlertStateHistoryItem): LifecycleTag {
  const reason = item.reason_code ?? '';
  if (OPERATOR_REASONS.has(reason)) {
    return 'OPERATOR';
  }
  const beforeSignal =
    item.before_state && typeof item.before_state.signal_status === 'string'
      ? item.before_state.signal_status
      : null;
  const afterSignal =
    item.after_state && typeof item.after_state.signal_status === 'string'
      ? item.after_state.signal_status
      : null;

  if (afterSignal === 'recovered' && beforeSignal !== 'recovered') {
    return 'RECOVER';
  }
  if (afterSignal === 'active' && beforeSignal !== 'active') {
    return 'ACTIVATE';
  }
  if (ACTIVATE_REASONS.has(reason)) {
    return 'ACTIVATE';
  }
  if (RECOVER_REASONS.has(reason)) {
    return 'RECOVER';
  }
  return 'UPDATE';
}

export function mapLifecycleTransition(item: AlertStateHistoryItem): LifecycleTransitionView {
  const reasonCode = item.reason_code ?? null;
  const changedLocators = Array.isArray(item.changed_event_locators)
    ? item.changed_event_locators.map(normalizeLocatorRef)
    : [];

  return {
    stateVersion: item.state_version,
    lifecycleTag: resolveLifecycleTag(item),
    reasonCode,
    reasonLabel: REASON_LABELS[reasonCode ?? ''] ?? reasonCode ?? 'Cập nhật trạng thái',
    effectiveAt: formatTimestampPair(item.effective_at),
    recordedAt: formatTimestampPair(item.recorded_at),
    sourceLabel: item.actor || item.decision_source || 'system',
    beforeState: item.before_state ?? null,
    afterState: item.after_state ?? null,
    changedLocators,
  };
}

interface AxiosLikeError {
  response?: {
    status?: number;
    data?: {
      detail?: { code?: string; message?: string } | string;
    };
  };
  code?: string;
  message?: string;
}

/**
 * Normalize REST API errors into user-facing Vietnamese descriptions per `fe-rest-contract.md`.
 */
export function classifyRestError(err: unknown, resourceLabel: string = 'dữ liệu'): ResourceErrorInfo {
  const axiosErr = (err ?? {}) as AxiosLikeError;
  const status = axiosErr.response?.status ?? null;
  const detail = axiosErr.response?.data?.detail;
  const detailCode =
    detail && typeof detail === 'object' && typeof detail.code === 'string' ? detail.code : null;

  if (status === 401) {
    return {
      httpStatus: 401,
      errorCode: detailCode ?? 'LOGIN_REQUIRED',
      errorMessage: `Phiên đăng nhập hết hạn hoặc thiếu quyền đọc ${resourceLabel} (401).`,
    };
  }
  if (status === 403) {
    return {
      httpStatus: 403,
      errorCode: detailCode ?? 'FORBIDDEN',
      errorMessage: `Không có quyền truy cập ${resourceLabel} (403).`,
    };
  }
  if (status === 404) {
    return {
      httpStatus: 404,
      errorCode: detailCode ?? 'NOT_FOUND',
      errorMessage: `Không tìm thấy ${resourceLabel} (404).`,
    };
  }
  if (status === 422) {
    return {
      httpStatus: 422,
      errorCode: detailCode ?? 'INVALID_PARAMETER',
      errorMessage: `Tham số lọc hoặc phân trang ${resourceLabel} không hợp lệ (422).`,
    };
  }
  if (status === 503) {
    return {
      httpStatus: 503,
      errorCode: detailCode ?? 'STORE_UNAVAILABLE',
      errorMessage: `Kho ${resourceLabel} tạm thời không khả dụng (503). Vui lòng thử lại.`,
    };
  }
  if (axiosErr.code === 'ECONNABORTED' || (axiosErr.message ?? '').toLowerCase().includes('timeout')) {
    return {
      httpStatus: status,
      errorCode: 'TIMEOUT',
      errorMessage: `Hết thời gian chờ khi tải ${resourceLabel}. Vui lòng thử lại.`,
    };
  }
  return {
    httpStatus: status,
    errorCode: detailCode ?? 'NETWORK_ERROR',
    errorMessage:
      status !== null
        ? `Không thể tải ${resourceLabel} (HTTP ${status}).`
        : err instanceof Error && err.message
          ? err.message
          : `Lỗi kết nối khi tải ${resourceLabel}.`,
  };
}
