import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Cpu,
  Database,
  Radio,
  RefreshCw,
  Server,
} from 'lucide-react';
import type { DataSourceMode } from '../hooks/useAlertEvents';
import type { CorrelationAlert, PipelineHealthSnapshot } from '../types/correlation';
import { correlationAlertService, pipelineService } from '../services';
import { formatApiErrorLabel } from '../services/api';
import { DataSourceBadge } from './common/DataSourceBadge';

interface PipelineOverviewPanelProps {
  sourceMode: DataSourceMode;
  totalEventsDisplay: number | string;
}

async function loadAlertCounts(signal?: AbortSignal): Promise<{ total: number; active: number }> {
  const alerts = new Map<string, CorrelationAlert>();
  const cursors = new Set<string>();
  let cursor: string | null = null;
  do {
    const page = await correlationAlertService.listAlerts({ limit: 100, cursor }, signal);
    for (const alert of page.items ?? []) {
      const existing = alerts.get(alert.id);
      if (!existing || alert.state_version >= existing.state_version) alerts.set(alert.id, alert);
    }
    if (!page.has_more) break;
    cursor = page.next_cursor;
    if (!cursor || cursors.has(cursor)) throw new Error('Cursor phân trang cảnh báo không hợp lệ.');
    cursors.add(cursor);
  } while (cursor);
  return {
    total: alerts.size,
    active: Array.from(alerts.values()).filter((alert) => alert.signal_status === 'active').length,
  };
}

export const PipelineOverviewPanel: React.FC<PipelineOverviewPanelProps> = ({
  sourceMode,
  totalEventsDisplay,
}) => {
  const [health, setHealth] = useState<PipelineHealthSnapshot | null>(null);
  const [activeAlerts, setActiveAlerts] = useState<number | null>(null);
  const [totalAlerts, setTotalAlerts] = useState<number | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  const loadSnapshot = useCallback(async (signal?: AbortSignal) => {
    if (sourceMode !== 'api') {
      setHealth(null);
      setActiveAlerts(null);
      setTotalAlerts(null);
      setError(null);
      setHealthError(null);
      return;
    }

    setLoading(true);
    setError(null);
    setHealthError(null);
    try {
      const [healthRes, alertsRes] = await Promise.allSettled([
        pipelineService.getHealth(signal),
        loadAlertCounts(signal),
      ]);
      if (signal?.aborted) return;

      if (healthRes.status === 'fulfilled') {
        setHealth(healthRes.value);
      } else {
        setHealth(null);
        setHealthError(formatApiErrorLabel(healthRes.reason));
      }

      if (alertsRes.status === 'fulfilled') {
        setTotalAlerts(alertsRes.value.total);
        setActiveAlerts(alertsRes.value.active);
      } else {
        setTotalAlerts(null);
        setActiveAlerts(null);
      }

      if (healthRes.status === 'rejected' && alertsRes.status === 'rejected') {
        setError('Chưa kết nối được API Pipeline Health & Alerts.');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [sourceMode]);

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => {
      if (!controller.signal.aborted) {
        void loadSnapshot(controller.signal);
      }
    });
    return () => controller.abort();
  }, [loadSnapshot]);

  if (sourceMode !== 'api') {
    return null;
  }

  const pipelineState = healthError ?? (health?.state ?? 'unknown').toUpperCase();
  const activeDevices = healthError ?? health?.device_registry?.active_devices ?? '—';
  const registry = health?.device_registry;
  const totalDevices = healthError ? '—' :
    registry?.total_devices ??
    (typeof registry?.active_devices === 'number' && typeof registry?.disabled_devices === 'number'
      ? registry.active_devices + registry.disabled_devices
      : '—');
  const allowedIps = healthError ?? health?.device_registry?.active_udp_ips ?? health?.device_registry?.allowed_udp_ips ?? '—';
  const committedRaws = healthError ??
    health?.raw_committed ?? health?.raw_writer?.committed_raws ?? health?.raw_writer?.raw_committed ?? '—';
  const rejectedUdp = healthError ?? health?.udp_receiver?.rejected_packets ?? '—';
  const hasActiveAlerts = activeAlerts !== null && activeAlerts > 0;

  return (
    <section
      aria-label="Tổng quan Pipeline"
      className="rounded-xl bg-[#141619] border border-white/10 p-5 space-y-4"
    >
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-white">
            <Radio className="w-4 h-4 text-cyan-400" strokeWidth={1.5} />
            <span>Tổng quan Pipeline thời gian thực</span>
            <DataSourceBadge mode="api" />
          </div>
          <p className="text-xs text-slate-400 mt-1">
            Luồng xử lý Raw Syslog → Normalized Event → Correlated Alert (đồng bộ từ{' '}
            <code className="text-slate-300 font-mono">/api/pipeline/health</code>)
          </p>
        </div>
        <button
          type="button"
          onClick={() => loadSnapshot()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-200 border border-white/10 text-xs font-medium transition-colors self-start md:self-auto"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} strokeWidth={1.5} />
          <span>Làm mới Pipeline</span>
        </button>
      </div>

      {error && (
        <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/25 text-xs text-amber-300">
          {error}
        </div>
      )}

      {/* Sơ đồ luồng 3 bước */}
      <div className="grid grid-cols-1 md:grid-cols-5 gap-3 items-center">
        <div className="md:col-span-1 p-3.5 rounded-lg bg-zinc-900/80 border border-white/10 space-y-1">
          <div className="flex items-center justify-between text-xs font-mono text-slate-400">
            <span>01 · Raw syslog</span>
            <Database className="w-4 h-4 text-slate-400" strokeWidth={1.5} />
          </div>
          <div className="text-sm font-medium text-white">UDP · REST · File</div>
          <div className="text-xs font-mono tabular-nums text-cyan-400">
            {healthError ? committedRaws : `${committedRaws} raw`}
          </div>
        </div>

        <div className="hidden md:flex justify-center text-slate-500">
          <ArrowRight className="w-4 h-4" strokeWidth={1.5} />
        </div>

        <div className="md:col-span-1 p-3.5 rounded-lg bg-zinc-900/80 border border-white/10 space-y-1">
          <div className="flex items-center justify-between text-xs font-mono text-slate-400">
            <span>02 · Normalized</span>
            <Activity className="w-4 h-4 text-slate-400" strokeWidth={1.5} />
          </div>
          <div className="text-sm font-medium text-white">Schema v2 · SSE</div>
          <div className="text-xs font-mono tabular-nums text-cyan-400">
            {totalEventsDisplay} sự kiện
          </div>
        </div>

        <div className="hidden md:flex justify-center text-slate-500">
          <ArrowRight className="w-4 h-4" strokeWidth={1.5} />
        </div>

        <div
          className={`md:col-span-1 p-3.5 rounded-lg bg-zinc-900/80 border space-y-1 ${
            hasActiveAlerts ? 'border-amber-500/35' : 'border-white/10'
          }`}
        >
          <div className="flex items-center justify-between text-xs font-mono text-slate-400">
            <span>03 · Correlated</span>
            <AlertTriangle
              className={`w-4 h-4 ${hasActiveAlerts ? 'text-amber-400' : 'text-slate-400'}`}
              strokeWidth={1.5}
            />
          </div>
          <div className="text-sm font-medium text-white">Rules · ACK/CLOSE</div>
          <div
            className={`text-xs font-mono tabular-nums ${
              hasActiveAlerts ? 'text-amber-400' : 'text-slate-400'
            }`}
          >
            {activeAlerts !== null ? `${activeAlerts} active` : '—'}
          </div>
        </div>
      </div>

      {/* 4 Chỉ số Pipeline */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 pt-1">
        <div className="p-3.5 rounded-lg bg-zinc-900/60 border border-white/10">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Trạng thái pipeline</span>
            <Cpu
              className={`w-4 h-4 ${
                pipelineState === 'RUNNING'
                  ? 'text-emerald-400'
                  : pipelineState === 'DEGRADED'
                    ? 'text-amber-400'
                    : 'text-slate-400'
              }`}
              strokeWidth={1.5}
            />
          </div>
          <div
            className={`text-lg font-semibold font-mono tabular-nums mt-1 ${
              pipelineState === 'RUNNING'
                ? 'text-emerald-400'
                : pipelineState === 'DEGRADED'
                  ? 'text-amber-400'
                  : 'text-slate-300'
            }`}
          >
            {pipelineState}
          </div>
          <div className="text-xs text-slate-500 mt-0.5">
            Registry: {healthError ?? health?.device_registry?.status ?? '—'}
          </div>
        </div>

        <div className="p-3.5 rounded-lg bg-zinc-900/60 border border-white/10">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Cảnh báo active</span>
            <AlertTriangle
              className={`w-4 h-4 ${hasActiveAlerts ? 'text-rose-400' : 'text-slate-400'}`}
              strokeWidth={1.5}
            />
          </div>
          <div
            className={`text-lg font-semibold font-mono tabular-nums mt-1 ${
              hasActiveAlerts ? 'text-rose-400' : 'text-white'
            }`}
          >
            {activeAlerts !== null ? activeAlerts : '—'}
          </div>
          <div className="text-xs text-slate-500 mt-0.5">
            Tổng {totalAlerts !== null ? totalAlerts : '—'} cảnh báo gần đây
          </div>
        </div>

        <div className="p-3.5 rounded-lg bg-zinc-900/60 border border-white/10">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Thiết bị hoạt động</span>
            <Server className="w-4 h-4 text-slate-400" strokeWidth={1.5} />
          </div>
          <div className="text-lg font-semibold font-mono tabular-nums text-white mt-1">
            {healthError ? healthError : `${activeDevices} / ${totalDevices}`}
          </div>
          <div className="text-xs text-slate-500 mt-0.5">
            {healthError ? healthError : `${allowedIps} IP UDP được phép`}
          </div>
        </div>

        <div className="p-3.5 rounded-lg bg-zinc-900/60 border border-white/10">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Raw từ khi Pipeline khởi động</span>
            <Database className="w-4 h-4 text-slate-400" strokeWidth={1.5} />
          </div>
          <div className="text-lg font-semibold font-mono tabular-nums text-white mt-1">
            {committedRaws}
          </div>
          <div className="text-xs text-slate-500 mt-0.5">
            {healthError ? healthError : `UDP từ chối: ${rejectedUdp}`}
          </div>
        </div>
      </div>
    </section>
  );
};
