import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Download,
  Layers,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Server,
} from 'lucide-react';
import type { AlertSignalStatus, CorrelationAlert } from '../types/correlation';
import { correlationAlertService, exportAlertsToCsv } from '../services';
import { AlertCorrelationDetail } from '../components/incident/AlertCorrelationDetail';

type SignalFilter = 'all' | AlertSignalStatus;

const SIGNAL_BADGE: Record<string, string> = {
  active: 'bg-rose-500/20 text-rose-300 border-rose-500/30',
  recovered: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/30',
};

const WORKFLOW_BADGE: Record<string, string> = {
  new: 'bg-amber-500/20 text-amber-300 border-amber-500/30',
  acknowledged: 'bg-cyan-500/20 text-cyan-300 border-cyan-500/30',
  closed: 'bg-slate-700/60 text-slate-300 border-slate-600',
};

function fmtTime(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('vi-VN', { hour12: false });
}

function fmtTargetShort(groupValues: Record<string, unknown> | null): string {
  if (!groupValues) return '—';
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
    if (groupValues[key]) return String(groupValues[key]);
  }
  const entries = Object.entries(groupValues).filter(
    ([k]) => !/^(device_id|probe_id|tenant_id|id)$/i.test(k)
  );
  return entries.length ? entries.map(([, v]) => String(v)).join(' · ') : '—';
}

export const CorrelationAlertsPage: React.FC = () => {
  const [alerts, setAlerts] = useState<CorrelationAlert[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(false);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [signalFilter, setSignalFilter] = useState<SignalFilter>('all');
  const [searchTerm, setSearchTerm] = useState<string>('');
  const [ssePaused, setSsePaused] = useState<boolean>(false);
  const [selectedAlert, setSelectedAlert] = useState<CorrelationAlert | null>(null);

  const eventSourceRef = useRef<EventSource | null>(null);
  const streamCursorRef = useRef<string | null>(null);
  const loadSeqRef = useRef<number>(0);
  const activeLoadAbortRef = useRef<AbortController | null>(null);
  const isFetchingAlertsRef = useRef<boolean>(false);
  const sseUpsertsDuringFetchRef = useRef<Map<string, CorrelationAlert>>(new Map());
  const sseRemovedDuringFetchRef = useRef<Set<string>>(new Set());

  const applyAlertStreamDelta = useCallback(
    (incoming: CorrelationAlert[], removedIds: string[] = []) => {
      if (!incoming.length && !removedIds.length) return;
      const removedSet = new Set(removedIds.filter(Boolean));
      const incomingById = new Map<string, CorrelationAlert>();
      for (const item of incoming) {
        if (!removedSet.has(item.id)) {
          incomingById.set(item.id, item);
        }
      }

      if (isFetchingAlertsRef.current) {
        for (const id of removedSet) {
          sseRemovedDuringFetchRef.current.add(id);
          sseUpsertsDuringFetchRef.current.delete(id);
        }
        for (const [id, item] of incomingById.entries()) {
          sseRemovedDuringFetchRef.current.delete(id);
          sseUpsertsDuringFetchRef.current.set(id, item);
        }
      }

      setAlerts((prev) => {
        const map = new Map(prev.map((item) => [item.id, item]));
        for (const id of removedSet) {
          map.delete(id);
        }
        for (const [id, item] of incomingById.entries()) {
          const existing = map.get(id);
          if (!existing || item.state_version >= existing.state_version) {
            map.set(id, item);
          }
        }
        return Array.from(map.values()).sort(
          (a, b) => new Date(b.last_seen).getTime() - new Date(a.last_seen).getTime()
        );
      });

      setSelectedAlert((prev) => {
        if (!prev) return prev;
        if (removedSet.has(prev.id)) return null;
        const incoming = incomingById.get(prev.id);
        return incoming && incoming.state_version >= prev.state_version ? incoming : prev;
      });
    },
    []
  );

  const loadAlerts = useCallback(async (signal?: AbortSignal) => {
    activeLoadAbortRef.current?.abort();
    const controller = new AbortController();
    activeLoadAbortRef.current = controller;
    if (signal) {
      if (signal.aborted) {
        controller.abort();
      } else {
        signal.addEventListener('abort', () => controller.abort(), { once: true });
      }
    }

    const seq = ++loadSeqRef.current;
    setLoading(true);
    setError(null);
    isFetchingAlertsRef.current = true;
    sseUpsertsDuringFetchRef.current.clear();
    sseRemovedDuringFetchRef.current.clear();
    try {
      const res = await correlationAlertService.listAlerts({ limit: 50 }, controller.signal);
      if (controller.signal.aborted || seq !== loadSeqRef.current) return;
      const fetched = res.items ?? [];
      const upsertsSnapshot = new Map(sseUpsertsDuringFetchRef.current);
      const removedSnapshot = new Set(sseRemovedDuringFetchRef.current);
      const map = new Map<string, CorrelationAlert>();
      for (const item of fetched) {
        if (!removedSnapshot.has(item.id)) {
          map.set(item.id, item);
        }
      }
      for (const [id, sseItem] of upsertsSnapshot.entries()) {
        const existing = map.get(id);
        if (!existing || sseItem.state_version >= existing.state_version) {
          map.set(id, sseItem);
        }
      }
      const merged = Array.from(map.values()).sort(
        (a, b) => new Date(b.last_seen).getTime() - new Date(a.last_seen).getTime()
      );
      setAlerts(merged);
      setSelectedAlert((prev) => {
        if (!prev) return prev;
        if (removedSnapshot.has(prev.id)) return null;
        const fresh = map.get(prev.id);
        return fresh && fresh.state_version >= prev.state_version ? fresh : prev;
      });
      setNextCursor(res.next_cursor ?? null);
      setHasMore(Boolean(res.has_more));
    } catch (err) {
      if (controller.signal.aborted || seq !== loadSeqRef.current) return;
      setError(
        err instanceof Error
          ? err.message
          : 'Không thể tải danh sách cảnh báo tương quan từ API.'
      );
    } finally {
      if (seq === loadSeqRef.current) {
        isFetchingAlertsRef.current = false;
        sseUpsertsDuringFetchRef.current.clear();
        sseRemovedDuringFetchRef.current.clear();
        if (!controller.signal.aborted) setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => {
      if (!controller.signal.aborted) {
        void loadAlerts(controller.signal);
      }
    });
    return () => controller.abort();
  }, [loadAlerts]);

  useEffect(() => {
    if (ssePaused || typeof EventSource === 'undefined') {
      eventSourceRef.current?.close();
      eventSourceRef.current = null;
      return;
    }

    let disposed = false;
    let retryTimer: number | undefined;
    let current: EventSource | null = null;

    const connect = () => {
      if (disposed) return;
      const resumeCursor = streamCursorRef.current;
      let needsSnapshot = !resumeCursor;
      const es = new EventSource(correlationAlertService.buildAlertStreamUrl(resumeCursor));
      current = es;
      eventSourceRef.current = es;

      const reconnectFromSnapshot = (delay: number) => {
        if (disposed || current !== es) return;
        es.close();
        current = null;
        if (eventSourceRef.current === es) eventSourceRef.current = null;
        streamCursorRef.current = null;
        retryTimer = window.setTimeout(connect, delay);
      };

      es.addEventListener('ready', (msg) => {
        if (disposed || current !== es) return;
        try {
          const payload = JSON.parse((msg as MessageEvent).data) as { cursor?: string };
          if (payload.cursor) streamCursorRef.current = payload.cursor;
          // Fetch after the stream starts so changes during the snapshot are merged.
          if (needsSnapshot) {
            needsSnapshot = false;
            void loadAlerts();
          }
        } catch {
          // Ignore malformed frames.
        }
      });

      const handleIncoming = (msg: MessageEvent) => {
        if (disposed || current !== es) return;
        try {
          const payload = JSON.parse(msg.data) as {
            items?: CorrelationAlert[];
            alert?: CorrelationAlert;
            removed?: Array<string | { id?: string; alert_id?: string }>;
          };
          const list = payload.items ?? (payload.alert ? [payload.alert] : []);
          const removedIds = (payload.removed ?? [])
            .map((entry) =>
              typeof entry === 'string' ? entry : (entry?.id ?? entry?.alert_id ?? '')
            )
            .filter(Boolean);
          applyAlertStreamDelta(list, removedIds);
          if (msg.lastEventId) streamCursorRef.current = msg.lastEventId;
        } catch {
          reconnectFromSnapshot(0);
        }
      };

      es.addEventListener('alerts', handleIncoming);
      es.addEventListener('alert', handleIncoming);
      es.addEventListener('reset', () => reconnectFromSnapshot(0));
      es.onerror = () => reconnectFromSnapshot(5000);
    };

    connect();

    return () => {
      disposed = true;
      window.clearTimeout(retryTimer);
      current?.close();
      if (eventSourceRef.current === current) {
        eventSourceRef.current = null;
      }
    };
  }, [applyAlertStreamDelta, loadAlerts, ssePaused]);

  const handleLoadMore = async () => {
    if (!hasMore || !nextCursor || loadingMore) return;
    setLoadingMore(true);
    try {
      const res = await correlationAlertService.listAlerts({
        limit: 50,
        cursor: nextCursor,
      });
      applyAlertStreamDelta(res.items ?? []);
      setNextCursor(res.next_cursor ?? null);
      setHasMore(Boolean(res.has_more));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Không tải thêm được cảnh báo.');
    } finally {
      setLoadingMore(false);
    }
  };

  const filteredAlerts = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    return alerts.filter((a) => {
      if (signalFilter !== 'all' && a.signal_status !== signalFilter) return false;
      if (!q) return true;
      const groupStr = a.group_values ? JSON.stringify(a.group_values).toLowerCase() : '';
      return (
        a.hostname.toLowerCase().includes(q) ||
        a.rule_key.toLowerCase().includes(q) ||
        (a.incident_name || '').toLowerCase().includes(q) ||
        groupStr.includes(q)
      );
    });
  }, [alerts, searchTerm, signalFilter]);

  const handleAlertUpdated = useCallback(
    (updated: CorrelationAlert) => {
      setSelectedAlert(updated);
      applyAlertStreamDelta([updated]);
    },
    [applyAlertStreamDelta]
  );

  if (selectedAlert) {
    return (
      <AlertCorrelationDetail
        alert={selectedAlert}
        onBack={() => setSelectedAlert(null)}
        onAlertUpdated={handleAlertUpdated}
      />
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-bold text-white flex items-center space-x-2">
            <Layers className="w-5 h-5 text-cyan-400" />
            <span>Cảnh báo tương quan (Correlation Engine)</span>
            <span className="inline-flex items-center text-xs font-normal px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
              <Server className="w-3 h-3 mr-1" /> API Lab + SSE
            </span>
          </h2>
          <p className="text-sm text-slate-400">
            Bấm vào bất kỳ cảnh báo nào để xem Timeline, sự kiện cấu thành, lịch sử trạng thái và
            thao tác ACK / CLOSE.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setSsePaused((p) => !p)}
            className={`inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg border text-xs font-medium transition ${
              ssePaused
                ? 'bg-amber-500/20 text-amber-300 border-amber-500/30'
                : 'bg-zinc-900 hover:bg-slate-800 text-slate-200 border-white/10'
            }`}
          >
            {ssePaused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
            <span>{ssePaused ? 'Tiếp tục SSE' : 'Tạm dừng SSE'}</span>
          </button>

          <button
            type="button"
            onClick={() => loadAlerts()}
            disabled={loading}
            className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-200 border border-white/10 text-xs font-medium transition"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Tải lại</span>
          </button>

          <button
            type="button"
            onClick={() => exportAlertsToCsv(filteredAlerts)}
            disabled={filteredAlerts.length === 0}
            className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-cyan-600/20 hover:bg-cyan-600/30 disabled:opacity-45 text-cyan-300 border border-cyan-500/30 text-xs font-medium transition"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Xuất CSV ({filteredAlerts.length})</span>
          </button>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="p-4 rounded-xl bg-[#141619] border border-white/10 flex flex-col md:flex-row md:items-center justify-between gap-3">
        <div className="flex items-center gap-1 bg-zinc-900 p-1 rounded-lg border border-white/10 text-xs self-start">
          {(['all', 'active', 'recovered'] as const).map((status) => (
            <button
              key={status}
              type="button"
              onClick={() => setSignalFilter(status)}
              className={`px-3 py-1.5 rounded-md font-medium transition ${
                signalFilter === status
                  ? 'bg-cyan-600 text-white'
                  : 'text-slate-400 hover:text-white'
              }`}
            >
              {status === 'all' ? 'Tất cả' : status === 'active' ? 'Active' : 'Recovered'}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 flex-1 md:max-w-md">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="search"
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              placeholder="Tìm hostname, rule_key, cổng..."
              className="w-full bg-zinc-900 border border-white/15 rounded-lg pl-9 pr-3 py-1.5 text-sm text-slate-200 focus:outline-none focus:border-cyan-500"
            />
          </div>
          {(signalFilter !== 'all' || searchTerm) && (
            <button
              type="button"
              onClick={() => {
                setSignalFilter('all');
                setSearchTerm('');
              }}
              className="inline-flex items-center space-x-1 px-2.5 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-300 border border-white/10 text-xs"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              <span>Xóa lọc</span>
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-sm text-rose-300 flex items-center justify-between">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => loadAlerts()}
            className="px-3 py-1 rounded bg-rose-500/20 hover:bg-rose-500/30 text-xs font-medium"
          >
            Thử lại
          </button>
        </div>
      )}

      {/* Alerts Table */}
      <div className="rounded-xl bg-[#141619] border border-white/10 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-900/90 text-slate-400 uppercase text-[11px] border-b border-white/10">
              <tr>
                <th className="px-4 py-3">Cập nhật cuối</th>
                <th className="px-4 py-3">Thiết bị</th>
                <th className="px-4 py-3">Đối tượng / Cổng</th>
                <th className="px-4 py-3">Loại cảnh báo</th>
                <th className="px-4 py-3">Signal</th>
                <th className="px-4 py-3">Workflow</th>
                <th className="px-4 py-3 text-right">Sự kiện</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {loading && filteredAlerts.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-slate-400">
                    Đang tải danh sách cảnh báo tương quan...
                  </td>
                </tr>
              ) : filteredAlerts.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-slate-500">
                    Không có cảnh báo tương quan nào khớp bộ lọc.
                  </td>
                </tr>
              ) : (
                filteredAlerts.map((alert) => (
                  <tr
                    key={alert.id}
                    onClick={() => setSelectedAlert(alert)}
                    className="hover:bg-white/[0.04] cursor-pointer transition"
                  >
                    <td className="px-4 py-3 font-mono text-slate-300 whitespace-nowrap">
                      {fmtTime(alert.last_seen)}
                    </td>
                    <td className="px-4 py-3 font-mono font-semibold text-white">
                      {alert.hostname}
                    </td>
                    <td className="px-4 py-3 font-mono text-cyan-300">
                      {fmtTargetShort(alert.group_values)}
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium text-slate-100">
                        {alert.incident_name || alert.rule_key}
                      </div>
                      <div className="text-[11px] font-mono text-slate-500">{alert.rule_key}</div>
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={`px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                          SIGNAL_BADGE[alert.signal_status] ?? 'bg-zinc-800 text-slate-300'
                        }`}
                      >
                        {alert.signal_status}
                      </span>
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={`px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                          WORKFLOW_BADGE[alert.workflow_status] ?? 'bg-zinc-800 text-slate-300'
                        }`}
                      >
                        {alert.workflow_status}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-right font-mono font-bold text-amber-300">
                      {alert.event_count}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {hasMore && (
          <div className="p-3 border-t border-white/10 flex justify-center">
            <button
              type="button"
              onClick={handleLoadMore}
              disabled={loadingMore}
              className="px-4 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 border border-white/10 text-xs text-cyan-300 transition"
            >
              {loadingMore ? 'Đang tải thêm...' : 'Tải thêm cảnh báo'}
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

export default CorrelationAlertsPage;
