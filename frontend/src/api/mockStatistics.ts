import type {
  AlertStatisticsPoint,
  AlertStatisticsResponse,
  Severity,
  StatisticsBucket,
  StatisticsQuery,
} from '../types/statistics';

const BUCKET_MS: Record<StatisticsBucket, number> = {
  '1m': 60_000,
  '5m': 5 * 60_000,
  '15m': 15 * 60_000,
  '30m': 30 * 60_000,
  '1h': 60 * 60_000,
  '6h': 6 * 60 * 60_000,
  '12h': 12 * 60 * 60_000,
  '1d': 24 * 60 * 60_000,
};

const EMPTY_COUNTS: Record<Severity, number> = {
  CRITICAL: 0,
  MAJOR: 0,
  WARNING: 0,
  INFO: 0,
  DEBUG: 0,
  UNKNOWN: 0,
};

/**
 * Tạo dữ liệu thống kê giả lập tuân thủ hợp đồng OpenAPI review.2
 * (dùng khi N42-39 chưa triển khai xong).
 */
export function buildMockStatistics(
  query: StatisticsQuery,
): AlertStatisticsResponse {
  const fromMs = Date.parse(query.from);
  const toMs = Date.parse(query.to);
  const stepMs = BUCKET_MS[query.bucket] ?? BUCKET_MS['5m'];

  const points: AlertStatisticsPoint[] = [];
  const summary: Record<Severity, number> & { total: number } = {
    ...EMPTY_COUNTS,
    total: 0,
  };

  if (Number.isNaN(fromMs) || Number.isNaN(toMs) || fromMs >= toMs) {
    return {
      from: query.from,
      to: query.to,
      bucket: query.bucket,
      points: [],
      summary,
    };
  }

  // Giới hạn tối đa 60 điểm để giữ UI mượt khi mock
  const maxPoints = 60;
  const rawSteps = Math.ceil((toMs - fromMs) / stepMs);
  const effectiveStepMs =
    rawSteps > maxPoints ? Math.ceil((toMs - fromMs) / maxPoints) : stepMs;

  let cursor = fromMs;
  let idx = 0;
  while (cursor < toMs) {
    const seed = (idx * 7 + Math.floor(cursor / 60_000)) % 17;
    const counts: Record<Severity, number> = {
      CRITICAL: seed % 5 === 0 ? 2 : seed % 3 === 0 ? 1 : 0,
      MAJOR: (seed % 4) + 1,
      WARNING: (seed % 6) + 2,
      INFO: (seed % 8) + 3,
      DEBUG: seed % 3,
      UNKNOWN: seed % 7 === 0 ? 1 : 0,
    };

    const total =
      counts.CRITICAL +
      counts.MAJOR +
      counts.WARNING +
      counts.INFO +
      counts.DEBUG +
      counts.UNKNOWN;

    points.push({
      timestamp: new Date(cursor).toISOString(),
      counts,
      total,
    });

    summary.CRITICAL += counts.CRITICAL;
    summary.MAJOR += counts.MAJOR;
    summary.WARNING += counts.WARNING;
    summary.INFO += counts.INFO;
    summary.DEBUG += counts.DEBUG;
    summary.UNKNOWN += counts.UNKNOWN;
    summary.total += total;

    cursor += effectiveStepMs;
    idx += 1;
  }

  return {
    from: query.from,
    to: query.to,
    bucket: query.bucket,
    points,
    summary,
  };
}
