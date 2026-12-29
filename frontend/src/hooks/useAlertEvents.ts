import { useCallback, useEffect, useRef, useState } from 'react';
import { AxiosError } from 'axios';
import { alertService, buildEventStreamUrl, mapEventViewToAlertEvent, notifyUnauthorized } from '../services';
import { classifyApiError, type ApiErrorKind } from '../services/api';
import { DEFAULT_FILTER_CRITERIA } from '../types';
import type { AlertEvent, EventView, FilterCriteria } from '../types';

export type DataSourceMode = 'api';

export type SseConnectionStatus =
  | 'idle'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'disconnected'
  | 'paused';

export interface UseAlertEventsState {
  events: AlertEvent[];
  loading: boolean;
  error: string | null;
  errorKind: ApiErrorKind | null;
  errorStatus: number | null;
  sourceMode: DataSourceMode;
  activeSource: 'api';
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
  sseStatus: SseConnectionStatus;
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
const ALL_TIME_START_ISO = '2000-01-01T00:00:00.000Z';

function timestampNanoseconds(value: string): bigint | null {
  const fraction = /\.(\d{1,9})(?=Z|[+-]\d{2}:\d{2}$)/i.exec(value);
  const whole = fraction ? value.replace(fraction[0], '') : value;
  const ms = Date.parse(whole);
  if (!Number.isFinite(ms)) return null;
  return BigInt(ms) * 1_000_000n + BigInt((fraction?.[1] ?? '').padEnd(9, '0'));
}

function compareEventsByN4267(a: AlertEvent, b: AlertEvent): number {
  const aEff = timestampNanoseconds(a.event_timestamp || a.received_at) ?? 0n;
  const bEff = timestampNanoseconds(b.event_timestamp || b.received_at) ?? 0n;
  if (bEff !== aEff) return bEff > aEff ? 1 : -1;

  const aRec = timestampNanoseconds(a.received_at) ?? 0n;
  const bRec = timestampNanoseconds(b.received_at) ?? 0n;
  if (bRec !== aRec) return bRec > aRec ? 1 : -1;

  return b.id.localeCompare(a.id);
}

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
  initialMode: DataSourceMode = 'api'
): [UseAlertEventsState, UseAlertEventsActions] {
  const [events, setEvents] = useState<AlertEvent[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [errorKind, setErrorKind] = useState<ApiErrorKind | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const clearError = useCallback(() => {
    setError(null);
    setErrorKind(null);
    setErrorStatus(null);
  }, []);
  const [sourceMode, setSourceModeState] = useState<DataSourceMode>(initialMode);
  const [activeSource, setActiveSource] = useState<'api'>('api');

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
  const [sseStatus, setSseStatus] = useState<SseConnectionStatus>('idle');
  const ssePausedRef = useRef<boolean>(false);

  const requestIdRef = useRef<number>(0);
  const abortControllerRef = useRef<AbortController | null>(null);
  const eventSourceRef = useRef<EventSource | null>(null);
  const seenKeysRef = useRef<Set<string>>(new Set());
  const streamCursorRef = useRef<string | null>(null);
  const pendingPageSyncRef = useRef<boolean>(false);
  const pageSyncTimerRef = useRef<number | null>(null);
  const pageSyncAbortRef = useRef<AbortController | null>(null);
  const pageSyncPromiseRef = useRef<Promise<{ ok: boolean; nextCursor: string | null }> | null>(null);
  const isSyncingPage1Ref = useRef<boolean>(false);
  const sseBufferDuringSyncRef = useRef<AlertEvent[]>([]);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef<number>(0);

  const lockTimeWindow = useCallback((criteria: FilterCriteria, mode: DataSourceMode): FilterCriteria => {
    if (mode !== 'api') {
      return criteria;
    }
    if (!criteria.startTime || !criteria.endTime) {
      const endDate = criteria.endTime ? new Date(criteria.endTime) : new Date();
      const validEndMs = Number.isNaN(endDate.getTime()) ? Date.now() : endDate.getTime();
      const resolvedEnd = criteria.endTime || new Date(validEndMs).toISOString();
      const resolvedStart =
        criteria.startTime || ALL_TIME_START_ISO;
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

  const syncPage1Snapshot = useCallback(async (): Promise<{
    ok: boolean;
    nextCursor: string | null;
  }> => {
    pageSyncAbortRef.current?.abort();
    const syncController = new AbortController();
    pageSyncAbortRef.current = syncController;

    const baseCriteria = appliedCriteria;
    const syncedCriteria: FilterCriteria = baseCriteria.endTime?.trim()
      ? lockedCriteriaRef.current
      : {
          ...lockedCriteriaRef.current,
          endTime: new Date().toISOString(),
        };

    const run = (async (): Promise<{ ok: boolean; nextCursor: string | null }> => {
      try {
        for (let pass = 0; pass < 3; pass++) {
          const passCriteria: FilterCriteria = baseCriteria.endTime?.trim()
            ? syncedCriteria
            : {
                ...syncedCriteria,
                endTime: new Date().toISOString(),
              };

          isSyncingPage1Ref.current = true;
          sseBufferDuringSyncRef.current = [];

          const result = await alertService.queryEvents({
            criteria: passCriteria,
            limit: pageSize,
            cursor: null,
            signal: syncController.signal,
          });
          if (syncController.signal.aborted) {
            return { ok: false, nextCursor: null };
          }

          const buffered = sseBufferDuringSyncRef.current;
          const mergedMap = new Map<string, AlertEvent>();
          for (const item of result.items) {
            mergedMap.set(`${item.id}::${item.received_at}`, item);
          }
          let hasNewerBuffered = false;
          for (const item of buffered) {
            const key = `${item.id}::${item.received_at}`;
            if (!mergedMap.has(key)) {
              mergedMap.set(key, item);
              hasNewerBuffered = true;
            }
          }
          const mergedItems = Array.from(mergedMap.values())
            .sort(compareEventsByN4267)
            .slice(0, pageSize);

          const finalItems =
            hasNewerBuffered && pass === 2 ? result.items : mergedItems;

          lockedCriteriaRef.current = passCriteria;
          pendingPageSyncRef.current = hasNewerBuffered && pass < 2;
          seenKeysRef.current = new Set(finalItems.map((e) => `${e.id}::${e.received_at}`));
          setEvents(finalItems);
          setNextCursor(result.nextCursor);
          setHasNextPage(result.hasMore);
          setTotalMatched(
            result.totalMatched !== null
              ? result.totalMatched + (hasNewerBuffered && pass < 2 ? buffered.length : 0)
              : null
          );
          if (result.streamCursor) {
            streamCursorRef.current = result.streamCursor;
          }

          if (!hasNewerBuffered || pass === 2) {
            return { ok: true, nextCursor: result.nextCursor };
          }
        }
        return { ok: false, nextCursor: null };
      } catch {
        return { ok: false, nextCursor: null };
      } finally {
        if (pageSyncAbortRef.current === syncController) {
          isSyncingPage1Ref.current = false;
          sseBufferDuringSyncRef.current = [];
          pageSyncPromiseRef.current = null;
        }
      }
    })();

    pageSyncPromiseRef.current = run;
    return run;
  }, [appliedCriteria, pageSize]);

  useEffect(() => {
    abortControllerRef.current?.abort();
    pageSyncAbortRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    if (pageSyncTimerRef.current !== null) {
      window.clearTimeout(pageSyncTimerRef.current);
      pageSyncTimerRef.current = null;
    }
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    pendingPageSyncRef.current = false;

    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }

    const currentId = ++requestIdRef.current;

    const scheduleReconnect = () => {
      if (
        controller.signal.aborted ||
        currentId !== requestIdRef.current ||
        ssePausedRef.current ||
        sourceMode !== 'api' ||
        Boolean(appliedCriteria.endTime?.trim())
      ) {
        return;
      }
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
      }
      const attempt = reconnectAttemptRef.current;
      const delay = Math.min(15000, 2000 * Math.pow(2, attempt));
      reconnectAttemptRef.current = Math.min(attempt + 1, 4);
      reconnectTimerRef.current = window.setTimeout(() => {
        reconnectTimerRef.current = null;
        if (controller.signal.aborted || currentId !== requestIdRef.current || ssePausedRef.current) {
          return;
        }
        setSseStatus('reconnecting');
        setReloadNonce((n) => n + 1);
      }, delay);
    };

    const openLiveStream = (streamCursor: string | null | undefined) => {
      if (
        ssePausedRef.current ||
        typeof EventSource === 'undefined' ||
        controller.signal.aborted ||
        currentId !== requestIdRef.current ||
        sourceMode !== 'api' ||
        Boolean(appliedCriteria.endTime?.trim())
      ) {
        return;
      }

      const effectiveCursor = streamCursor ?? streamCursorRef.current;
      setSseStatus(reconnectAttemptRef.current > 0 ? 'reconnecting' : 'connecting');

      const streamCriteria: FilterCriteria = {
        ...lockedCriteriaRef.current,
        endTime: '',
      };
      const streamUrl = buildEventStreamUrl(streamCriteria, effectiveCursor);
      const es = new EventSource(streamUrl);
      eventSourceRef.current = es;

      es.addEventListener('ready', (msg) => {
        if (controller.signal.aborted || currentId !== requestIdRef.current) {
          return;
        }
        reconnectAttemptRef.current = 0;
        setSseStatus('connected');
        try {
          const payload = JSON.parse((msg as MessageEvent).data) as { cursor?: string };
          if (payload.cursor) streamCursorRef.current = payload.cursor;
        } catch {
          // Bỏ qua frame ready không phải JSON
        }
      });

      es.addEventListener('events', (msg) => {
        if (controller.signal.aborted || currentId !== requestIdRef.current) {
          return;
        }
        reconnectAttemptRef.current = 0;
        setSseStatus('connected');
        const messageEvent = msg as MessageEvent;
        if (messageEvent.lastEventId) {
          streamCursorRef.current = messageEvent.lastEventId;
        }
        try {
          const payload = JSON.parse(messageEvent.data) as { items?: EventView[] };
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

          if (isSyncingPage1Ref.current) {
            sseBufferDuringSyncRef.current.push(...fresh);
          }

          // Trang sau phải lấy lại dữ liệu theo ranh giới cursor mới của các trang trước.
          if (currentCursor !== null) {
            pageSyncAbortRef.current?.abort();
            if (pageSyncTimerRef.current !== null) window.clearTimeout(pageSyncTimerRef.current);
            pageSyncTimerRef.current = window.setTimeout(() => {
              pageSyncTimerRef.current = null;
              const syncController = new AbortController();
              pageSyncAbortRef.current = syncController;
              const criteria = appliedCriteria.endTime?.trim()
                ? lockedCriteriaRef.current
                : { ...lockedCriteriaRef.current, endTime: new Date().toISOString() };
              void (async () => {
                try {
                  const cursors: (string | null)[] = [null];
                  let cursor: string | null = null;
                  let result;
                  for (let page = 0; page <= cursorStack.length; page++) {
                    result = await alertService.queryEvents({
                      criteria, limit: pageSize, cursor, signal: syncController.signal,
                    });
                    if (syncController.signal.aborted || controller.signal.aborted) return;
                    if (page < cursorStack.length) {
                      if (!result.nextCursor) return;
                      cursor = result.nextCursor;
                      cursors.push(cursor);
                    }
                  }
                  if (!result) return;
                  lockedCriteriaRef.current = criteria;
                  setCursorStack(cursors.slice(0, -1));
                  setNextCursor(result.nextCursor);
                  setHasNextPage(result.hasMore);
                  setTotalMatched(result.totalMatched);
                  setEvents(result.items);
                  if (cursor !== currentCursor) setCurrentCursor(cursor);
                } catch {
                  // Giữ trang hiện tại nếu đồng bộ thất bại. Lần cập nhật tiếp theo sẽ thử lại.
                }
              })();
            }, 350);
            return;
          }

          // Sắp xếp lại đúng thứ tự chuẩn REST N42-67 (effective_ts DESC, received_at DESC, id DESC)
          setEvents((prev) => [...fresh, ...prev].sort(compareEventsByN4267).slice(0, pageSize));
          setTotalMatched((prev) => (prev !== null ? prev + fresh.length : prev));

          // Đồng bộ lại cursor và ranh giới phân trang với REST N42-67 (tránh mất bản ghi khi sang Trang 2)
          pendingPageSyncRef.current = true;
          if (pageSyncTimerRef.current !== null) {
            window.clearTimeout(pageSyncTimerRef.current);
          }
          pageSyncTimerRef.current = window.setTimeout(() => {
            pageSyncTimerRef.current = null;
            if (!controller.signal.aborted && currentId === requestIdRef.current) {
              void syncPage1Snapshot();
            }
          }, 350);
        } catch {
          // Bỏ qua frame JSON lỗi định dạng để không làm gián đoạn luồng SSE
        }
      });

      es.addEventListener('reset', (msg) => {
        if (controller.signal.aborted || currentId !== requestIdRef.current) {
          return;
        }
        es.close();
        if (eventSourceRef.current === es) {
          eventSourceRef.current = null;
        }
        streamCursorRef.current = null;

        let resetCode = '';
        try {
          const payload = JSON.parse((msg as MessageEvent).data) as { code?: string };
          resetCode = typeof payload.code === 'string' ? payload.code : '';
        } catch {
          // Bỏ qua frame reset không phải JSON
        }

        if (resetCode === 'AUTH_EXPIRED' || resetCode === 'LOGIN_REQUIRED') {
          setSseStatus('disconnected');
          notifyUnauthorized(resetCode);
          return;
        }

        setSseStatus('reconnecting');
        // Cursor hết hạn hoặc frame quá kích thước: tải lại snapshot Trang 1 từ REST
        setReloadNonce((n) => n + 1);
      });

      es.onerror = () => {
        if (controller.signal.aborted || currentId !== requestIdRef.current || ssePausedRef.current) {
          return;
        }
        if (es.readyState === EventSource.CONNECTING) {
          setSseStatus('reconnecting');
          return;
        }
        if (es.readyState === EventSource.CLOSED) {
          es.close();
          if (eventSourceRef.current === es) {
            eventSourceRef.current = null;
          }
          setSseStatus('disconnected');
          scheduleReconnect();
        }
      };
    };

    const runQuery = async () => {
      try {
        const result = await alertService.queryEvents({
          criteria: lockedCriteriaRef.current,
          limit: pageSize,
          cursor: currentCursor,
          signal: controller.signal,
        });

        if (controller.signal.aborted || currentId !== requestIdRef.current) return;

        // Thay thế hoàn toàn snapshot mới (không merge dữ liệu cũ)
        seenKeysRef.current = new Set(result.items.map((e) => `${e.id}::${e.received_at}`));
        setEvents(result.items);
        setNextCursor(result.nextCursor);
        setHasNextPage(result.hasMore);
        setTotalMatched(result.totalMatched);
        setActiveSource(result.source);
        clearError();
        setLoading(false);

        if (result.source === 'api') {
          if (result.streamCursor) {
            streamCursorRef.current = result.streamCursor;
          }
          openLiveStream(result.streamCursor ?? streamCursorRef.current);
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
          clearError();
          setLoading(true);
          return;
        }

        seenKeysRef.current.clear();
        setEvents([]);
        setNextCursor(null);
        setHasNextPage(false);
        setTotalMatched(null);
        const classified = classifyApiError(err);
        setError(classified.message);
        setErrorKind(classified.kind);
        setErrorStatus(classified.status ?? null);
        setLoading(false);
      }
    };

    void runQuery();

    return () => {
      controller.abort();
      pageSyncAbortRef.current?.abort();
      if (pageSyncTimerRef.current !== null) {
        window.clearTimeout(pageSyncTimerRef.current);
        pageSyncTimerRef.current = null;
      }
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      }
    };
  }, [appliedCriteria, currentCursor, cursorStack.length, pageSize, sourceMode, reloadNonce, syncPage1Snapshot, clearError]);

  const applyFilters = useCallback(() => {
    setLoading(true);
    clearError();
    seenKeysRef.current.clear();
    setEvents([]);
    setNextCursor(null);
    setHasNextPage(false);
    setTotalMatched(null);
    streamCursorRef.current = null;
    reconnectAttemptRef.current = 0;
    lockedCriteriaRef.current = lockTimeWindow(filterCriteria, sourceMode);
    setAppliedCriteria(filterCriteria);
    setCurrentCursor(null);
    setCursorStack([]);
    setReloadNonce((n) => n + 1);
  }, [filterCriteria, lockTimeWindow, sourceMode, clearError]);

  const resetFilters = useCallback(() => {
    setLoading(true);
    clearError();
    seenKeysRef.current.clear();
    setEvents([]);
    setNextCursor(null);
    setHasNextPage(false);
    setTotalMatched(null);
    streamCursorRef.current = null;
    reconnectAttemptRef.current = 0;
    lockedCriteriaRef.current = lockTimeWindow(DEFAULT_FILTER_CRITERIA, sourceMode);
    setFilterCriteria(DEFAULT_FILTER_CRITERIA);
    setAppliedCriteria(DEFAULT_FILTER_CRITERIA);
    setCurrentCursor(null);
    setCursorStack([]);
    setReloadNonce((n) => n + 1);
  }, [lockTimeWindow, sourceMode, clearError]);

  const setPageSize = useCallback((size: number) => {
    if (loading) return;
    setLoading(true);
    clearError();
    seenKeysRef.current.clear();
    setEvents([]);
    setNextCursor(null);
    setHasNextPage(false);
    setTotalMatched(null);
    streamCursorRef.current = null;
    reconnectAttemptRef.current = 0;
    lockedCriteriaRef.current = lockTimeWindow(appliedCriteria, sourceMode);
    setPageSizeState(size);
    setCurrentCursor(null);
    setCursorStack([]);
    setReloadNonce((n) => n + 1);
  }, [appliedCriteria, loading, lockTimeWindow, sourceMode, clearError]);

  const goToNextPage = useCallback(() => {
    if (loading || !hasNextPage || !nextCursor) return;
    if (currentCursor === null && (pendingPageSyncRef.current || pageSyncPromiseRef.current !== null)) {
      if (pageSyncTimerRef.current !== null) {
        window.clearTimeout(pageSyncTimerRef.current);
        pageSyncTimerRef.current = null;
      }
      setLoading(true);
      clearError();
      const activeSync = pageSyncPromiseRef.current ?? syncPage1Snapshot();
      void activeSync.then((syncResult) => {
        if (!syncResult.ok) {
          setError('Không thể đồng bộ con trỏ phân trang mới nhất từ API. Vui lòng thử lại.');
          setErrorKind('unknown');
          setErrorStatus(null);
          setLoading(false);
          return;
        }
        if (!syncResult.nextCursor) {
          setLoading(false);
          return;
        }
        setCursorStack((prev) => [...prev, null]);
        setCurrentCursor(syncResult.nextCursor);
      });
      return;
    }
    setLoading(true);
    clearError();
    setCursorStack((prev) => [...prev, currentCursor]);
    setCurrentCursor(nextCursor);
  }, [currentCursor, hasNextPage, loading, nextCursor, syncPage1Snapshot, clearError]);

  const goToPrevPage = useCallback(() => {
    if (loading || cursorStack.length === 0) return;
    const prevCursor = cursorStack[cursorStack.length - 1];
    setLoading(true);
    clearError();
    setCursorStack((prev) => prev.slice(0, -1));
    setCurrentCursor(prevCursor ?? null);
  }, [cursorStack, loading, clearError]);

  const setSourceMode = useCallback((mode: DataSourceMode) => {
    setLoading(true);
    clearError();
    streamCursorRef.current = null;
    reconnectAttemptRef.current = 0;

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
  }, [appliedCriteria, filterCriteria.severity, lockTimeWindow, clearError]);

  const retry = useCallback(() => {
    // Giữ nguyên bộ lọc và con trỏ hiện hành khi thử lại
    setLoading(true);
    clearError();
    setReloadNonce((n) => n + 1);
  }, [clearError]);

  const toggleSsePaused = useCallback(() => {
    setSsePaused((prev) => {
      const next = !prev;
      ssePausedRef.current = next;
      if (next) {
        if (reconnectTimerRef.current !== null) {
          window.clearTimeout(reconnectTimerRef.current);
          reconnectTimerRef.current = null;
        }
        if (eventSourceRef.current) {
          eventSourceRef.current.close();
          eventSourceRef.current = null;
        }
        setSseStatus('paused');
      } else {
        reconnectAttemptRef.current = 0;
        setSseStatus('connecting');
        setReloadNonce((n) => n + 1);
      }
      return next;
    });
  }, []);

  const effectiveSseStatus: SseConnectionStatus =
    sourceMode !== 'api' || Boolean(appliedCriteria.endTime?.trim())
      ? 'idle'
      : ssePaused
        ? 'paused'
        : sseStatus;

  return [
    {
      events,
      loading,
      error,
      errorKind,
      errorStatus,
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
      sseStatus: effectiveSseStatus,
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
