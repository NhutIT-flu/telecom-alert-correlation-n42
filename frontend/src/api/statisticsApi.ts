import axios from 'axios';
import type {
  AlertStatisticsResponse,
  StatisticsQuery,
} from '../types/statistics';
import { buildMockStatistics } from './mockStatistics';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '';
const USE_MOCK_STATISTICS =
  import.meta.env.VITE_USE_MOCK_STATISTICS === 'true' ||
  import.meta.env.VITE_USE_MOCK === 'true';

/**
 * Gọi API thống kê cảnh báo theo hợp đồng OpenAPI review.2:
 * GET /api/v1/statistics/events?from=<UTC>&to=<UTC>&bucket=<bucket>
 */
export async function fetchAlertStatistics(
  query: StatisticsQuery,
  signal?: AbortSignal,
): Promise<AlertStatisticsResponse> {
  if (USE_MOCK_STATISTICS) {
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

  const response = await axios.get<AlertStatisticsResponse>(
    `${API_BASE_URL}/api/v1/statistics/events`,
    {
      params: {
        from: query.from,
        to: query.to,
        bucket: query.bucket,
      },
      signal,
    },
  );

  return response.data;
}
