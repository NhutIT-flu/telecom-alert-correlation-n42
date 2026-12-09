export type Severity =
  | 'CRITICAL'
  | 'MAJOR'
  | 'WARNING'
  | 'INFO'
  | 'DEBUG'
  | 'UNKNOWN';

export type StatisticsBucket = '1m' | '5m' | '15m' | '1h' | '6h' | '1d';

export interface StatisticsQuery {
  from: string; // UTC ISO-8601 (Z hoặc +00:00), from < to
  to: string;   // UTC ISO-8601 (Z hoặc +00:00)
  bucket: StatisticsBucket;
}

export interface AlertStatisticsPoint {
  timestamp: string; // UTC ISO-8601 mốc đầu của bucket
  counts: Record<Severity, number>;
  total: number;
}

export interface AlertStatisticsResponse {
  from: string;
  to: string;
  bucket: StatisticsBucket;
  points: AlertStatisticsPoint[];
  summary: Record<Severity, number> & { total: number };
}

export const SEVERITY_ORDER: Severity[] = [
  'CRITICAL',
  'MAJOR',
  'WARNING',
  'INFO',
  'DEBUG',
  'UNKNOWN',
];

export const SEVERITY_META: Record<
  Severity,
  { label: string; color: string; bgColor: string }
> = {
  CRITICAL: {
    label: 'Nghiêm trọng (CRITICAL)',
    color: '#dc2626',
    bgColor: 'rgba(220, 38, 38, 0.75)',
  },
  MAJOR: {
    label: 'Lớn (MAJOR)',
    color: '#ea580c',
    bgColor: 'rgba(234, 88, 12, 0.75)',
  },
  WARNING: {
    label: 'Cảnh báo (WARNING)',
    color: '#ca8a04',
    bgColor: 'rgba(202, 138, 4, 0.75)',
  },
  INFO: {
    label: 'Thông tin (INFO)',
    color: '#2563eb',
    bgColor: 'rgba(37, 99, 235, 0.75)',
  },
  DEBUG: {
    label: 'Gỡ lỗi (DEBUG)',
    color: '#64748b',
    bgColor: 'rgba(100, 116, 139, 0.65)',
  },
  UNKNOWN: {
    label: 'Không xác định (UNKNOWN)',
    color: '#94a3b8',
    bgColor: 'rgba(148, 163, 184, 0.65)',
  },
};
