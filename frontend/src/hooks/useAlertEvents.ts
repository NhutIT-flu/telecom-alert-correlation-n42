import { useCallback, useEffect, useRef, useState } from 'react';
import { AxiosError } from 'axios';
import { alertService, buildEventStreamUrl, fixtureAdapter, mapEventViewToAlertEvent } from '../services';
import { DEFAULT_FILTER_CRITERIA } from '../types';
import type { AlertEvent, EventView, FilterCriteria } from '../types';

export type DataSourceMode = 'api' | 'mock' | 'empty' | 'error';

export interface UseAlertEventsState {
  events: AlertEvent[];
  loading: boolean;
  error: string | null;
  sourceMode: DataSourceMode;
  activeSource: 'api' | 'mock';
  /** Bộ lọc đang chỉnh sửa trên UI */
  filterCriteria: FilterCriteria;
  /** Bộ lọc đang được áp dụng để truy vấn */
  appliedCriteria: FilterCriteria;
  /** Phân trang theo Cursor (N42-62 / TC-UI-003) */
  pageNumber: number;
  pageSize: number;
  hasNextPage: boolean;
  hasPrevPage: boolean;
  totalMatched: number | null;
  ssePaused: boolean;
}

export interface UseAlertEventsActions {
  setFilterCriteria: (criteria: FilterCriteria) => void;
  applyFilters: () => void;
  resetFilters: () => void;
  setPageSize: (size: number) => void;
  goToNextPage: () => void;
  goToPrevPage: () => void;
  setSourceMode: (mode: DataSourceMode) => void;
  retry: () => void;
  toggleSsePaused: () => void;
}

const DEFAULT_PAGE_SIZE = 5;

function isAbortError(err: unknown): boolean {
  if (err instanceof DOMException && err.name === 'AbortError') return true;
  if (err instanceof AxiosError && err.code === 'ERR_CANCELED') return true;
  if (err instanceof Error) {
    const cause = (err as Error & { cause?: unknown }).cause;
    if (cause instanceof DOMException && cause.name === 'AbortError') return true;
    if (cause instanceof AxiosError && cause.code === 'ERR_CANCELED') return true;
  }
  return false;
}

function isCursorFilterMismatchError(err: unknown): boolean {
  let current: unknown = err;
  while (current instanceof Error) {
    if (current instanceof AxiosError) {
      const detailCode = (current.response?.data as { detail?: { code?: string } } | undefined)
        ?.detail?.code;
      if (detailCode === 'CURSOR_FILTER_MISMATCH') return true;
    }
    current = (current as Error & { cause?: unknown }).cause;
  }
  return false;
}

/**
 * Custom Hook quản lý vòng đời truy vấn & phân trang Cursor cho bảng cảnh báo (Module M7).
 *
 * Đặc tả kỹ thuật (N42-34 / TC-UI-003 / TC-UI-006):
 * - Tách biệt hoàn toàn fetch logic khỏi UI component.
 * - Chống Race Condition / Out-of-order response bằng AbortController + requestIdRef.
 * - Phân trang Cursor ổn định: lưu lịch sử cursorStack để tiến/lùi trang không trùng lặp hoặc sót dòng.
 * - Thay thế 100% snapshot dữ liệu khi tải lại / retry (không merge dữ liệu cũ khi tập mới rỗng).
 * - Giữ nguyên bộ lọc hiện hành khi nhấn Retry.
 */
export function useAlertEvents(
  initialMode: DataSourceMode = import.meta.env.VITE_USE_MOCK === 'true' ? 'mock' : 'api'
): [UseAlertEventsState, UseAlertEventsActions] {
  const [events, setEvents] = useState<AlertEvent[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [sourceMode, setSourceModeState] = useState<DataSourceMode>(initialMode);
  const [activeSource, setActiveSource] = useState<'api' | 'mock'>(
    initialMode === 'api' ? 'api' : 'mock'
  );

  const [filterCriteria, setFilterCriteria] = useState<FilterCriteria>(DEFAULT_FILTER_CRITERIA);
  const [appliedCriteria, setAppliedCriteria] = useState<FilterCriteria>(DEFAULT_FILTER_CRITERIA);

  const [pageSize, setPageSizeState] = useState<number>(DEFAULT_PAGE_SIZE);
  const [currentCursor, setCurrentCursor] = useState<string | null>(null);
  const [cursorStack, setCursorStack] = useState<(string | null)[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasNextPage, setHasNextPage] = useState<boolean>(false);
  const [totalMatched, setTotalMatched] = useState<number | null>(null);
  const [reloadNonce, setReloadNonce] = useState<number>(0);
  const [ssePaused, setSsePaused] = useState<boolean>(false);
  const ssePausedRef = useRef<boolean>(false);

  const requestIdRef = useRef<number>(0);
  const abortControllerRef = useRef<AbortController | null>(null);
  const eventSourceRef = useRef<EventSource | null>(null);
  const seenKeysRef = useRef<Set<string>>(new Set());

  const lockTimeWindow = useCallback((criteria: FilterCriteria, mode: DataSourceMode): FilterCriteria => {
    if (mode !== 'api') {
      return criteria;
    }
    if (!criteria.startTime || !criteria.endTime) {
      const endDate = criteria.endTime ? new Date(criteria.endTime) : new Date();
      const validEndMs = Number.isNaN(endDate.getTime()) ? Date.now() : endDate.getTime();
      const resolvedEnd = criteria.endTime || new Date(validEndMs).toISOString();
      const resolvedStart =
        criteria.startTime || new Date(validEndMs - 24 * 60 * 60 * 1000).toISOString();
      return {
        ...criteria,
        startTime: resolvedStart,
        endTime: resolvedEnd,
      };
    }
    return criteria;
  }, []);

  const lockedCriteriaRef = useRef<FilterCriteria>(
    lockTimeWindow(DEFAULT_FILTER_CRITERIA, initialMode)
  );

  useEffect(() => {
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }

    const currentId = ++requestIdRef.current;

    const openLiveStream = (streamCursor: string | null | undefined) => {
      if (
        ssePausedRef.current ||
        typeof EventSource === 'undefined' ||
        controller.signal.aborted ||
        currentId !== requestIdRef.current ||
        sourceMode !== 'api' ||
        currentCursor !== null ||
        Boolean(appliedCriteria.endTime?.trim())
      ) {
        return;
      }

      const streamCriteria: FilterCriteria = {
        ...lockedCriteriaRef.current,
        endTime: '',
      };
      const streamUrl = buildEventStreamUrl(streamCriteria, streamCursor);
      const es = new EventSource(streamUrl);
      eventSourceRef.current = es;

      es.addEventListener('events', (msg) => {
        if (controller.signal.aborted || currentId !== requestIdRef.current) {
          return;
        }
        try {
          const payload = JSON.parse((msg as MessageEvent).data) as { items?: EventView[] };
          const incoming = (payload.items ?? []).map(mapEventViewToAlertEvent);
          if (incoming.length === 0) return;

          const fresh: AlertEvent[] = [];
          for (const item of incoming) {
            const key = `${item.id}::${item.received_at}`;
            if (!seenKeysRef.current.has(key)) {
              seenKeysRef.current.add(key);
              fresh.push(item);
            }
          }
          if (fresh.length === 0) return;

          // Đảo ngược thứ tự để event mới nhất nằm trên đầu Trang 1
          const newestFirst = [...fresh].reverse();
          setEvents((prev) => [...newestFirst, ...prev].slice(0, pageSize));
          setTotalMatched((prev) => (prev !== null ? prev + fresh.length : prev));
        } catch {
          // Bỏ qua frame JSON lỗi định dạng để không làm gián đoạn luồng SSE
        }
      });

      es.addEventListener('reset', () => {
        if (controller.signal.aborted || currentId !== requestIdRef.current) {
          return;
        }
        es.close();
        if (eventSourceRef.current === es) {
          eventSourceRef.current = null;
        }
        // Cursor hết hạn hoặc frame quá kích thước: tải lại snapshot Trang 1 từ REST
        setReloadNonce((n) => n + 1);
      });

      es.onerror = () => {
        if (es.readyState === EventSource.CLOSED && eventSourceRef.current === es) {
          eventSourceRef.current = null;
        }
      };
    };

    const runQuery = async () => {
      try {
        if (sourceMode === 'empty' || sourceMode === 'error') {
          const fixtureData = await fixtureAdapter.getEvents({
            mode: sourceMode,
            delayMs: 300,
          });
          if (controller.signal.aborted || currentId !== requestIdRef.current) return;
          setEvents(fixtureData);
          setNextCursor(null);
          setHasNextPage(false);
          setTotalMatched(fixtureData.length);
          setActiveSource('mock');
          setError(null);
          setLoading(false);
          return;
        }

        const result = await alertService.queryEvents({
          criteria: lockedCriteriaRef.current,
          limit: pageSize,
          cursor: currentCursor,
          signal: controller.signal,
          forceMock: sourceMode === 'mock',
        });

        if (controller.signal.aborted || currentId !== requestIdRef.current) return;

        // Thay thế hoàn toàn snapshot mới (không merge dữ liệu cũ)
        seenKeysRef.current = new Set(result.items.map((e) => `${e.id}::${e.received_at}`));
        setEvents(result.items);
        setNextCursor(result.nextCursor);
        setHasNextPage(result.hasMore);
        setTotalMatched(result.totalMatched);
        setActiveSource(result.source);
        setError(null);
        setLoading(false);

        if (result.source === 'api') {
          openLiveStream(result.streamCursor);
        }
      } catch (err: unknown) {
        if (controller.signal.aborted || isAbortError(err) || currentId !== requestIdRef.current) {
          return;
        }

        // Cursor không còn hợp lệ với bộ lọc hiện tại: giữ bộ lọc, bỏ lịch sử trang
        // và tải lại trang đầu thay vì retry cùng cursor đã bị API từ chối.
        if (currentCursor !== null && isCursorFilterMismatchError(err)) {
          setCurrentCursor(null);
          setCursorStack([]);
          setError(null);
          setLoading(true);
          return;
        }

        const message =
          err instanceof Error ? err.message : 'Lỗi không xác định khi truy vấn sự kiện.';
        setError(message);
        setLoading(false);
      }
    };

    void runQuery();

    return () => {
      controller.abort();
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      }
    };
  }, [appliedCriteria, currentCursor, pageSize, sourceMode, reloadNonce]);

  const applyFilters = useCallback(() => {
    setLoading(true);
    setError(null);
    lockedCriteriaRef.current = lockTimeWindow(filterCriteria, sourceMode);
    setAppliedCriteria(filterCriteria);
    setCurrentCursor(null);
    setCursorStack([]);
    setReloadNonce((n) => n + 1);
  }, [filterCriteria, lockTimeWindow, sourceMode]);

  const resetFilters = useCallback(() => {
    setLoading(true);
    setError(null);
    lockedCriteriaRef.current = lockTimeWindow(DEFAULT_FILTER_CRITERIA, sourceMode);
    setFilterCriteria(DEFAULT_FILTER_CRITERIA);
    setAppliedCriteria(DEFAULT_FILTER_CRITERIA);
    setCurrentCursor(null);
    setCursorStack([]);
    setReloadNonce((n) => n + 1);
  }, [lockTimeWindow, sourceMode]);

  const setPageSize = useCallback((size: number) => {
    if (loading) return;
    setLoading(true);
    setError(null);
    lockedCriteriaRef.current = lockTimeWindow(appliedCriteria, sourceMode);
    setPageSizeState(size);
    setCurrentCursor(null);
    setCursorStack([]);
    setReloadNonce((n) => n + 1);
  }, [appliedCriteria, loading, lockTimeWindow, sourceMode]);

  const goToNextPage = useCallback(() => {
    if (loading || !hasNextPage || !nextCursor) return;
    setLoading(true);
    setError(null);
    setCursorStack((prev) => [...prev, currentCursor]);
    setCurrentCursor(nextCursor);
  }, [currentCursor, hasNextPage, loading, nextCursor]);

  const goToPrevPage = useCallback(() => {
    if (loading || cursorStack.length === 0) return;
    const prevCursor = cursorStack[cursorStack.length - 1];
    setLoading(true);
    setError(null);
    setCursorStack((prev) => prev.slice(0, -1));
    setCurrentCursor(prevCursor ?? null);
  }, [cursorStack, loading]);

  const setSourceMode = useCallback((mode: DataSourceMode) => {
    setLoading(true);
    setError(null);

    let nextApplied = appliedCriteria;
    if (mode === 'api') {
      if (filterCriteria.severity && filterCriteria.severity.length > 1) {
        setFilterCriteria((prev) => ({ ...prev, severity: [] }));
      }
      if (appliedCriteria.severity && appliedCriteria.severity.length > 1) {
        nextApplied = { ...appliedCriteria, severity: [] };
        setAppliedCriteria(nextApplied);
      }
    }

    lockedCriteriaRef.current = lockTimeWindow(nextApplied, mode);
    setSourceModeState(mode);
    setCurrentCursor(null);
    setCursorStack([]);
    setReloadNonce((n) => n + 1);
  }, [appliedCriteria, filterCriteria.severity, lockTimeWindow]);

  const retry = useCallback(() => {
    // Giữ nguyên bộ lọc và con trỏ hiện hành khi thử lại
    setLoading(true);
    setError(null);
    setReloadNonce((n) => n + 1);
  }, []);

  const toggleSsePaused = useCallback(() => {
    setSsePaused((prev) => {
      const next = !prev;
      ssePausedRef.current = next;
      if (next && eventSourceRef.current) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      } else if (!next) {
        setReloadNonce((n) => n + 1);
      }
      return next;
    });
  }, []);

  return [
    {
      events,
      loading,
      error,
      sourceMode,
      activeSource,
      filterCriteria,
      appliedCriteria,
      pageNumber: cursorStack.length + 1,
      pageSize,
      hasNextPage,
      hasPrevPage: cursorStack.length > 0,
      totalMatched,
      ssePaused,
    },
    {
      setFilterCriteria,
      applyFilters,
      resetFilters,
      setPageSize,
      goToNextPage,
      goToPrevPage,
      setSourceMode,
      retry,
      toggleSsePaused,
    },
  ];
}
