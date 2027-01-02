import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { BarChart3, PieChart, RefreshCw, Server } from 'lucide-react';
import { AlertStatisticsChart } from '../components/AlertStatisticsChart';
import { fetchAlertStatistics } from '../api/statisticsApi';
import { alertService, deviceService, pipelineService } from '../services';
import type { AlertStatisticsResponse } from '../types/statistics';
import type { DeviceRecord, PipelineHealthSnapshot } from '../types/correlation';
import type { AlertEvent } from '../types';
import { DEFAULT_FILTER_CRITERIA } from '../types';
import { ApiErrorBanner, DataSourceBadge } from '../components/common';
import {
  classifyApiError,
  formatApiErrorLabel,
  type ClassifiedApiError,
} from '../services/api';

export const DeviceStatsPage: React.FC = () => {
  const [stats, setStats] = useState<AlertStatisticsResponse | null>(null);
  const [statsError, setStatsError] = useState<ClassifiedApiError | null>(null);
  const [health, setHealth] = useState<PipelineHealthSnapshot | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [devices, setDevices] = useState<DeviceRecord[]>([]);
  const [devicesError, setDevicesError] = useState<string | null>(null);
  const [recentEvents, setRecentEvents] = useState<AlertEvent[]>([]);
  const [eventsTruncated, setEventsTruncated] = useState<boolean>(false);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<ClassifiedApiError | null>(null);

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
    setStatsError(null);
    setEventsError(null);
    setHealthError(null);
    setDevicesError(null);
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
        setStatsError(classifyApiError(statsRes.reason));
      }

      if (healthRes.status === 'fulfilled') {
        setHealth(healthRes.value);
      } else {
        setHealth(null);
        setHealthError(formatApiErrorLabel(healthRes.reason));
      }

      if (devicesRes.status === 'fulfilled') {
        setDevices(devicesRes.value.items ?? []);
      } else {
        setDevices([]);
        setDevicesError(formatApiErrorLabel(devicesRes.reason));
      }

      if (eventsRes.status === 'fulfilled') {
        setRecentEvents(eventsRes.value.items);
        setEventsTruncated(eventsRes.value.truncated);
      } else {
        setRecentEvents([]);
        setEventsTruncated(false);
        const evErr = classifyApiError(eventsRes.reason);
        setEventsError(
          evErr.kind === 'forbidden' || evErr.kind === 'unauthorized'
            ? evErr.message
            : `Không thể tải dữ liệu sự kiện 24h để thống kê Vendor. (${evErr.message})`
        );
      }

      if (
        statsRes.status === 'rejected' &&
        healthRes.status === 'rejected' &&
        devicesRes.status === 'rejected'
      ) {
        const primaryErr = classifyApiError(statsRes.reason);
        setError(primaryErr);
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

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-bold text-white flex flex-wrap items-center gap-2">
            <BarChart3 className="w-5 h-5 text-cyan-400" />
            <span>Thống kê thiết bị &amp; Phân loại viễn thông</span>
            <DataSourceBadge mode="api" />
          </h2>
          <p className="text-sm text-slate-400">
            Nguồn dữ liệu API Lab. Số liệu sự kiện 24h từ <code className="text-slate-300">/api/v1/statistics/events</code>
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

      {error ? (
        <ApiErrorBanner
          kind={error.kind}
          status={error.status}
          message={error.message}
          onRetry={() => void loadStats()}
        />
      ) : statsError ? (
        <ApiErrorBanner
          kind={statsError.kind}
          status={statsError.status}
          title={
            statsError.kind === 'forbidden'
              ? 'Chưa được cấp quyền xem thống kê 24h (HTTP 403)'
              : statsError.kind === 'unauthorized'
                ? 'Yêu cầu xác thực để xem thống kê 24h (HTTP 401)'
                : statsError.kind === 'timeout'
                  ? 'Quá thời gian chờ tải thống kê 24h'
                  : 'Không thể tải số liệu thống kê 24h'
          }
          message={statsError.message}
          onRetry={() => void loadStats()}
        />
      ) : null}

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
                {loading ? '—' : devicesError ?? devices.length}
              </div>
            </div>
            <div className="p-3 rounded-lg bg-zinc-900/70 border border-white/5">
              <div className="text-slate-400">Trạng thái Pipeline</div>
              <div className="text-lg font-bold font-mono text-emerald-400 mt-0.5">
                {healthError ?? health?.state?.toUpperCase() ?? '—'}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export default DeviceStatsPage;
