import { useMemo, useState } from 'react';
import {
  BarElement,
  CategoryScale,
  Chart as ChartJS,
  Legend,
  LinearScale,
  Title,
  Tooltip,
  type ChartOptions,
} from 'chart.js';
import { Bar } from 'react-chartjs-2';
import { AlertTriangle, RefreshCw } from 'lucide-react';
import { useAlertStatistics } from '../hooks/useAlertStatistics';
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

export function AlertStatisticsChart() {
  const [rangeKey, setRangeKey] = useState<TimeRangeKey>('1h');
  const [bucket, setBucket] = useState<StatisticsBucket>('5m');
  const [anchorNow, setAnchorNow] = useState<number>(() => Date.now());

  const query = useMemo<StatisticsQuery>(() => {
    const selected =
      TIME_RANGES.find((r) => r.key === rangeKey) ?? TIME_RANGES[1];
    return {
      from: new Date(anchorNow - selected.ms).toISOString(),
      to: new Date(anchorNow).toISOString(),
      bucket,
    };
  }, [anchorNow, bucket, rangeKey]);

  const { data, isLoading, error, lastUpdated, refetch } = useAlertStatistics({
    query,
    refreshIntervalMs: 30_000,
  });

  const bucketOptions = BUCKET_OPTIONS_BY_RANGE[rangeKey];

  const handleRangeChange = (nextRange: TimeRangeKey) => {
    setAnchorNow(Date.now());
    setRangeKey(nextRange);
    const allowed = BUCKET_OPTIONS_BY_RANGE[nextRange];
    if (!allowed.some((opt) => opt.value === bucket)) {
      setBucket(allowed[0].value);
    }
  };

  const handleRefresh = () => {
    setAnchorNow(Date.now());
    refetch();
  };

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
        },
        title: {
          display: false,
        },
      },
      scales: {
        x: {
          stacked: true,
          title: {
            display: true,
            text: 'Thời gian',
          },
        },
        y: {
          stacked: true,
          beginAtZero: true,
          ticks: {
            precision: 0,
          },
          title: {
            display: true,
            text: 'Số lượng cảnh báo (event)',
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
      className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm"
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900">
            Thống kê cảnh báo theo thời gian
          </h2>
          <p className="text-xs text-slate-500">
            {lastUpdated
              ? `Cập nhật lúc ${formatTimeLabel(lastUpdated)}`
              : 'Đang đồng bộ dữ liệu...'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Chọn khoảng thời gian"
            className="inline-flex rounded-lg border border-slate-200 bg-slate-50 p-0.5"
          >
            {TIME_RANGES.map((item) => (
              <button
                key={item.key}
                type="button"
                onClick={() => handleRangeChange(item.key)}
                aria-pressed={rangeKey === item.key}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition focus:outline-none focus:ring-2 focus:ring-blue-500 ${
                  rangeKey === item.key
                    ? 'bg-white text-blue-700 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {item.label}
              </button>
            ))}
          </div>

          <label className="flex items-center gap-1.5 text-xs text-slate-600">
            <span>Gộp:</span>
            <select
              aria-label="Chọn khoảng gộp dữ liệu"
              value={bucket}
              onChange={(e) => setBucket(e.target.value as StatisticsBucket)}
              className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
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
            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isLoading ? 'animate-spin' : ''}`} />
            Làm mới
          </button>
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          className="flex h-64 flex-col items-center justify-center gap-2 rounded-lg border border-red-200 bg-red-50 p-4 text-center"
        >
          <AlertTriangle className="h-6 w-6 text-red-600" />
          <p className="text-sm font-medium text-red-800">
            Không thể tải biểu đồ thống kê
          </p>
          <p className="text-xs text-red-600">{error}</p>
          <button
            type="button"
            onClick={handleRefresh}
            className="mt-1 rounded-md bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-700 focus:outline-none focus:ring-2 focus:ring-red-500"
          >
            Thử lại
          </button>
        </div>
      ) : isLoading && !data ? (
        <div
          role="status"
          aria-live="polite"
          className="flex h-64 items-center justify-center rounded-lg border border-slate-100 bg-slate-50 text-sm text-slate-500"
        >
          Đang tải dữ liệu thống kê cảnh báo...
        </div>
      ) : isEmpty ? (
        <div
          role="status"
          aria-live="polite"
          className="flex h-64 items-center justify-center rounded-lg border border-dashed border-slate-200 bg-slate-50 text-sm text-slate-500"
        >
          Không có cảnh báo nào trong khoảng thời gian đã chọn.
        </div>
      ) : (
        <div className="h-72 w-full">
          <Bar data={chartData} options={chartOptions} />
        </div>
      )}
    </section>
  );
}
