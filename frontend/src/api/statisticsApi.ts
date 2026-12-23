import axios from 'axios';
import type { DataSourceMode } from '../hooks/useAlertEvents';
import type {
  AlertStatisticsResponse,
  StatisticsQuery,
} from '../types/statistics';
import { buildMockStatistics } from './mockStatistics';

const RAW_API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '';
const API_BASE_URL = RAW_API_BASE_URL.replace(/\/api\/?$/, '');
const USE_MOCK_STATISTICS =
  import.meta.env.VITE_USE_MOCK_STATISTICS === 'true' ||
  import.meta.env.VITE_USE_MOCK === 'true';
const STATISTICS_REQUEST_TIMEOUT_MS = 25_000;

/**
 * Gọi API thống kê cảnh báo theo hợp đồng OpenAPI review.2:
 * GET /api/v1/statistics/events?from=<UTC>&to=<UTC>&bucket=<bucket>
 */
export async function fetchAlertStatistics(
  query: StatisticsQuery,
  signal?: AbortSignal,
  sourceMode?: DataSourceMode,
): Promise<AlertStatisticsResponse> {
  const effectiveMode: DataSourceMode =
    sourceMode ?? (USE_MOCK_STATISTICS ? 'mock' : 'api');

  if (effectiveMode === 'error') {
    throw new Error('Mô phỏng lỗi tải dữ liệu thống kê (Error mode).');
  }

  if (effectiveMode === 'empty') {
    return {
      from: query.from,
      to: query.to,
      bucket: query.bucket,
      points: [],
      summary: {
        total: 0,
        CRITICAL: 0,
        MAJOR: 0,
        WARNING: 0,
        INFO: 0,
        DEBUG: 0,
        UNKNOWN: 0,
      },
    };
  }

  if (effectiveMode === 'mock') {
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(resolve, 250);
      if (signal) {
        signal.addEventListener(
          'abort',
          () => {
            clearTimeout(timer);
            reject(new DOMException('Aborted', 'AbortError'));
          },
          { once: true },
        );
      }
    });
    return buildMockStatistics(query);
  }

  try {
    const response = await axios.get<AlertStatisticsResponse>(
      `${API_BASE_URL}/api/v1/statistics/events`,
      {
        params: {
          from: query.from,
          to: query.to,
          bucket: query.bucket,
        },
        signal,
        timeout: STATISTICS_REQUEST_TIMEOUT_MS,
      },
    );

    return response.data;
  } catch (err) {
    if (axios.isAxiosError(err) && err.code === 'ECONNABORTED') {
      throw new Error('Yêu cầu thống kê quá thời gian chờ (25 giây). Vui lòng thử lại.', {
        cause: err,
      });
    }
    throw err;
  }
}
