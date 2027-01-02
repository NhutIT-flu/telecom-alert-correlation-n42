import { apiClient, classifyApiError } from '../services/api';
import type { DataSourceMode } from '../hooks/useAlertEvents';
import type {
  AlertStatisticsResponse,
  StatisticsQuery,
} from '../types/statistics';

export const STATISTICS_REQUEST_TIMEOUT_MS = 25_000;

/**
 * Gọi API thống kê cảnh báo theo hợp đồng OpenAPI review.2:
 * GET /api/v1/statistics/events?from=<UTC>&to=<UTC>&bucket=<bucket>
 *
 * Dùng apiClient để hưởng cấu hình withCredentials và interceptor 401/CSRF chung,
 * đồng thời áp dụng timeout riêng 25.000 ms theo quyết định GAP-06 (23/12/2026).
 */
export async function fetchAlertStatistics(
  query: StatisticsQuery,
  signal?: AbortSignal,
  _sourceMode?: DataSourceMode,
): Promise<AlertStatisticsResponse> {
  void _sourceMode;

  try {
    const response = await apiClient.get<AlertStatisticsResponse>(
      '/v1/statistics/events',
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
    const classified = classifyApiError(err, {
      timeoutMs: STATISTICS_REQUEST_TIMEOUT_MS,
    });
    if (classified.kind === 'canceled') {
      throw err;
    }
    throw new Error(classified.message, { cause: err });
  }
}
