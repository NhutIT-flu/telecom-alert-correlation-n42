import axios from 'axios';
import type { DataSourceMode } from '../hooks/useAlertEvents';
import type {
  AlertStatisticsResponse,
  StatisticsQuery,
} from '../types/statistics';

const RAW_API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '';
const API_BASE_URL = RAW_API_BASE_URL.replace(/\/api\/?$/, '');
const STATISTICS_REQUEST_TIMEOUT_MS = 25_000;

/**
 * Gọi API thống kê cảnh báo theo hợp đồng OpenAPI review.2:
 * GET /api/v1/statistics/events?from=<UTC>&to=<UTC>&bucket=<bucket>
 */
export async function fetchAlertStatistics(
  query: StatisticsQuery,
  signal?: AbortSignal,
  _sourceMode?: DataSourceMode,
): Promise<AlertStatisticsResponse> {
  void _sourceMode;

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
