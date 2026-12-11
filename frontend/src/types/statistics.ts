export type Severity =
  | 'CRITICAL'
  | 'MAJOR'
  | 'WARNING'
  | 'INFO'
  | 'DEBUG'
  | 'UNKNOWN';

export type StatisticsBucket = '1m' | '5m' | '15m' | '30m' | '1h' | '6h' | '12h' | '1d';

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
    bgColor: 'rgba(220, 38, 38, 0.85)',
  },
  MAJOR: {
    label: 'Lớn (MAJOR)',
    color: '#ED7D31',
    bgColor: 'rgba(237, 125, 49, 0.85)',
  },
  WARNING: {
    label: 'Cảnh báo (WARNING)',
    color: '#FFC000',
    bgColor: 'rgba(255, 192, 0, 0.85)',
  },
  INFO: {
    label: 'Thông tin (INFO)',
    color: '#5B9BD5',
    bgColor: 'rgba(91, 155, 213, 0.85)',
  },
  DEBUG: {
    label: 'Gỡ lỗi (DEBUG)',
    color: '#A5A5A5',
    bgColor: 'rgba(165, 165, 165, 0.85)',
  },
  UNKNOWN: {
    label: 'Không xác định (UNKNOWN)',
    color: '#cbd5e1',
    bgColor: 'rgba(203, 213, 225, 0.8)',
  },
};
