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
  const [resultKey, setResultKey] = useState<string | null>(null);
  const [lastUpdatedKey, setLastUpdatedKey] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const inFlightRef = useRef<Promise<void> | null>(null);
  const requestIdRef = useRef<number>(0);
  const buildQueryRef = useRef(buildQuery);
  const requestKey = `${sourceMode ?? 'default'}:${filterKey}`;

  useEffect(() => {
    buildQueryRef.current = buildQuery;
  }, [buildQuery]);

  const load = useCallback(
    (clearPreviousData: boolean, abortPrevious: boolean): Promise<void> => {
      if (!abortPrevious && inFlightRef.current) {
        return inFlightRef.current;
      }

      if (abortPrevious) {
        abortRef.current?.abort();
      }
      const controller = new AbortController();
      abortRef.current = controller;

      const currentRequestId = ++requestIdRef.current;
      if (clearPreviousData) {
        setData(null);
      }
      setIsLoading(true);
      setError(null);

      const request = (async () => {
        try {
          const currentQuery = buildQueryRef.current();
          const result = await fetchAlertStatistics(
            currentQuery,
            controller.signal,
            sourceMode,
          );
          if (currentRequestId !== requestIdRef.current) return;
          setData(result);
          setResultKey(requestKey);
          const updatedAt = new Date().toISOString();
          setLastUpdated(updatedAt);
          setLastUpdatedKey(requestKey);
        } catch (err) {
          if (isAbortError(err)) return;
          if (currentRequestId !== requestIdRef.current) return;
          const message =
            err instanceof Error
              ? err.message
              : 'Không thể tải dữ liệu thống kê cảnh báo.';
          setError(message);
          setResultKey(requestKey);
        } finally {
          if (currentRequestId === requestIdRef.current) {
            setIsLoading(false);
            inFlightRef.current = null;
          }
        }
      })();
      inFlightRef.current = request;
      return request;
    },
    [requestKey, sourceMode],
  );

  useEffect(() => {
    let stopped = false;
    let pollTimer: number | null = null;

    const schedulePoll = () => {
      if (stopped || refreshIntervalMs <= 0) return;
      pollTimer = window.setTimeout(() => {
        void load(false, false).finally(() => {
          if (!stopped) schedulePoll();
        });
      }, refreshIntervalMs);
    };

    const initialTimer = window.setTimeout(() => {
      void load(true, true).finally(schedulePoll);
    }, 0);

    if (refreshIntervalMs <= 0) {
      return () => {
        stopped = true;
        window.clearTimeout(initialTimer);
        if (pollTimer !== null) window.clearTimeout(pollTimer);
        abortRef.current?.abort();
      };
    }

    return () => {
      stopped = true;
      window.clearTimeout(initialTimer);
      if (pollTimer !== null) window.clearTimeout(pollTimer);
      abortRef.current?.abort();
      inFlightRef.current = null;
    };
  }, [filterKey, load, refreshIntervalMs]);

  return {
    data: resultKey === requestKey ? data : null,
    isLoading: isLoading || resultKey !== requestKey,
    error: resultKey === requestKey ? error : null,
    lastUpdated: lastUpdatedKey === requestKey ? lastUpdated : null,
    refetch: () => {
      void load(false, true);
    },
  };
}
