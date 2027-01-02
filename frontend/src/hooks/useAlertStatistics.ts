import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchAlertStatistics,
  STATISTICS_REQUEST_TIMEOUT_MS,
} from '../api/statisticsApi';
import { classifyApiError, type ApiErrorKind } from '../services/api';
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
  errorKind: ApiErrorKind | null;
  errorStatus: number | null;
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
  const [errorKind, setErrorKind] = useState<ApiErrorKind | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [lastUpdated, setLastUpdated] = useState<string | null>(null);
  const [resultKey, setResultKey] = useState<string | null>(null);
  const [lastUpdatedKey, setLastUpdatedKey] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  const abortRef = useRef<AbortController | null>(null);
  const inFlightRef = useRef<Promise<boolean> | null>(null);
  const requestIdRef = useRef<number>(0);
  const buildQueryRef = useRef(buildQuery);
  const requestKey = `${sourceMode ?? 'default'}:${filterKey}`;

  useEffect(() => {
    buildQueryRef.current = buildQuery;
  }, [buildQuery]);

  const load = useCallback(
    (clearPreviousData: boolean, abortPrevious: boolean): Promise<boolean> => {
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
      setErrorKind(null);
      setErrorStatus(null);

      const request = (async () => {
        try {
          const currentQuery = buildQueryRef.current();
          const result = await fetchAlertStatistics(
            currentQuery,
            controller.signal,
            sourceMode,
          );
          if (controller.signal.aborted || currentRequestId !== requestIdRef.current) return false;
          setData(result);
          setResultKey(requestKey);
          const updatedAt = new Date().toISOString();
          setLastUpdated(updatedAt);
          setLastUpdatedKey(requestKey);
          return true;
        } catch (err) {
          if (controller.signal.aborted || isAbortError(err)) return false;
          if (currentRequestId !== requestIdRef.current) return false;
          const classified = classifyApiError(err, {
            timeoutMs: STATISTICS_REQUEST_TIMEOUT_MS,
          });
          setData(null);
          setError(classified.message);
          setErrorKind(classified.kind);
          setErrorStatus(classified.status ?? null);
          setResultKey(requestKey);
          return false;
        } finally {
          if (!controller.signal.aborted && currentRequestId === requestIdRef.current) {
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

    const schedulePoll = (startedAt: number) => {
      if (stopped || refreshIntervalMs <= 0) return;
      const elapsed = Date.now() - startedAt;
      const delay = Math.max(0, refreshIntervalMs - elapsed);
      pollTimer = window.setTimeout(() => {
        const nextStartedAt = Date.now();
        void load(false, false).then((success) => {
          if (success && !stopped) schedulePoll(nextStartedAt);
        });
      }, delay);
    };

    const initialTimer = window.setTimeout(() => {
      const startedAt = Date.now();
      void load(true, true).then((success) => {
        if (success) schedulePoll(startedAt);
      });
    }, 0);

    return () => {
      stopped = true;
      window.clearTimeout(initialTimer);
      if (pollTimer !== null) window.clearTimeout(pollTimer);
      abortRef.current?.abort();
      inFlightRef.current = null;
    };
  }, [filterKey, load, refreshIntervalMs, reloadNonce]);

  const refetch = useCallback(() => setReloadNonce((nonce) => nonce + 1), []);

  return {
    data: resultKey === requestKey ? data : null,
    isLoading: isLoading || resultKey !== requestKey,
    error: resultKey === requestKey ? error : null,
    errorKind: resultKey === requestKey ? errorKind : null,
    errorStatus: resultKey === requestKey ? errorStatus : null,
    lastUpdated: lastUpdatedKey === requestKey ? lastUpdated : null,
    refetch,
  };
}
