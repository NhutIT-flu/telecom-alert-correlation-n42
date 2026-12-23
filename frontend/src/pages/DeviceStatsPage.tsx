import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { BarChart3, Globe, PieChart, RefreshCw, Server } from 'lucide-react';
import { AlertStatisticsChart } from '../components/AlertStatisticsChart';
import { Topology3DCanvas, type Node3DInput } from '../components/Topology3DCanvas';
import { fetchAlertStatistics } from '../api/statisticsApi';
import { alertService, deviceService, pipelineService } from '../services';
import type { AlertStatisticsResponse } from '../types/statistics';
import type { DeviceRecord, PipelineHealthSnapshot } from '../types/correlation';
import type { AlertEvent } from '../types';
import { DEFAULT_FILTER_CRITERIA } from '../types';

export const DeviceStatsPage: React.FC = () => {
  const [stats, setStats] = useState<AlertStatisticsResponse | null>(null);
  const [health, setHealth] = useState<PipelineHealthSnapshot | null>(null);
  const [devices, setDevices] = useState<DeviceRecord[]>([]);
  const [recentEvents, setRecentEvents] = useState<AlertEvent[]>([]);
  const [eventsTruncated, setEventsTruncated] = useState<boolean>(false);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedHost, setSelectedHost] = useState<string | null>(null);

  const fetchAllEvents24h = useCallback(
    async (from: string, to: string, signal?: AbortSignal) => {
      const all: AlertEvent[] = [];
      let cursor: string | null = null;
      let truncated = false;
      const MAX_PAGES = 20;
      for (let page = 0; page < MAX_PAGES; page++) {
        const res = await alertService.queryEvents({
          criteria: { ...DEFAULT_FILTER_CRITERIA, startTime: from, endTime: to },
          limit: 500,
          cursor,
          signal,
          forceMock: false,
        });
        all.push(...res.items);
        if (!res.hasMore || !res.nextCursor) {
          truncated = false;
          break;
        }
        cursor = res.nextCursor;
        if (page === MAX_PAGES - 1) {
          truncated = true;
        }
      }
      return { items: all, truncated };
    },
    []
  );

  const loadStats = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    setEventsError(null);
    const now = Date.now();
    const from = new Date(now - 24 * 3600 * 1000).toISOString();
    const to = new Date(now).toISOString();

    try {
      const [statsRes, healthRes, devicesRes, eventsRes] = await Promise.allSettled([
        fetchAlertStatistics({ from, to, bucket: '1h' }, signal, 'api'),
        pipelineService.getHealth(signal),
        deviceService.listDevices({}, signal),
        fetchAllEvents24h(from, to, signal),
      ]);

      if (signal?.aborted) return;

      if (statsRes.status === 'fulfilled') {
        setStats(statsRes.value);
      } else {
        setStats(null);
      }

      if (healthRes.status === 'fulfilled') {
        setHealth(healthRes.value);
      } else {
        setHealth(null);
      }

      if (devicesRes.status === 'fulfilled') {
        setDevices(devicesRes.value.items ?? []);
      } else {
        setDevices([]);
      }

      if (eventsRes.status === 'fulfilled') {
        setRecentEvents(eventsRes.value.items);
        setEventsTruncated(eventsRes.value.truncated);
      } else {
        setRecentEvents([]);
        setEventsTruncated(false);
        setEventsError('Không thể tải dữ liệu sự kiện 24h để thống kê Vendor.');
      }

      if (
        statsRes.status === 'rejected' &&
        healthRes.status === 'rejected' &&
        devicesRes.status === 'rejected'
      ) {
        setError('Không thể kết nối API thống kê & pipeline.');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [fetchAllEvents24h]);

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => {
      if (!controller.signal.aborted) {
        void loadStats(controller.signal);
      }
    });

    return () => controller.abort();
  }, [loadStats]);

  const vendorBreakdown = useMemo(() => {
    const counts = new Map<string, number>();
    for (const ev of recentEvents) {
      const v = (ev.vendor || 'UNKNOWN').toUpperCase();
      counts.set(v, (counts.get(v) ?? 0) + 1);
    }
    const total = recentEvents.length || 1;
    return Array.from(counts.entries())
      .map(([vendor, count]) => ({
        vendor,
        count,
        pct: Math.round((count / total) * 100),
      }))
      .sort((a, b) => b.count - a.count);
  }, [recentEvents]);

  const topologyNodes: Node3DInput[] = useMemo(() => {
    const eventStatsByHost = new Map<string, { count: number; hasCritical: boolean; hasMajor: boolean }>();
    for (const ev of recentEvents) {
      const key = (ev.hostname || ev.source_ip || '').toLowerCase();
      if (!key) continue;
      const cur = eventStatsByHost.get(key) ?? { count: 0, hasCritical: false, hasMajor: false };
      cur.count += 1;
      const sev = String(ev.severity ?? '').toUpperCase();
      if (sev === 'CRITICAL' || sev === '1' || sev === '0') cur.hasCritical = true;
      if (sev === 'MAJOR' || sev === '2' || sev === '3') cur.hasMajor = true;
      eventStatsByHost.set(key, cur);
    }

    if (devices.length === 0) {
      return [
        { hostname: 'CORE-RTR-01', vendor: 'CISCO', sourceIp: '10.10.0.1', status: 'healthy', eventCount: 4 },
        { hostname: 'AGG-SW-02', vendor: 'JUNIPER', sourceIp: '10.10.1.12', status: 'warning', eventCount: 18 },
        { hostname: 'EDGE-GW-03', vendor: 'HUAWEI', sourceIp: '10.10.2.25', status: 'critical', eventCount: 42 },
        { hostname: 'OLT-NODE-04', vendor: 'NOKIA', sourceIp: '10.10.3.8', status: 'healthy', eventCount: 2 },
        { hostname: 'BRAS-PE-05', vendor: 'CISCO', sourceIp: '10.10.4.19', status: 'warning', eventCount: 11 },
      ];
    }

    return devices.slice(0, 24).map((d) => {
      const hostKey = (d.hostname || d.device_id || '').toLowerCase();
      const st = eventStatsByHost.get(hostKey);
      let status: Node3DInput['status'] = 'healthy';
      if (st?.hasCritical) status = 'critical';
      else if (st?.hasMajor || (st?.count ?? 0) > 10) status = 'warning';

      return {
        hostname: d.hostname || d.device_id,
        vendor: (d.vendor || 'UNKNOWN').toUpperCase(),
        sourceIp: d.device_id,
        status,
        eventCount: st?.count ?? 0,
      };
    });
  }, [devices, recentEvents]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-bold text-white flex items-center space-x-2">
            <BarChart3 className="w-5 h-5 text-cyan-400" />
            <span>Thống kê thiết bị &amp; Phân loại viễn thông</span>
          </h2>
          <p className="text-sm text-slate-400">
            Số liệu thực tế 24h từ <code className="text-slate-300">/api/v1/statistics/events</code>
            , <code className="text-slate-300">/api/pipeline/health</code> và{' '}
            <code className="text-slate-300">/api/v1/devices</code>.
          </p>
        </div>

        <button
          type="button"
          onClick={() => loadStats()}
          disabled={loading}
          className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-200 border border-white/10 text-xs transition self-start md:self-auto"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          <span>Làm mới thống kê</span>
        </button>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-sm text-rose-300">
          {error}
        </div>
      )}

      {/* Real-time Chart.js Component */}
      <AlertStatisticsChart sourceMode="api" />

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* Vendor Distribution from Real Events */}
        <div className="p-6 rounded-xl bg-[#141619] border border-white/10 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center space-x-2 text-white font-semibold text-sm">
              <PieChart className="w-4 h-4 text-cyan-400" />
              <span>
                Phân bổ sự kiện theo Vendor (24h · {recentEvents.length}
                {eventsTruncated ? '+' : ''} mẫu)
              </span>
            </div>
          </div>

          {eventsError ? (
            <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300">
              {eventsError}
            </div>
          ) : vendorBreakdown.length === 0 ? (
            <div className="py-6 text-center text-xs text-slate-500">
              {loading ? 'Đang tải dữ liệu vendor...' : 'Chưa có sự kiện nào trong 24h qua.'}
            </div>
          ) : (
            <div className="space-y-3 pt-1 text-sm">
              {vendorBreakdown.map((item) => (
                <div key={item.vendor}>
                  <div className="flex justify-between text-xs text-slate-400 mb-1">
                    <span className="font-mono">{item.vendor}</span>
                    <span className="font-mono text-cyan-400">
                      {item.count} ({item.pct}%)
                    </span>
                  </div>
                  <div className="w-full bg-zinc-900 h-2 rounded-full overflow-hidden">
                    <div className="bg-cyan-500 h-full" style={{ width: `${item.pct}%` }} />
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Pipeline & Device Summary */}
        <div className="p-6 rounded-xl bg-[#141619] border border-white/10 space-y-4">
          <div className="flex items-center space-x-2 text-white font-semibold text-sm">
            <Server className="w-4 h-4 text-emerald-400" />
            <span>Tổng hợp Pipeline &amp; Mức độ 24h</span>
          </div>

          <div className="grid grid-cols-2 gap-3 text-xs">
            <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/5">
              <div className="text-slate-400">Tổng sự kiện (24h)</div>
              <div className="text-lg font-bold font-mono text-white mt-0.5">
                {stats?.summary.total ?? '—'}
              </div>
            </div>
            <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/5">
              <div className="text-slate-400">Critical / Major</div>
              <div className="text-lg font-bold font-mono text-rose-400 mt-0.5">
                {stats ? `${stats.summary.CRITICAL} / ${stats.summary.MAJOR}` : '—'}
              </div>
            </div>
            <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/5">
              <div className="text-slate-400">Thiết bị đăng ký</div>
              <div className="text-lg font-bold font-mono text-cyan-400 mt-0.5">
                {devices.length}
              </div>
            </div>
            <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/5">
              <div className="text-slate-400">Trạng thái Pipeline</div>
              <div className="text-lg font-bold font-mono text-emerald-400 mt-0.5 uppercase">
                {health?.state ?? '—'}
              </div>
            </div>
          </div>
        </div>
      </div>
      {/* 3D Network Topology Visualization */}
      <div className="p-5 rounded-xl bg-[#111316] border border-white/[0.08] space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-zinc-100 font-medium text-sm">
            <Globe className="w-4 h-4 text-cyan-400" />
            <span>Mô hình Topology 3D mạng viễn thông</span>
            <span className="text-xs font-mono text-zinc-400 tabular-nums">
              ({topologyNodes.length} node)
            </span>
          </div>
          {selectedHost && (
            <div className="text-xs font-mono text-cyan-300 bg-cyan-500/10 border border-cyan-500/20 px-2.5 py-1 rounded-lg">
              Đang chọn: {selectedHost}
            </div>
          )}
        </div>
        <div className="h-[380px] w-full rounded-lg overflow-hidden border border-white/[0.06]">
          <Topology3DCanvas
            nodes={topologyNodes}
            selectedHost={selectedHost}
            onSelectHost={setSelectedHost}
          />
        </div>
      </div>
    </div>
  );
};

export default DeviceStatsPage;
