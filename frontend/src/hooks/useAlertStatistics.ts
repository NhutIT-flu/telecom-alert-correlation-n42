import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchAlertStatistics } from '../api/statisticsApi';
import type { DataSourceMode } from './useAlertEvents';
import type {
  AlertStatisticsResponse,
  StatisticsQuery,
} from '../types/statistics';

interface UseAlertStatisticsOptions {
  filterKey: string;
  buildQuery: () => StatisticsQuery;
  sourceMode?: DataSourceMode;
  refreshIntervalMs?: number; // 0 để tắt tự động làm mới
}

interface UseAlertStatisticsResult {
  data: AlertStatisticsResponse | null;
  isLoading: boolean;
  error: string | null;
  lastUpdated: string | null;
  refetch: () => void;
}

function isAbortError(err: unknown): boolean {
  if (err instanceof DOMException && err.name === 'AbortError') return true;
  if (
    typeof err === 'object' &&
    err !== null &&
    'code' in err &&
    (err as { code?: string }).code === 'ERR_CANCELED'
  ) {
    return true;
  }
  return false;
}

export function useAlertStatistics({
  filterKey,
  buildQuery,
  sourceMode,
  refreshIntervalMs = 30_000,
}: UseAlertStatisticsOptions): UseAlertStatisticsResult {
  const [data, setData] = useState<AlertStatisticsResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const requestIdRef = useRef<number>(0);
  const buildQueryRef = useRef(buildQuery);

  useEffect(() => {
    buildQueryRef.current = buildQuery;
  }, [buildQuery]);

  const load = useCallback(
    async (clearPreviousData: boolean) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      const currentRequestId = ++requestIdRef.current;
      if (clearPreviousData) {
        setData(null);
      }
      setIsLoading(true);
      setError(null);

      try {
        const currentQuery = buildQueryRef.current();
        const result = await fetchAlertStatistics(
          currentQuery,
          controller.signal,
          sourceMode,
        );
        if (currentRequestId !== requestIdRef.current) return;
        setData(result);
        setLastUpdated(new Date().toISOString());
      } catch (err) {
        if (isAbortError(err)) return;
        if (currentRequestId !== requestIdRef.current) return;
        const message =
          err instanceof Error
            ? err.message
            : 'Không thể tải dữ liệu thống kê cảnh báo.';
        setError(message);
      } finally {
        if (currentRequestId === requestIdRef.current) {
          setIsLoading(false);
        }
      }
    },
    [sourceMode],
  );

  useEffect(() => {
    const initialTimer = window.setTimeout(() => {
      void load(true);
    }, 0);

    if (refreshIntervalMs <= 0) {
      return () => {
        window.clearTimeout(initialTimer);
        abortRef.current?.abort();
      };
    }

    const timer = window.setInterval(() => {
      void load(false);
    }, refreshIntervalMs);

    return () => {
      window.clearTimeout(initialTimer);
      window.clearInterval(timer);
      abortRef.current?.abort();
    };
  }, [filterKey, load, refreshIntervalMs]);

  return {
    data,
    isLoading,
    error,
    lastUpdated,
    refetch: () => {
      void load(false);
    },
  };
}
