import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUpDown,
  Check,
  CheckCircle2,
  Clock,
  Copy,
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
  LifecycleTag,
  ResourceLoadState,
  RuleRevision,
} from '../../types/correlation';
import { correlationAlertService } from '../../services';
import { useAuth } from '../../context/useAuth';
import { AlertDetailDrawer, SeverityBadge } from '../common';
import {
  SIGNAL_LABELS,
  WORKFLOW_LABELS,
  classifyRestError,
  formatGroupValues,
  formatTimestampPair,
  mapEvidenceLocator,
  mapLifecycleTransition,
} from '../../utils/correlationMapper';

interface AlertCorrelationDetailProps {
  alert: CorrelationAlert;
  onBack: () => void;
  onAlertUpdated: (updated: CorrelationAlert) => void;
}

type DetailTab = 'timeline' | 'events' | 'history';
type TimelineFilter = 'all' | 'updates' | 'events';

const LIFECYCLE_BADGE: Record<LifecycleTag, string> = {
  ACTIVATE: 'bg-rose-500/20 text-rose-300 border-rose-500/30',
  RECOVER: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/30',
  OPERATOR: 'bg-cyan-500/20 text-cyan-300 border-cyan-500/30',
  UPDATE: 'bg-indigo-500/20 text-indigo-300 border-indigo-500/30',
};

function createEmptyResource<T>(data: T): ResourceLoadState<T> {
  return {
    status: 'loading',
    data,
    errorCode: null,
    errorMessage: null,
    httpStatus: null,
  };
}

function fmtDuration(ms: number): string {
  const totalSec = Math.max(0, Math.ceil(ms / 1000));
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return m > 0 ? `${m}m ${String(s).padStart(2, '0')}s` : `${s}s`;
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

  const [eventsState, setEventsState] = useState<ResourceLoadState<CorrelationAlertEvent[]>>(() =>
    createEmptyResource([])
  );
  const [eventsNextCursor, setEventsNextCursor] = useState<string | null>(null);
  const [eventsHasMore, setEventsHasMore] = useState<boolean>(false);

  const [historyState, setHistoryState] = useState<ResourceLoadState<AlertStateHistoryItem[]>>(() =>
    createEmptyResource([])
  );
  const [historyNextCursor, setHistoryNextCursor] = useState<string | null>(null);
  const [historyHasMore, setHistoryHasMore] = useState<boolean>(false);

  const [ruleRevisionState, setRuleRevisionState] = useState<
    ResourceLoadState<RuleRevision | null>
  >(() => createEmptyResource(null));

  const [loading, setLoading] = useState<boolean>(true);
  const [loadingMoreEvents, setLoadingMoreEvents] = useState<boolean>(false);
  const [loadingMoreHistory, setLoadingMoreHistory] = useState<boolean>(false);
  const [alertError, setAlertError] = useState<string | null>(null);
  const [copiedLocator, setCopiedLocator] = useState<string | null>(null);

  const [operatorToken, setOperatorToken] = useState<string>('');
  const [actionLoading, setActionLoading] = useState<'ack' | 'close' | null>(null);
  const [actionFeedback, setActionFeedback] = useState<{
    type: 'success' | 'error';
    text: string;
  } | null>(null);

  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [drawerEvent, setDrawerEvent] = useState<AlertEvent | null>(null);

  const events = eventsState.data;
  const history = historyState.data;
  const ruleRevision = ruleRevisionState.data;

  const firstSeenPair = useMemo(() => formatTimestampPair(alert.first_seen), [alert.first_seen]);
  const lastSeenPair = useMemo(() => formatTimestampPair(alert.last_seen), [alert.last_seen]);

  const fetchEvents = useCallback(
    async (signal?: AbortSignal) => {
      setEventsState((prev) => ({
        ...prev,
        status: 'loading',
        errorCode: null,
        errorMessage: null,
        httpStatus: null,
      }));
      try {
        const res = await correlationAlertService.getAlertEvents(alert.id, { limit: 50, signal });
        if (signal?.aborted) return;
        const items = res.items ?? [];
        setEventsState({
          status: items.length === 0 ? 'empty' : 'success',
          data: items,
          errorCode: null,
          errorMessage: null,
          httpStatus: 200,
        });
        setEventsNextCursor(res.next_cursor ?? null);
        setEventsHasMore(Boolean(res.has_more));
      } catch (err) {
        if (signal?.aborted) return;
        const info = classifyRestError(err, 'bằng chứng (events)');
        setEventsState({
          status: 'error',
          data: [],
          errorCode: info.errorCode,
          errorMessage: info.errorMessage,
          httpStatus: info.httpStatus,
        });
        setEventsNextCursor(null);
        setEventsHasMore(false);
      }
    },
    [alert.id]
  );

  const fetchHistory = useCallback(
    async (signal?: AbortSignal) => {
      setHistoryState((prev) => ({
        ...prev,
        status: 'loading',
        errorCode: null,
        errorMessage: null,
        httpStatus: null,
      }));
      try {
        const res = await correlationAlertService.getAlertHistory(alert.id, { limit: 50, signal });
        if (signal?.aborted) return;
        const items = res.items ?? [];
        setHistoryState({
          status: items.length === 0 ? 'empty' : 'success',
          data: items,
          errorCode: null,
          errorMessage: null,
          httpStatus: 200,
        });
        setHistoryNextCursor(res.next_cursor ?? null);
        setHistoryHasMore(Boolean(res.has_more));
      } catch (err) {
        if (signal?.aborted) return;
        const info = classifyRestError(err, 'lịch sử trạng thái');
        setHistoryState({
          status: 'error',
          data: [],
          errorCode: info.errorCode,
          errorMessage: info.errorMessage,
          httpStatus: info.httpStatus,
        });
        setHistoryNextCursor(null);
        setHistoryHasMore(false);
      }
    },
    [alert.id]
  );

  const fetchRuleRevision = useCallback(
    async (signal?: AbortSignal) => {
      setRuleRevisionState((prev) => ({
        ...prev,
        status: 'loading',
        errorCode: null,
        errorMessage: null,
        httpStatus: null,
      }));
      try {
        const rev = await correlationAlertService.getRuleRevision(
          alert.rule_key,
          alert.rule_version,
          signal
        );
        if (signal?.aborted) return;
        setRuleRevisionState({
          status: 'success',
          data: rev,
          errorCode: null,
          errorMessage: null,
          httpStatus: 200,
        });
      } catch (err) {
        if (signal?.aborted) return;
        const info = classifyRestError(err, 'phiên bản luật');
        setRuleRevisionState({
          status: 'error',
          data: null,
          errorCode: info.errorCode,
          errorMessage: info.errorMessage,
          httpStatus: info.httpStatus,
        });
      }
    },
    [alert.rule_key, alert.rule_version]
  );

  const loadDetailData = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setAlertError(null);
      try {
        const [freshAlert] = await Promise.allSettled([
          correlationAlertService.getAlert(alert.id, signal),
          fetchEvents(signal),
          fetchHistory(signal),
          fetchRuleRevision(signal),
        ]);
        if (signal?.aborted) return;
        if (freshAlert.status === 'fulfilled') {
          onAlertUpdated(freshAlert.value);
        } else {
          setAlertError(classifyRestError(freshAlert.reason, 'chi tiết cảnh báo').errorMessage);
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [alert.id, fetchEvents, fetchHistory, fetchRuleRevision, onAlertUpdated]
  );

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => {
      if (!controller.signal.aborted) {
        void loadDetailData(controller.signal);
      }
    });
    return () => controller.abort();
  }, [loadDetailData]);

  useEffect(() => {
    if (alert.signal_status !== 'active') return;
    const timer = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [alert.signal_status]);

  const handleCopyLocator = async (locator: string) => {
    try {
      await navigator.clipboard.writeText(locator);
      setCopiedLocator(locator);
      window.setTimeout(() => {
        setCopiedLocator((prev) => (prev === locator ? null : prev));
      }, 1500);
    } catch {
      // Clipboard may be unavailable in restricted lab browser contexts.
    }
  };

  const handleLoadMoreEvents = async () => {
    if (!eventsHasMore || !eventsNextCursor || loadingMoreEvents) return;
    setLoadingMoreEvents(true);
    try {
      const res = await correlationAlertService.getAlertEvents(alert.id, {
        limit: 50,
        cursor: eventsNextCursor,
      });
      const incoming = res.items ?? [];
      setEventsState((prev) => {
        const map = new Map(prev.data.map((item) => [`${item.event_id}:${item.event_received_at}`, item]));
        for (const item of incoming) {
          map.set(`${item.event_id}:${item.event_received_at}`, item);
        }
        const merged = Array.from(map.values());
        return {
          status: merged.length === 0 ? 'empty' : 'success',
          data: merged,
          errorCode: null,
          errorMessage: null,
          httpStatus: 200,
        };
      });
      setEventsNextCursor(res.next_cursor ?? null);
      setEventsHasMore(Boolean(res.has_more));
    } catch (err) {
      setActionFeedback({
        type: 'error',
        text: classifyRestError(err, 'thêm bằng chứng').errorMessage,
      });
    } finally {
      setLoadingMoreEvents(false);
    }
  };

  const handleLoadMoreHistory = async () => {
    if (!historyHasMore || !historyNextCursor || loadingMoreHistory) return;
    setLoadingMoreHistory(true);
    try {
      const res = await correlationAlertService.getAlertHistory(alert.id, {
        limit: 50,
        cursor: historyNextCursor,
      });
      const incoming = res.items ?? [];
      setHistoryState((prev) => {
        const map = new Map(prev.data.map((item) => [item.state_version, item]));
        for (const item of incoming) {
          map.set(item.state_version, item);
        }
        const merged = Array.from(map.values()).sort((a, b) => b.state_version - a.state_version);
        return {
          status: merged.length === 0 ? 'empty' : 'success',
          data: merged,
          errorCode: null,
          errorMessage: null,
          httpStatus: 200,
        };
      });
      setHistoryNextCursor(res.next_cursor ?? null);
      setHistoryHasMore(Boolean(res.has_more));
    } catch (err) {
      setActionFeedback({
        type: 'error',
        text: classifyRestError(err, 'thêm lịch sử trạng thái').errorMessage,
      });
    } finally {
      setLoadingMoreHistory(false);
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
      const message =
        err instanceof Error ? err.message : `Thao tác ${action.toUpperCase()} thất bại.`;
      setActionFeedback({ type: 'error', text: message });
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
        desc: `Cập nhật cuối lúc ${lastSeenPair.local} (UTC: ${lastSeenPair.utc}).`,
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
    const deadlinePair = formatTimestampPair(new Date(deadlineMs).toISOString());
    return {
      tone: 'waiting' as const,
      title:
        remainingMs > 0
          ? `Đang chờ hết khoảng im lặng (${quietPeriodSeconds}s) để phục hồi`
          : 'Đã hết khoảng im lặng — chờ worker đánh giá phục hồi',
      desc: `Mốc cuối: ${lastSeenPair.local} (UTC: ${lastSeenPair.utc}) · Dự kiến phục hồi: ${deadlinePair.local}`,
      remainingMs,
      progressPct,
    };
  }, [alert.last_seen, alert.signal_status, lastSeenPair.local, lastSeenPair.utc, nowMs, quietPeriodSeconds]);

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
              {SIGNAL_LABELS[alert.signal_status] ?? alert.signal_status}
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
              {WORKFLOW_LABELS[alert.workflow_status] ?? alert.workflow_status}
            </span>
            {alert.severity !== null && <SeverityBadge severity={alert.severity} />}
            <span className="px-2.5 py-0.5 rounded-full text-xs font-mono bg-zinc-900 text-slate-300 border border-white/10">
              {alert.rule_key} · v{alert.rule_version}
            </span>
            <span className="px-2.5 py-0.5 rounded-full text-xs font-mono bg-zinc-900 text-slate-400 border border-white/10">
              state_v{alert.state_version}
            </span>
          </div>

          <h3 className="text-lg font-bold text-white">{alert.incident_name || alert.rule_key}</h3>
          <p className="text-xs font-mono text-slate-400">ID: {alert.id}</p>
        </div>

        {alert.evidence_review_required && (
          <div className="p-3.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-200 flex items-start gap-2.5 text-xs">
            <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
            <div>
              <div className="font-semibold">Cần rà soát lại bằng chứng (evidence_review_required)</div>
              <div className="opacity-85 mt-0.5">
                Phiên bản tính bù hoặc sự kiện đến trễ đã làm thay đổi bằng chứng kích hoạt trước đó.
                Vui lòng đối chiếu các mục còn hiệu lực và đã vô hiệu hóa ở tab Sự kiện.
              </div>
            </div>
          </div>
        )}

        {ruleRevisionState.status === 'error' && (
          <div className="px-3 py-2 rounded-lg bg-zinc-900/70 border border-amber-500/20 text-[11px] text-amber-300 flex items-center justify-between gap-2">
            <span>
              Không tải được cấu hình phiên bản luật ({ruleRevisionState.errorMessage})
            </span>
            <button
              type="button"
              onClick={() => void fetchRuleRevision()}
              className="px-2 py-0.5 rounded bg-amber-500/20 hover:bg-amber-500/30 transition"
            >
              Thử lại
            </button>
          </div>
        )}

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
              {formatGroupValues(alert.group_values)}
            </div>
          </div>
          <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/10">
            <span className="text-[11px] text-slate-400">Xuất hiện đầu → cuối</span>
            <div className="text-xs font-mono text-slate-200 mt-0.5">
              <div>{firstSeenPair.local} → {lastSeenPair.local}</div>
              <div className="text-[10px] text-slate-400 mt-0.5">
                UTC: {firstSeenPair.utc} → {lastSeenPair.utc}
              </div>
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

        {alertError && (
          <div className="p-3 rounded-lg text-xs bg-rose-500/15 border border-rose-500/30 text-rose-300 flex items-center justify-between gap-2">
            <span>{alertError}</span>
            <button
              type="button"
              onClick={() => void loadDetailData()}
              className="px-2.5 py-1 rounded bg-rose-500/20 hover:bg-rose-500/30 font-medium"
            >
              Thử lại
            </button>
          </div>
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
                {eventsState.status === 'loading' || historyState.status === 'loading'
                  ? 'Đang tải timeline...'
                  : eventsState.status === 'error' && historyState.status === 'error'
                    ? 'Không tải được bằng chứng và lịch sử trạng thái.'
                    : 'Chưa có mục timeline nào.'}
              </div>
            ) : (
              <div className="space-y-2.5">
                {timelineItems.map((entry) => {
                  if (entry.kind === 'update') {
                    const tr = mapLifecycleTransition(entry.data);
                    return (
                      <div
                        key={entry.key}
                        className="p-3 rounded-lg bg-indigo-950/20 border border-indigo-500/25 flex items-start justify-between gap-3"
                      >
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2 text-xs">
                            <span
                              className={`px-2 py-0.5 rounded border font-semibold text-[10px] ${LIFECYCLE_BADGE[tr.lifecycleTag]}`}
                            >
                              {tr.lifecycleTag}
                            </span>
                            <span className="px-2 py-0.5 rounded bg-indigo-500/20 text-indigo-300 font-mono text-[11px]">
                              v{tr.stateVersion}
                            </span>
                            <span className="font-semibold text-white">{tr.reasonLabel}</span>
                          </div>
                          <div className="text-[11px] text-slate-400">
                            Nguồn: {tr.sourceLabel}
                            {tr.reasonCode ? ` · Mã: ${tr.reasonCode}` : ''}
                          </div>
                        </div>
                        <div className="text-right font-mono text-[11px] text-slate-400 shrink-0">
                          <div>{tr.effectiveAt.local}</div>
                          <div className="text-[10px] text-slate-500">UTC: {tr.effectiveAt.utc}</div>
                        </div>
                      </div>
                    );
                  }
                  const evView = mapEvidenceLocator(entry.data);
                  return (
                    <div
                      key={entry.key}
                      onClick={() => setDrawerEvent(mapCorrelationEventToAlertEvent(entry.data))}
                      className={`p-3 rounded-lg bg-zinc-900/70 hover:bg-zinc-900 border cursor-pointer flex items-start justify-between gap-3 transition ${
                        evView.isActive ? 'border-white/10' : 'border-amber-500/30 opacity-85'
                      }`}
                    >
                      <div className="space-y-1 min-w-0">
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <span className="px-2 py-0.5 rounded bg-cyan-500/15 text-cyan-300 text-[11px] font-medium">
                            {evView.relationType}
                          </span>
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] border ${
                              evView.isActive
                                ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
                                : 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                            }`}
                          >
                            {evView.statusLabel}
                          </span>
                          <SeverityBadge severity={entry.data.severity ?? -1} />
                          <span className="font-mono text-slate-300">
                            {entry.data.mnemonic || entry.data.category || 'event'}
                          </span>
                        </div>
                        <p className="text-xs font-mono text-slate-300 truncate">
                          {entry.data.message || '—'}
                        </p>
                        <p className="text-[10px] font-mono text-slate-500 truncate">
                          Locator: {evView.locatorKey}
                        </p>
                      </div>
                      <div className="text-right font-mono text-[11px] text-slate-400 shrink-0">
                        <div>{evView.effectiveAt.local}</div>
                        <div className="text-[10px] text-slate-500">UTC: {evView.effectiveAt.utc}</div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Tab 2: Events */}
        {activeTab === 'events' && (
          <div className="space-y-3">
            {eventsState.status === 'error' ? (
              <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="font-semibold">
                    Không truy cập được dữ liệu bằng chứng ({eventsState.errorCode})
                  </div>
                  <div className="opacity-85 mt-0.5">{eventsState.errorMessage}</div>
                </div>
                <button
                  type="button"
                  onClick={() => void fetchEvents()}
                  className="px-3 py-1.5 rounded-lg bg-rose-500/20 hover:bg-rose-500/30 text-xs font-medium transition"
                >
                  Thử lại tải bằng chứng
                </button>
              </div>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-white/10">
                <table className="w-full text-left text-xs">
                  <thead className="bg-zinc-900 text-slate-400 uppercase text-[11px]">
                    <tr>
                      <th className="px-3 py-2.5">Thời gian</th>
                      <th className="px-3 py-2.5">Evidence Locator</th>
                      <th className="px-3 py-2.5">Trạng thái</th>
                      <th className="px-3 py-2.5">Thiết bị / IP</th>
                      <th className="px-3 py-2.5">Mức độ</th>
                      <th className="px-3 py-2.5">Nội dung</th>
                      <th className="px-3 py-2.5 text-right">Raw</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/5">
                    {eventsState.status === 'loading' && events.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="px-3 py-6 text-center text-slate-400">
                          Đang tải danh sách bằng chứng...
                        </td>
                      </tr>
                    ) : events.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="px-3 py-6 text-center text-slate-500">
                          Cảnh báo này chưa có bằng chứng liên kết (0 evidence).
                        </td>
                      </tr>
                    ) : (
                      events.map((ev) => {
                        const evView = mapEvidenceLocator(ev);
                        return (
                          <tr
                            key={`${ev.event_id}:${ev.event_received_at}`}
                            onClick={() => setDrawerEvent(mapCorrelationEventToAlertEvent(ev))}
                            className={`hover:bg-white/[0.04] cursor-pointer transition ${
                              evView.isActive ? '' : 'bg-amber-950/10'
                            }`}
                          >
                            <td className="px-3 py-2 font-mono text-slate-300 whitespace-nowrap">
                              <div>{evView.effectiveAt.local}</div>
                              <div className="text-[10px] text-slate-500">
                                UTC: {evView.effectiveAt.utc}
                              </div>
                            </td>
                            <td className="px-3 py-2 font-mono text-[11px] text-slate-300">
                              <div className="flex items-center gap-1.5">
                                <span className="truncate max-w-[200px]" title={evView.locatorKey}>
                                  {evView.locatorKey}
                                </span>
                                <button
                                  type="button"
                                  title="Sao chép evidence locator"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    void handleCopyLocator(evView.locatorKey);
                                  }}
                                  className="text-slate-400 hover:text-cyan-300 shrink-0"
                                >
                                  {copiedLocator === evView.locatorKey ? (
                                    <Check className="w-3.5 h-3.5 text-emerald-400" />
                                  ) : (
                                    <Copy className="w-3.5 h-3.5" />
                                  )}
                                </button>
                              </div>
                              <div className="text-[10px] text-cyan-400/90 mt-0.5">
                                {evView.relationType}
                              </div>
                            </td>
                            <td className="px-3 py-2 whitespace-nowrap">
                              <span
                                className={`inline-block px-2 py-0.5 rounded text-[10px] font-medium border ${
                                  evView.isActive
                                    ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
                                    : 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                                }`}
                              >
                                {evView.statusLabel}
                              </span>
                              {!evView.isActive && evView.invalidationReason && (
                                <div className="text-[10px] text-amber-300/90 mt-0.5 font-mono">
                                  {evView.invalidationReason}
                                </div>
                              )}
                              {!evView.isActive && evView.invalidatedAt.raw && (
                                <div className="text-[10px] text-slate-500 mt-0.5 font-mono">
                                  {evView.invalidatedAt.utc}
                                </div>
                              )}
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
                            <td className="px-3 py-2 font-mono text-slate-300 max-w-md truncate">
                              {ev.mnemonic ? (
                                <span className="text-cyan-300 mr-1.5">{ev.mnemonic}</span>
                              ) : null}
                              {ev.message || '—'}
                            </td>
                            <td className="px-3 py-2 text-right">
                              <span className="inline-flex items-center space-x-1 text-cyan-400">
                                <Eye className="w-3.5 h-3.5" />
                                <span>Raw</span>
                              </span>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            )}

            {eventsHasMore && eventsState.status !== 'error' && (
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
            {historyState.status === 'error' ? (
              <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="font-semibold">
                    Không tải được lịch sử trạng thái ({historyState.errorCode})
                  </div>
                  <div className="opacity-85 mt-0.5">{historyState.errorMessage}</div>
                </div>
                <button
                  type="button"
                  onClick={() => void fetchHistory()}
                  className="px-3 py-1.5 rounded-lg bg-rose-500/20 hover:bg-rose-500/30 text-xs font-medium transition"
                >
                  Thử lại tải lịch sử
                </button>
              </div>
            ) : historyState.status === 'loading' && history.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-400">
                Đang tải lịch sử chuyển trạng thái...
              </div>
            ) : history.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500">
                Chưa có lịch sử chuyển trạng thái.
              </div>
            ) : (
              history.map((h) => {
                const tr = mapLifecycleTransition(h);
                return (
                  <div
                    key={tr.stateVersion}
                    className="p-3.5 rounded-lg bg-zinc-900/70 border border-white/10 space-y-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <div className="flex flex-wrap items-center gap-2">
                        <ShieldAlert className="w-4 h-4 text-cyan-400" />
                        <span
                          className={`px-2 py-0.5 rounded border font-semibold text-[10px] ${LIFECYCLE_BADGE[tr.lifecycleTag]}`}
                        >
                          {tr.lifecycleTag}
                        </span>
                        <span className="font-mono text-cyan-300">v{tr.stateVersion}</span>
                        <span className="font-semibold text-white">{tr.reasonLabel}</span>
                        {tr.reasonCode && (
                          <span className="font-mono text-[10px] text-slate-400">
                            ({tr.reasonCode})
                          </span>
                        )}
                      </div>
                      <div className="text-right font-mono text-[11px] text-slate-400">
                        <div>
                          {tr.effectiveAt.local} · {tr.sourceLabel}
                        </div>
                        <div className="text-[10px] text-slate-500">
                          effective UTC: {tr.effectiveAt.utc} · recorded UTC: {tr.recordedAt.utc}
                        </div>
                      </div>
                    </div>
                    {(tr.beforeState || tr.afterState) && (
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-[11px] font-mono">
                        <div className="p-2 rounded bg-black/40 border border-white/5 text-slate-400 overflow-x-auto">
                          <span className="text-slate-500 block mb-0.5">Before:</span>
                          {JSON.stringify(tr.beforeState ?? {})}
                        </div>
                        <div className="p-2 rounded bg-black/40 border border-white/5 text-emerald-300/90 overflow-x-auto">
                          <span className="text-slate-500 block mb-0.5">After:</span>
                          {JSON.stringify(tr.afterState ?? {})}
                        </div>
                      </div>
                    )}
                    {tr.changedLocators.length > 0 && (
                      <div className="p-2 rounded bg-black/30 border border-white/5 text-[11px]">
                        <span className="text-slate-400 block mb-1">
                          Evidence locators thay đổi ({tr.changedLocators.length}):
                        </span>
                        <div className="flex flex-wrap gap-1.5 font-mono">
                          {tr.changedLocators.map((loc, idx) => (
                            <span
                              key={`${tr.stateVersion}-${loc.label}-${idx}`}
                              className="px-2 py-0.5 rounded bg-zinc-800 text-cyan-300 border border-white/10"
                            >
                              {loc.label}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                );
              })
            )}

            {historyHasMore && historyState.status !== 'error' && (
              <button
                type="button"
                onClick={handleLoadMoreHistory}
                disabled={loadingMoreHistory}
                className="px-4 py-2 rounded-lg bg-zinc-900 hover:bg-slate-800 border border-white/10 text-xs text-cyan-300 transition"
              >
                {loadingMoreHistory ? 'Đang tải thêm...' : 'Tải thêm lịch sử'}
              </button>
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
