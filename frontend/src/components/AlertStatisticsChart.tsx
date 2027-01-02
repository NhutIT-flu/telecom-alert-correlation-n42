import { useCallback, useMemo, useState } from 'react';
import {
  BarElement,
  CategoryScale,
  Chart as ChartJS,
  Legend,
  LinearScale,
  Title,
  Tooltip,
  type ChartOptions,
  type Plugin,
} from 'chart.js';
import { Bar } from 'react-chartjs-2';
import { AlertTriangle, Clock, Lock, RefreshCw, ShieldAlert } from 'lucide-react';
import { useAlertStatistics } from '../hooks/useAlertStatistics';
import type { DataSourceMode } from '../hooks/useAlertEvents';
import { DataSourceBadge } from './common/DataSourceBadge';
import {
  SEVERITY_META,
  SEVERITY_ORDER,
  type StatisticsBucket,
  type StatisticsQuery,
} from '../types/statistics';

ChartJS.register(
  CategoryScale,
  LinearScale,
  BarElement,
  Title,
  Tooltip,
  Legend,
);

const barGlowPlugin: Plugin<'bar'> = {
  id: 'barGlow',
  beforeDatasetDraw(chart, args) {
    const { ctx } = chart;
    const dataset = chart.data.datasets[args.index];
    ctx.save();
    ctx.shadowColor =
      typeof dataset.borderColor === 'string'
        ? dataset.borderColor
        : 'rgba(255, 255, 255, 0.35)';
    ctx.shadowBlur = 10;
    ctx.shadowOffsetX = 0;
    ctx.shadowOffsetY = 0;
  },
  afterDatasetDraw(chart) {
    chart.ctx.restore();
  },
};

type TimeRangeKey = '15m' | '1h' | '6h' | '24h';

const TIME_RANGES: { key: TimeRangeKey; label: string; ms: number }[] = [
  { key: '15m', label: '15 phút', ms: 15 * 60_000 },
  { key: '1h', label: '1 giờ', ms: 60 * 60_000 },
  { key: '6h', label: '6 giờ', ms: 6 * 60 * 60_000 },
  { key: '24h', label: '24 giờ', ms: 24 * 60 * 60_000 },
];

const BUCKET_OPTIONS_BY_RANGE: Record<
  TimeRangeKey,
  { value: StatisticsBucket; label: string }[]
> = {
  '15m': [
    { value: '1m', label: '1 phút' },
    { value: '5m', label: '5 phút' },
  ],
  '1h': [
    { value: '5m', label: '5 phút' },
    { value: '15m', label: '15 phút' },
    { value: '30m', label: '30 phút' },
  ],
  '6h': [
    { value: '15m', label: '15 phút' },
    { value: '30m', label: '30 phút' },
    { value: '1h', label: '1 giờ' },
  ],
  '24h': [
    { value: '30m', label: '30 phút' },
    { value: '1h', label: '1 giờ' },
    { value: '12h', label: '12 giờ' },
  ],
};

function formatTimeLabel(isoUtc: string): string {
  const date = new Date(isoUtc);
  if (Number.isNaN(date.getTime())) return isoUtc;
  return date.toLocaleTimeString('vi-VN', {
    hour: '2-digit',
    minute: '2-digit',
  });
}

interface AlertStatisticsChartProps {
  sourceMode?: DataSourceMode;
}

export function AlertStatisticsChart({
  sourceMode,
}: AlertStatisticsChartProps) {
  const [rangeKey, setRangeKey] = useState<TimeRangeKey>('1h');
  const [bucket, setBucket] = useState<StatisticsBucket>('5m');

  const buildQuery = useCallback((): StatisticsQuery => {
    const now = Date.now();
    const selected =
      TIME_RANGES.find((r) => r.key === rangeKey) ?? TIME_RANGES[1];
    return {
      from: new Date(now - selected.ms).toISOString(),
      to: new Date(now).toISOString(),
      bucket,
    };
  }, [bucket, rangeKey]);

  const { data, isLoading, error, errorKind, errorStatus, lastUpdated, refetch } =
    useAlertStatistics({
      filterKey: `${rangeKey}:${bucket}`,
      buildQuery,
      sourceMode,
      refreshIntervalMs: 30_000,
    });

  const bucketOptions = BUCKET_OPTIONS_BY_RANGE[rangeKey];

  const handleRangeChange = useCallback(
    (nextRange: TimeRangeKey) => {
      setRangeKey(nextRange);
      const allowed = BUCKET_OPTIONS_BY_RANGE[nextRange];
      if (!allowed.some((opt) => opt.value === bucket)) {
        setBucket(allowed[0].value);
      }
    },
    [bucket],
  );

  const handleRefresh = useCallback(() => {
    refetch();
  }, [refetch]);

  const chartData = useMemo(() => {
    const points = data?.points ?? [];
    return {
      labels: points.map((p) => formatTimeLabel(p.timestamp)),
      datasets: SEVERITY_ORDER.map((severity) => ({
        label: SEVERITY_META[severity].label,
        data: points.map((p) => p.counts[severity] ?? 0),
        backgroundColor: SEVERITY_META[severity].bgColor,
        borderColor: SEVERITY_META[severity].color,
        borderWidth: 1,
        borderRadius: 3,
        hoverBorderColor: '#ffffff',
        hoverBorderWidth: 1.5,
        barPercentage: 0.72,
        categoryPercentage: 0.8,
        stack: 'alerts',
      })),
    };
  }, [data]);

  const chartOptions = useMemo<ChartOptions<'bar'>>(
    () => ({
      responsive: true,
      maintainAspectRatio: false,
      interaction: {
        mode: 'index',
        intersect: false,
      },
      plugins: {
        legend: {
          position: 'bottom',
          labels: {
            color: '#a1a1aa',
            boxWidth: 12,
            padding: 16,
          },
        },
        title: {
          display: false,
        },
      },
      scales: {
        x: {
          stacked: true,
          ticks: {
            color: '#a1a1aa',
          },
          grid: {
            color: 'rgba(255, 255, 255, 0.08)',
          },
          title: {
            display: true,
            text: 'Thời gian',
            color: '#a1a1aa',
          },
        },
        y: {
          stacked: true,
          beginAtZero: true,
          ticks: {
            precision: 0,
            color: '#a1a1aa',
          },
          grid: {
            color: 'rgba(255, 255, 255, 0.08)',
          },
          title: {
            display: true,
            text: 'Số lượng cảnh báo (event)',
            color: '#a1a1aa',
          },
        },
      },
    }),
    [],
  );

  const isEmpty =
    !isLoading && !error && (!data || data.points.length === 0 || data.summary.total === 0);

  return (
    <section
      aria-label="Biểu đồ thống kê cảnh báo"
      className="rounded-xl border border-white/10 bg-[#141619] p-5"
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-zinc-100">
              Thống kê cảnh báo theo thời gian
            </h2>
            <DataSourceBadge mode="api" />
          </div>
          <p className="text-xs text-zinc-400">
            {lastUpdated
              ? `Cập nhật lúc ${formatTimeLabel(lastUpdated)}`
              : 'Đang đồng bộ dữ liệu...'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Chọn khoảng thời gian"
            className="inline-flex rounded-lg border border-white/10 bg-black/60 p-0.5"
          >
            {TIME_RANGES.map((item) => (
              <button
                key={item.key}
                type="button"
                onClick={() => handleRangeChange(item.key)}
                aria-pressed={rangeKey === item.key}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition focus:outline-none focus:ring-2 focus:ring-cyan-500 ${
                  rangeKey === item.key
                    ? 'bg-cyan-500/15 text-cyan-400 border border-cyan-500/30'
                    : 'text-zinc-400 hover:text-zinc-100 border border-transparent'
                }`}
              >
                {item.label}
              </button>
            ))}
          </div>

          <label className="flex items-center gap-1.5 text-xs text-zinc-400">
            <span>Gộp:</span>
            <select
              aria-label="Chọn khoảng gộp dữ liệu"
              value={bucket}
              onChange={(e) => setBucket(e.target.value as StatisticsBucket)}
              className="rounded-md border border-white/15 bg-zinc-900 px-2 py-1 text-xs text-zinc-100 focus:outline-none focus:ring-2 focus:ring-cyan-500"
            >
              {bucketOptions.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>

          <button
            type="button"
            onClick={handleRefresh}
            disabled={isLoading}
            aria-label="Làm mới biểu đồ"
            className="inline-flex items-center gap-1.5 rounded-md border border-white/15 bg-zinc-900 px-2.5 py-1 text-xs font-medium text-zinc-100 hover:bg-zinc-800 focus:outline-none focus:ring-2 focus:ring-cyan-500 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isLoading ? 'animate-spin' : ''}`} />
            Làm mới
          </button>
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          className={`flex h-64 flex-col items-center justify-center gap-2 rounded-lg border p-4 text-center ${
            errorKind === 'forbidden' || errorKind === 'unauthorized' || errorStatus === 401 || errorStatus === 403
              ? 'border-amber-900/60 bg-amber-950/35'
              : errorKind === 'timeout'
                ? 'border-orange-900/60 bg-orange-950/35'
                : 'border-red-900/60 bg-red-950/40'
          }`}
        >
          {errorKind === 'forbidden' || errorStatus === 403 ? (
            <Lock className="h-6 w-6 text-amber-400" />
          ) : errorKind === 'unauthorized' || errorStatus === 401 ? (
            <ShieldAlert className="h-6 w-6 text-amber-400" />
          ) : errorKind === 'timeout' ? (
            <Clock className="h-6 w-6 text-orange-400" />
          ) : (
            <AlertTriangle className="h-6 w-6 text-red-400" />
          )}
          <p
            className={`text-sm font-medium ${
              errorKind === 'forbidden' || errorKind === 'unauthorized' || errorStatus === 401 || errorStatus === 403
                ? 'text-amber-200'
                : errorKind === 'timeout'
                  ? 'text-orange-200'
                  : 'text-red-200'
            }`}
          >
            {errorKind === 'forbidden' || errorStatus === 403
              ? 'Chưa được cấp quyền xem biểu đồ thống kê (HTTP 403)'
              : errorKind === 'unauthorized' || errorStatus === 401
                ? 'Yêu cầu xác thực để xem biểu đồ thống kê (HTTP 401)'
                : errorKind === 'timeout'
                  ? 'Yêu cầu thống kê quá thời gian chờ (25 giây)'
                  : 'Không thể tải biểu đồ thống kê'}
          </p>
          <p
            className={`max-w-md text-xs ${
              errorKind === 'forbidden' || errorKind === 'unauthorized' || errorStatus === 401 || errorStatus === 403
                ? 'text-amber-300/90'
                : errorKind === 'timeout'
                  ? 'text-orange-300/90'
                  : 'text-red-300'
            }`}
          >
            {error}
          </p>
          <button
            type="button"
            onClick={handleRefresh}
            className={`mt-1 rounded-md px-3 py-1.5 text-xs font-medium text-white focus:outline-none focus:ring-2 ${
              errorKind === 'forbidden' || errorKind === 'unauthorized' || errorStatus === 401 || errorStatus === 403
                ? 'bg-amber-600 hover:bg-amber-500 focus:ring-amber-400'
                : errorKind === 'timeout'
                  ? 'bg-orange-600 hover:bg-orange-500 focus:ring-orange-400'
                  : 'bg-red-600 hover:bg-red-500 focus:ring-red-400'
            }`}
          >
            Thử lại
          </button>
        </div>
      ) : isLoading && !data ? (
        <div
          role="status"
          aria-live="polite"
          className="flex h-64 items-center justify-center rounded-lg border border-white/10 bg-black/40 text-sm text-zinc-400"
        >
          Đang tải dữ liệu thống kê cảnh báo...
        </div>
      ) : isEmpty ? (
        <div
          role="status"
          aria-live="polite"
          className="flex h-64 items-center justify-center rounded-lg border border-dashed border-white/15 bg-black/40 text-sm text-zinc-400"
        >
          Không có cảnh báo nào trong khoảng thời gian đã chọn.
        </div>
      ) : (
        <div className="h-72 w-full">
          <Bar data={chartData} options={chartOptions} plugins={[barGlowPlugin]} />
        </div>
      )}
    </section>
  );
}
