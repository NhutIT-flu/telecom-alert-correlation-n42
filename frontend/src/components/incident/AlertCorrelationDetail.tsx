import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowUpDown,
  CheckCircle2,
  Clock,
  Eye,
  History,
  ListTree,
  Loader2,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from 'lucide-react';
import type { AlertEvent } from '../../types/alert';
import type {
  AlertStateHistoryItem,
  CorrelationAlert,
  CorrelationAlertEvent,
  RuleRevision,
} from '../../types/correlation';
import { correlationAlertService } from '../../services';
import {
  classifyApiError,
  isRequestCanceled,
  type ClassifiedApiError,
} from '../../services/api';
import { useAuth } from '../../context/useAuth';
import { AlertDetailDrawer, ApiErrorBanner, DataSourceBadge, SeverityBadge } from '../common';

interface AlertCorrelationDetailProps {
  alert: CorrelationAlert;
  onBack: () => void;
  onAlertUpdated: (updated: CorrelationAlert) => void;
}

type DetailTab = 'timeline' | 'events' | 'history';
type TimelineFilter = 'all' | 'updates' | 'events';

const SIGNAL_LABEL: Record<string, string> = {
  active: 'Đang lỗi (Active)',
  recovered: 'Đã phục hồi (Recovered)',
};

const WORKFLOW_LABEL: Record<string, string> = {
  new: 'Mới',
  acknowledged: 'Đã xác nhận (ACK)',
  closed: 'Đã đóng (CLOSED)',
};

const REASON_LABEL: Record<string, string> = {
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

function fmtTime(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('vi-VN', { hour12: false });
}

function fmtDuration(ms: number): string {
  const totalSec = Math.max(0, Math.ceil(ms / 1000));
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return m > 0 ? `${m}m ${String(s).padStart(2, '0')}s` : `${s}s`;
}

function fmtGroupValues(groupValues: Record<string, unknown> | null): string {
  if (!groupValues) return '—';
  const entries = Object.entries(groupValues).filter(
    ([k]) => !/^(device_id|probe_id|tenant_id)$/i.test(k)
  );
  const list = entries.length ? entries : Object.entries(groupValues);
  if (!list.length) return '—';
  return list.map(([k, v]) => `${k}: ${String(v)}`).join(' · ');
}

function mapCorrelationEventToAlertEvent(ev: CorrelationAlertEvent): AlertEvent {
  return {
    id: ev.event_id,
    received_at: ev.event_received_at,
    event_timestamp: ev.event_time ?? ev.effective_ts,
    source_ip: ev.source_ip ?? '',
    hostname: ev.hostname,
    facility: ev.facility ?? -1,
    severity: ev.severity ?? -1,
    program: ev.program ?? '',
    mnemonic: ev.mnemonic ?? null,
    message: ev.message ?? '',
    raw_payload: '',
    vendor: ev.vendor,
    category: ev.category ?? 'UNCATEGORIZED',
    parse_status: ev.normalization_status ?? undefined,
  };
}

export const AlertCorrelationDetail: React.FC<AlertCorrelationDetailProps> = ({
  alert,
  onBack,
  onAlertUpdated,
}) => {
  const { mode: authMode, hasRole } = useAuth();
  const canManageAlerts = authMode !== 'local' || hasRole('admin') || hasRole('operator');

  const [activeTab, setActiveTab] = useState<DetailTab>('timeline');
  const [timelineFilter, setTimelineFilter] = useState<TimelineFilter>('all');
  const [timelineAsc, setTimelineAsc] = useState<boolean>(true);

  const [events, setEvents] = useState<CorrelationAlertEvent[]>([]);
  const [eventsNextCursor, setEventsNextCursor] = useState<string | null>(null);
  const [eventsHasMore, setEventsHasMore] = useState<boolean>(false);

  const [history, setHistory] = useState<AlertStateHistoryItem[]>([]);
  const [ruleRevision, setRuleRevision] = useState<RuleRevision | null>(null);

  const [loading, setLoading] = useState<boolean>(true);
  const [loadingMoreEvents, setLoadingMoreEvents] = useState<boolean>(false);
  const [error, setError] = useState<ClassifiedApiError | null>(null);

  const [operatorToken, setOperatorToken] = useState<string>('');
  const [actionLoading, setActionLoading] = useState<'ack' | 'close' | null>(null);
  const [actionFeedback, setActionFeedback] = useState<{
    type: 'success' | 'error';
    text: string;
  } | null>(null);

  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [drawerEvent, setDrawerEvent] = useState<AlertEvent | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);
  const detailRequestSeqRef = useRef<number>(0);
  const isMountedRef = useRef<boolean>(true);
  const activeAlertIdRef = useRef<string>(alert.id);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      detailAbortRef.current?.abort();
      detailAbortRef.current = null;
    };
  }, []);

  useEffect(() => {
    activeAlertIdRef.current = alert.id;
  }, [alert.id]);

  const loadDetailData = useCallback(
    async () => {
      detailAbortRef.current?.abort();
      const controller = new AbortController();
      detailAbortRef.current = controller;
      const reqSeq = ++detailRequestSeqRef.current;
      const targetAlertId = alert.id;
      const isStale = () =>
        !isMountedRef.current ||
        controller.signal.aborted ||
        reqSeq !== detailRequestSeqRef.current ||
        activeAlertIdRef.current !== targetAlertId;

      setLoading(true);
      setError(null);
      try {
        const [freshAlert, eventsRes, historyRes, revRes] = await Promise.allSettled([
          correlationAlertService.getAlert(targetAlertId, controller.signal),
          correlationAlertService.getAlertEvents(targetAlertId, {
            limit: 50,
            signal: controller.signal,
          }),
          correlationAlertService.getAlertHistory(targetAlertId, {
            limit: 50,
            signal: controller.signal,
          }),
          correlationAlertService.getRuleRevision(
            alert.rule_key,
            alert.rule_version,
            controller.signal
          ),
        ]);

        if (isStale()) return;

        if (freshAlert.status === 'fulfilled') {
          onAlertUpdated(freshAlert.value);
        }
        if (eventsRes.status === 'fulfilled') {
          setEvents(eventsRes.value.items ?? []);
          setEventsNextCursor(eventsRes.value.next_cursor ?? null);
          setEventsHasMore(Boolean(eventsRes.value.has_more));
        } else {
          setEvents([]);
          setEventsNextCursor(null);
          setEventsHasMore(false);
        }
        if (historyRes.status === 'fulfilled') {
          setHistory(historyRes.value.items ?? []);
        } else {
          setHistory([]);
        }
        if (revRes.status === 'fulfilled') {
          setRuleRevision(revRes.value);
        } else {
          setRuleRevision(null);
        }

        const rejectedErrors: ClassifiedApiError[] = [];
        for (const res of [eventsRes, historyRes, freshAlert, revRes]) {
          if (res.status === 'rejected') {
            const classified = classifyApiError(res.reason);
            if (classified.kind !== 'canceled') {
              rejectedErrors.push(classified);
            }
          }
        }
        if (rejectedErrors.length > 0) {
          const authErr = rejectedErrors.find(
            (e) => e.kind === 'unauthorized' || e.kind === 'forbidden'
          );
          setError(authErr ?? rejectedErrors[0]);
        }
      } finally {
        if (!isStale()) {
          setLoading(false);
          if (detailAbortRef.current === controller) {
            detailAbortRef.current = null;
          }
        }
      }
    },
    [alert.id, alert.rule_key, alert.rule_version, onAlertUpdated]
  );

  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (isMountedRef.current) {
        void loadDetailData();
      }
    }, 0);
    return () => {
      window.clearTimeout(timer);
      detailAbortRef.current?.abort();
    };
  }, [loadDetailData]);

  useEffect(() => {
    if (alert.signal_status !== 'active') return;
    const timer = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [alert.signal_status]);

  const handleLoadMoreEvents = async () => {
    if (!eventsHasMore || !eventsNextCursor || loadingMoreEvents) return;
    setLoadingMoreEvents(true);
    try {
      const res = await correlationAlertService.getAlertEvents(alert.id, {
        limit: 50,
        cursor: eventsNextCursor,
      });
      setEvents((prev) => [...prev, ...(res.items ?? [])]);
      setEventsNextCursor(res.next_cursor ?? null);
      setEventsHasMore(Boolean(res.has_more));
    } catch (err) {
      if (isRequestCanceled(err)) return;
      setActionFeedback({
        type: 'error',
        text: classifyApiError(err).message,
      });
    } finally {
      setLoadingMoreEvents(false);
    }
  };

  const handleOperatorAction = async (action: 'ack' | 'close') => {
    if (!canManageAlerts) {
      setActionFeedback({
        type: 'error',
        text: 'Tài khoản hiện tại chỉ có quyền xem (không có quyền ACK / CLOSE cảnh báo).',
      });
      return;
    }
    setActionLoading(action);
    setActionFeedback(null);
    try {
      const updated =
        action === 'ack'
          ? await correlationAlertService.ackAlert(alert.id, alert.state_version, operatorToken)
          : await correlationAlertService.closeAlert(alert.id, alert.state_version, operatorToken);
      onAlertUpdated(updated);
      setActionFeedback({
        type: 'success',
        text:
          action === 'ack'
            ? 'Đã xác nhận (ACK) cảnh báo thành công.'
            : 'Đã đóng (CLOSE) cảnh báo thành công.',
      });
      await loadDetailData();
    } catch (err: unknown) {
      setActionFeedback({ type: 'error', text: classifyApiError(err).message });
    } finally {
      setActionLoading(null);
    }
  };

  const quietPeriodSeconds = useMemo(() => {
    const def = ruleRevision?.definition;
    if (!def) return null;
    return (
      def.recovery?.quiet_period_seconds ??
      def.quiet_period_seconds ??
      def.recovery_seconds ??
      def.recovery?.timeout_seconds ??
      null
    );
  }, [ruleRevision]);

  const recoveryBanner = useMemo(() => {
    if (alert.signal_status === 'recovered') {
      return {
        tone: 'recovered' as const,
        title: 'Cảnh báo đã tự động phục hồi theo điều kiện Rule',
        desc: `Cập nhật cuối lúc ${fmtTime(alert.last_seen)}.`,
        remainingMs: 0,
        progressPct: 100,
      };
    }
    if (!quietPeriodSeconds || quietPeriodSeconds <= 0) {
      return null;
    }
    const lastSeenMs = new Date(alert.last_seen).getTime();
    if (Number.isNaN(lastSeenMs)) return null;
    const totalMs = quietPeriodSeconds * 1000;
    const deadlineMs = lastSeenMs + totalMs;
    const remainingMs = Math.max(0, deadlineMs - nowMs);
    const elapsedMs = Math.min(totalMs, Math.max(0, nowMs - lastSeenMs));
    const progressPct = Math.round((elapsedMs / totalMs) * 100);
    return {
      tone: 'waiting' as const,
      title:
        remainingMs > 0
          ? `Đang chờ hết khoảng im lặng (${quietPeriodSeconds}s) để phục hồi`
          : 'Đã hết khoảng im lặng — chờ worker đánh giá phục hồi',
      desc: `Mốc cuối: ${fmtTime(alert.last_seen)} · Dự kiến phục hồi: ${fmtTime(
        new Date(deadlineMs).toISOString()
      )}`,
      remainingMs,
      progressPct,
    };
  }, [alert.last_seen, alert.signal_status, nowMs, quietPeriodSeconds]);

  const timelineItems = useMemo(() => {
    type Entry =
      | { kind: 'update'; ts: number; key: string; data: AlertStateHistoryItem }
      | { kind: 'event'; ts: number; key: string; data: CorrelationAlertEvent };

    const list: Entry[] = [];
    if (timelineFilter !== 'events') {
      for (const h of history) {
        const ts = new Date(h.effective_at || h.recorded_at).getTime() || 0;
        list.push({ kind: 'update', ts, key: `hist-${h.state_version}`, data: h });
      }
    }
    if (timelineFilter !== 'updates') {
      for (const ev of events) {
        const ts = new Date(ev.effective_ts || ev.event_received_at).getTime() || 0;
        list.push({
          kind: 'event',
          ts,
          key: `ev-${ev.event_id}-${ev.event_received_at}`,
          data: ev,
        });
      }
    }
    list.sort((a, b) => (timelineAsc ? a.ts - b.ts : b.ts - a.ts));
    return list;
  }, [events, history, timelineAsc, timelineFilter]);

  return (
    <div className="space-y-5">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          onClick={onBack}
          className="inline-flex items-center space-x-2 px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-200 border border-white/10 text-xs font-medium transition"
        >
          <ArrowLeft className="w-4 h-4" />
          <span>Quay lại danh sách cảnh báo</span>
        </button>

        <button
          type="button"
          onClick={() => loadDetailData()}
          disabled={loading}
          className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-200 border border-white/10 text-xs transition"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          <span>Tải lại chi tiết</span>
        </button>
      </div>

      {/* Main Detail Card */}
      <div className="rounded-xl bg-[#141619] border border-white/10 p-6 space-y-5">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`px-2.5 py-0.5 rounded-full text-xs font-semibold border ${
                alert.signal_status === 'active'
                  ? 'bg-rose-500/20 text-rose-300 border-rose-500/30'
                  : 'bg-emerald-500/20 text-emerald-300 border-emerald-500/30'
              }`}
            >
              {SIGNAL_LABEL[alert.signal_status] ?? alert.signal_status}
            </span>
            <span
              className={`px-2.5 py-0.5 rounded-full text-xs font-semibold border ${
                alert.workflow_status === 'closed'
                  ? 'bg-slate-700/60 text-slate-300 border-slate-600'
                  : alert.workflow_status === 'acknowledged'
                    ? 'bg-cyan-500/20 text-cyan-300 border-cyan-500/30'
                    : 'bg-amber-500/20 text-amber-300 border-amber-500/30'
              }`}
            >
              {WORKFLOW_LABEL[alert.workflow_status] ?? alert.workflow_status}
            </span>
            <span className="px-2.5 py-0.5 rounded-full text-xs font-mono bg-zinc-900 text-slate-300 border border-white/10">
              {alert.rule_key} · v{alert.rule_version}
            </span>
            <span className="px-2.5 py-0.5 rounded-full text-xs font-mono bg-zinc-900 text-slate-400 border border-white/10">
              state_v{alert.state_version}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <DataSourceBadge mode="api" />
            <h3 className="text-lg font-bold text-white">{alert.incident_name || alert.rule_key}</h3>
          </div>
          <p className="text-xs font-mono text-slate-400">ID: {alert.id}</p>
        </div>

        {/* Metrics Grid */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/10">
            <span className="text-[11px] text-slate-400">Thiết bị</span>
            <div className="text-sm font-mono font-semibold text-white mt-0.5">
              {alert.hostname}
            </div>
          </div>
          <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/10">
            <span className="text-[11px] text-slate-400">Đối tượng / Cổng</span>
            <div className="text-sm font-mono text-cyan-300 mt-0.5 break-all">
              {fmtGroupValues(alert.group_values)}
            </div>
          </div>
          <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/10">
            <span className="text-[11px] text-slate-400">Xuất hiện đầu → cuối</span>
            <div className="text-xs font-mono text-slate-200 mt-0.5">
              {fmtTime(alert.first_seen)} → {fmtTime(alert.last_seen)}
            </div>
          </div>
          <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/10">
            <span className="text-[11px] text-slate-400">Tổng số Sự kiện</span>
            <div className="text-sm font-mono font-bold text-amber-300 mt-0.5">
              {alert.event_count}
            </div>
          </div>
        </div>

        {alert.summary && (
          <div className="p-3 rounded-lg bg-zinc-900/50 border border-white/10 text-xs text-slate-300">
            <span className="text-[11px] uppercase tracking-wider text-slate-400 block mb-1">
              Tóm tắt sự cố
            </span>
            {alert.summary}
          </div>
        )}

        {/* Recovery Banner */}
        {recoveryBanner && (
          <div
            className={`p-4 rounded-xl border space-y-2 ${
              recoveryBanner.tone === 'recovered'
                ? 'bg-emerald-950/30 border-emerald-500/30 text-emerald-200'
                : 'bg-amber-950/20 border-amber-500/30 text-amber-200'
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="text-[11px] font-semibold uppercase tracking-wider opacity-80">
                  Điều kiện kết thúc theo Rule
                </div>
                <div className="text-sm font-semibold">{recoveryBanner.title}</div>
                <div className="text-xs opacity-80 mt-0.5">{recoveryBanner.desc}</div>
              </div>
              {recoveryBanner.tone === 'waiting' && (
                <div className="text-right font-mono">
                  <div className="text-lg font-bold">{fmtDuration(recoveryBanner.remainingMs)}</div>
                  <div className="text-[11px] opacity-80">còn lại</div>
                </div>
              )}
            </div>
            <div className="w-full h-1.5 rounded-full bg-black/40 overflow-hidden">
              <div
                className={`h-full transition-all ${
                  recoveryBanner.tone === 'recovered' ? 'bg-emerald-400' : 'bg-amber-400'
                }`}
                style={{ width: `${recoveryBanner.progressPct}%` }}
              />
            </div>
          </div>
        )}

        {/* Operator Actions */}
        <div className="p-4 rounded-xl bg-zinc-900/70 border border-white/10 flex flex-col md:flex-row md:items-center justify-between gap-3">
          <div className="flex-1">
            {authMode === 'local' ? (
              <p className="text-xs text-slate-400">
                {canManageAlerts ? (
                  <>
                    Bạn đang sử dụng phiên đăng nhập có quyền{' '}
                    <code className="text-cyan-300">ACK / CLOSE</code> cảnh báo.
                  </>
                ) : (
                  <>
                    Tài khoản hiện tại chỉ có quyền xem. Thao tác{' '}
                    <code className="text-slate-300">ACK / CLOSE</code> yêu cầu vai trò{' '}
                    <code className="text-slate-300">operator</code> hoặc{' '}
                    <code className="text-slate-300">admin</code>.
                  </>
                )}
              </p>
            ) : (
              <>
                <label className="block text-[11px] text-slate-400 mb-1">
                  Operator Token (<code className="text-slate-300">X-Lab-Operator-Token</code> — để
                  trống nếu dùng phiên đăng nhập)
                </label>
                <input
                  type="password"
                  value={operatorToken}
                  onChange={(e) => setOperatorToken(e.target.value)}
                  placeholder="Nhập operator token để ACK / CLOSE..."
                  autoComplete="off"
                  className="w-full md:max-w-sm bg-[#0b0d11] border border-white/15 rounded-lg px-3 py-1.5 text-xs font-mono text-slate-200 focus:outline-none focus:border-cyan-500"
                />
              </>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={
                !canManageAlerts ||
                actionLoading !== null ||
                alert.workflow_status === 'acknowledged' ||
                alert.workflow_status === 'closed'
              }
              title={
                !canManageAlerts
                  ? 'Tài khoản không có quyền ACK cảnh báo'
                  : undefined
              }
              onClick={() => handleOperatorAction('ack')}
              className="inline-flex items-center space-x-1.5 px-3.5 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-45 disabled:cursor-not-allowed text-white text-xs font-semibold transition"
            >
              {actionLoading === 'ack' ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <CheckCircle2 className="w-3.5 h-3.5" />
              )}
              <span>ACK cảnh báo</span>
            </button>
            <button
              type="button"
              disabled={
                !canManageAlerts ||
                actionLoading !== null ||
                alert.workflow_status === 'closed'
              }
              title={
                !canManageAlerts
                  ? 'Tài khoản không có quyền CLOSE cảnh báo'
                  : undefined
              }
              onClick={() => handleOperatorAction('close')}
              className="inline-flex items-center space-x-1.5 px-3.5 py-2 rounded-lg bg-slate-700 hover:bg-slate-600 disabled:opacity-45 disabled:cursor-not-allowed text-white text-xs font-semibold transition"
            >
              {actionLoading === 'close' ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <XCircle className="w-3.5 h-3.5" />
              )}
              <span>CLOSE cảnh báo</span>
            </button>
          </div>
        </div>

        {actionFeedback && (
          <div
            className={`p-3 rounded-lg text-xs border ${
              actionFeedback.type === 'success'
                ? 'bg-emerald-500/15 border-emerald-500/30 text-emerald-300'
                : 'bg-rose-500/15 border-rose-500/30 text-rose-300'
            }`}
          >
            {actionFeedback.text}
          </div>
        )}

        {error && (
          <ApiErrorBanner
            kind={error.kind}
            status={error.status}
            message={error.message}
            onRetry={() => void loadDetailData()}
          />
        )}

        {/* Sub-tabs */}
        <div className="flex flex-wrap gap-2 border-b border-white/10 pb-2">
          <button
            type="button"
            onClick={() => setActiveTab('timeline')}
            className={`inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
              activeTab === 'timeline'
                ? 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/30'
                : 'text-slate-400 hover:text-white'
            }`}
          >
            <Clock className="w-3.5 h-3.5" />
            <span>Timeline cảnh báo ({events.length + history.length})</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('events')}
            className={`inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
              activeTab === 'events'
                ? 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/30'
                : 'text-slate-400 hover:text-white'
            }`}
          >
            <ListTree className="w-3.5 h-3.5" />
            <span>Sự kiện thuộc Alert ({events.length})</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('history')}
            className={`inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
              activeTab === 'history'
                ? 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/30'
                : 'text-slate-400 hover:text-white'
            }`}
          >
            <History className="w-3.5 h-3.5" />
            <span>Lịch sử trạng thái ({history.length})</span>
          </button>
        </div>

        {/* Tab 1: Timeline */}
        {activeTab === 'timeline' && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1 bg-zinc-900 p-1 rounded-lg border border-white/10 text-xs">
                {(['all', 'updates', 'events'] as const).map((f) => (
                  <button
                    key={f}
                    type="button"
                    onClick={() => setTimelineFilter(f)}
                    className={`px-2.5 py-1 rounded transition ${
                      timelineFilter === f
                        ? 'bg-cyan-600 text-white'
                        : 'text-slate-400 hover:text-white'
                    }`}
                  >
                    {f === 'all' ? 'Tất cả' : f === 'updates' ? 'Cập nhật Alert' : 'Sự kiện'}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => setTimelineAsc((prev) => !prev)}
                className="inline-flex items-center space-x-1 px-2.5 py-1 rounded-lg bg-zinc-900 border border-white/10 text-xs font-mono text-slate-300 hover:text-white"
              >
                <ArrowUpDown className="w-3.5 h-3.5" />
                <span>{timelineAsc ? 'Cũ → Mới' : 'Mới → Cũ'}</span>
              </button>
            </div>

            {timelineItems.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500">
                {loading ? 'Đang tải timeline...' : 'Chưa có mục timeline nào.'}
              </div>
            ) : (
              <div className="space-y-2.5">
                {timelineItems.map((entry) =>
                  entry.kind === 'update' ? (
                    <div
                      key={entry.key}
                      className="p-3 rounded-lg bg-indigo-950/20 border border-indigo-500/25 flex items-start justify-between gap-3"
                    >
                      <div className="space-y-1">
                        <div className="flex items-center gap-2 text-xs">
                          <span className="px-2 py-0.5 rounded bg-indigo-500/20 text-indigo-300 font-mono text-[11px]">
                            v{entry.data.state_version}
                          </span>
                          <span className="font-semibold text-white">
                            {REASON_LABEL[entry.data.reason_code ?? ''] ??
                              entry.data.reason_code ??
                              'Cập nhật trạng thái'}
                          </span>
                        </div>
                        <div className="text-[11px] text-slate-400">
                          Tác nhân: {entry.data.actor || entry.data.decision_source || 'system'}
                        </div>
                      </div>
                      <span className="text-[11px] font-mono text-slate-400 shrink-0">
                        {fmtTime(entry.data.effective_at || entry.data.recorded_at)}
                      </span>
                    </div>
                  ) : (
                    <div
                      key={entry.key}
                      onClick={() => setDrawerEvent(mapCorrelationEventToAlertEvent(entry.data))}
                      className="p-3 rounded-lg bg-zinc-900/70 hover:bg-zinc-900 border border-white/10 cursor-pointer flex items-start justify-between gap-3 transition"
                    >
                      <div className="space-y-1 min-w-0">
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <span className="px-2 py-0.5 rounded bg-cyan-500/15 text-cyan-300 text-[11px] font-medium">
                            {entry.data.relation_type}
                          </span>
                          <SeverityBadge severity={entry.data.severity ?? -1} />
                          <span className="font-mono text-slate-300">
                            {entry.data.mnemonic || entry.data.category || 'event'}
                          </span>
                        </div>
                        <p className="text-xs font-mono text-slate-300 truncate">
                          {entry.data.message || '—'}
                        </p>
                      </div>
                      <span className="text-[11px] font-mono text-slate-400 shrink-0">
                        {fmtTime(entry.data.effective_ts)}
                      </span>
                    </div>
                  )
                )}
              </div>
            )}
          </div>
        )}

        {/* Tab 2: Events */}
        {activeTab === 'events' && (
          <div className="space-y-3">
            <div className="overflow-x-auto rounded-lg border border-white/10">
              <table className="w-full text-left text-xs">
                <thead className="bg-zinc-900 text-slate-400 uppercase text-[11px]">
                  <tr>
                    <th className="px-3 py-2.5">Thời gian</th>
                    <th className="px-3 py-2.5">Thiết bị / IP</th>
                    <th className="px-3 py-2.5">Mức độ</th>
                    <th className="px-3 py-2.5">Loại / Mnemonic</th>
                    <th className="px-3 py-2.5">Nội dung</th>
                    <th className="px-3 py-2.5 text-right">Raw</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/5">
                  {events.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-3 py-6 text-center text-slate-500">
                        Chưa có sự kiện nào gắn với cảnh báo này.
                      </td>
                    </tr>
                  ) : (
                    events.map((ev) => (
                      <tr
                        key={`${ev.event_id}:${ev.event_received_at}`}
                        onClick={() => setDrawerEvent(mapCorrelationEventToAlertEvent(ev))}
                        className="hover:bg-white/[0.04] cursor-pointer transition"
                      >
                        <td className="px-3 py-2 font-mono text-slate-300 whitespace-nowrap">
                          {fmtTime(ev.effective_ts)}
                        </td>
                        <td className="px-3 py-2 font-mono text-slate-200">
                          {ev.hostname}
                          {ev.source_ip ? (
                            <span className="text-slate-500"> · {ev.source_ip}</span>
                          ) : null}
                        </td>
                        <td className="px-3 py-2">
                          <SeverityBadge severity={ev.severity ?? -1} />
                        </td>
                        <td className="px-3 py-2 font-mono text-cyan-300">
                          {ev.mnemonic || ev.relation_type}
                        </td>
                        <td className="px-3 py-2 font-mono text-slate-300 max-w-md truncate">
                          {ev.message || '—'}
                        </td>
                        <td className="px-3 py-2 text-right">
                          <span className="inline-flex items-center space-x-1 text-cyan-400">
                            <Eye className="w-3.5 h-3.5" />
                            <span>Raw</span>
                          </span>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            {eventsHasMore && (
              <button
                type="button"
                onClick={handleLoadMoreEvents}
                disabled={loadingMoreEvents}
                className="px-4 py-2 rounded-lg bg-zinc-900 hover:bg-slate-800 border border-white/10 text-xs text-cyan-300 transition"
              >
                {loadingMoreEvents ? 'Đang tải thêm...' : 'Tải thêm sự kiện'}
              </button>
            )}
          </div>
        )}

        {/* Tab 3: State History */}
        {activeTab === 'history' && (
          <div className="space-y-2.5">
            {history.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500">
                Chưa có lịch sử chuyển trạng thái.
              </div>
            ) : (
              history.map((h) => (
                <div
                  key={h.state_version}
                  className="p-3.5 rounded-lg bg-zinc-900/70 border border-white/10 space-y-2"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-2">
                      <ShieldAlert className="w-4 h-4 text-cyan-400" />
                      <span className="font-mono text-cyan-300">v{h.state_version}</span>
                      <span className="font-semibold text-white">
                        {REASON_LABEL[h.reason_code ?? ''] ?? h.reason_code ?? 'Cập nhật'}
                      </span>
                    </div>
                    <span className="font-mono text-[11px] text-slate-400">
                      {fmtTime(h.effective_at || h.recorded_at)} ·{' '}
                      {h.actor || h.decision_source || 'system'}
                    </span>
                  </div>
                  {(h.before_state || h.after_state) && (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px] font-mono">
                      <div className="p-2 rounded bg-black/40 border border-white/5 text-slate-400 overflow-x-auto">
                        <span className="text-slate-500 block mb-0.5">Before:</span>
                        {JSON.stringify(h.before_state ?? {})}
                      </div>
                      <div className="p-2 rounded bg-black/40 border border-white/5 text-emerald-300/90 overflow-x-auto">
                        <span className="text-slate-500 block mb-0.5">After:</span>
                        {JSON.stringify(h.after_state ?? {})}
                      </div>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        )}
      </div>

      <AlertDetailDrawer
        event={drawerEvent}
        isOpen={Boolean(drawerEvent)}
        onClose={() => setDrawerEvent(null)}
      />
    </div>
  );
};
