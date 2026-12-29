import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Download,
  Layers,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Server,
} from 'lucide-react';
import type {
  AlertSignalStatus,
  AlertWorkflowStatus,
  CorrelationAlert,
  RestPollingInterval,
  TimestampPair,
} from '../types/correlation';
import type { AlertQueryParams } from '../services/correlationAlertService';
import { correlationAlertService, exportAlertsToCsv, notifyUnauthorized } from '../services';
import { AlertCorrelationDetail } from '../components/incident/AlertCorrelationDetail';
import { SeverityBadge } from '../components/common';
import {
  classifyRestError,
  formatTimestampPair,
  mapAlertSummary,
} from '../utils/correlationMapper';

type SignalFilter = 'all' | AlertSignalStatus;
type WorkflowFilter = 'all' | AlertWorkflowStatus;
type SseStatus = 'connecting' | 'connected' | 'reconnecting' | 'disconnected' | 'paused';

interface RemovedAlertEntry {
  id: string;
  state_version: number;
}

interface AlertVersionState {
  version: number;
  removed: boolean;
}

const SIGNAL_BADGE: Record<string, string> = {
  active: 'bg-rose-500/20 text-rose-300 border-rose-500/30',
  recovered: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/30',
};

const WORKFLOW_BADGE: Record<string, string> = {
  new: 'bg-amber-500/20 text-amber-300 border-amber-500/30',
  acknowledged: 'bg-cyan-500/20 text-cyan-300 border-cyan-500/30',
  closed: 'bg-slate-700/60 text-slate-300 border-slate-600',
};

const POLLING_MS_MAP: Record<Exclude<RestPollingInterval, 'off'>, number> = {
  '10s': 10000,
  '15s': 15000,
  '30s': 30000,
};

export const CorrelationAlertsPage: React.FC = () => {
  const [alerts, setAlerts] = useState<CorrelationAlert[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(false);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [exportingCsv, setExportingCsv] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [signalFilter, setSignalFilter] = useState<SignalFilter>('all');
  const [workflowFilter, setWorkflowFilter] = useState<WorkflowFilter>('all');
  const [hostnameInput, setHostnameInput] = useState<string>('');
  const [ruleKeyInput, setRuleKeyInput] = useState<string>('');
  const [appliedHostname, setAppliedHostname] = useState<string>('');
  const [appliedRuleKey, setAppliedRuleKey] = useState<string>('');
  const [ssePaused, setSsePaused] = useState<boolean>(false);
  const [sseStatus, setSseStatus] = useState<SseStatus>('connecting');
  const [pollingInterval, setPollingInterval] = useState<RestPollingInterval>('off');
  const [lastRestSync, setLastRestSync] = useState<TimestampPair | null>(null);
  const [selectedAlert, setSelectedAlert] = useState<CorrelationAlert | null>(null);

  const eventSourceRef = useRef<EventSource | null>(null);
  const streamCursorRef = useRef<string | null>(null);
  const loadSeqRef = useRef<number>(0);
  const activeLoadAbortRef = useRef<AbortController | null>(null);
  const loadMoreAbortRef = useRef<AbortController | null>(null);
  const exportAbortRef = useRef<AbortController | null>(null);
  const cursorSyncAbortRef = useRef<AbortController | null>(null);
  const cursorSyncTimerRef = useRef<number | null>(null);
  const cursorSyncPromiseRef = useRef<Promise<{
    ok: boolean;
    nextCursor: string | null;
    hasMore: boolean;
  }> | null>(null);
  const pendingCursorSyncRef = useRef<boolean>(false);
  const hasMoreRef = useRef<boolean>(false);
  const loadedPageCountRef = useRef<number>(1);
  const isFetchingAlertsRef = useRef<boolean>(false);
  const isCursorSyncingRef = useRef<boolean>(false);
  const sseUpsertsDuringCursorSyncRef = useRef<Map<string, CorrelationAlert>>(new Map());
  const sseRemovedDuringCursorSyncRef = useRef<Map<string, number>>(new Map());
  const sseUpsertsDuringFetchRef = useRef<Map<string, CorrelationAlert>>(new Map());
  const sseRemovedDuringFetchRef = useRef<Map<string, number>>(new Map());
  const alertVersionStateRef = useRef<Map<string, AlertVersionState>>(new Map());

  const apiFilters = useMemo<Omit<AlertQueryParams, 'limit' | 'cursor'>>(() => {
    const filters: Omit<AlertQueryParams, 'limit' | 'cursor'> = {};
    if (signalFilter !== 'all') filters.signal_status = signalFilter;
    if (workflowFilter !== 'all') filters.workflow_status = workflowFilter;
    if (appliedHostname.trim()) filters.hostname = appliedHostname.trim();
    if (appliedRuleKey.trim()) filters.rule_key = appliedRuleKey.trim();
    return filters;
  }, [appliedHostname, appliedRuleKey, signalFilter, workflowFilter]);

  const applyAlertStreamDelta = useCallback(
    (incoming: CorrelationAlert[], removedEntries: RemovedAlertEntry[] = []) => {
      if (!incoming.length && !removedEntries.length) return;

      const latestIncoming = new Map<string, CorrelationAlert>();
      for (const item of incoming) {
        const previous = latestIncoming.get(item.id);
        if (!previous || item.state_version > previous.state_version) {
          latestIncoming.set(item.id, item);
        }
      }

      const latestRemoved = new Map<string, RemovedAlertEntry>();
      for (const entry of removedEntries) {
        if (!entry.id || typeof entry.state_version !== 'number') continue;
        const previous = latestRemoved.get(entry.id);
        if (!previous || entry.state_version > previous.state_version) {
          latestRemoved.set(entry.id, entry);
        }
      }

      const effectiveRemovedIds = new Set<string>();
      for (const entry of latestRemoved.values()) {
        const upsert = latestIncoming.get(entry.id);
        if (upsert && upsert.state_version > entry.state_version) continue;
        const prevState = alertVersionStateRef.current.get(entry.id);
        if (prevState !== undefined && entry.state_version < prevState.version) {
          // Bỏ qua tín hiệu removed cũ hơn phiên bản đã biết
          continue;
        }
        const nextVersion = Math.max(entry.state_version, prevState?.version ?? 0);
        alertVersionStateRef.current.set(entry.id, {
          version: nextVersion,
          removed: true,
        });
        effectiveRemovedIds.add(entry.id);

        if (isFetchingAlertsRef.current) {
          const prevRemovedVer = sseRemovedDuringFetchRef.current.get(entry.id);
          if (prevRemovedVer === undefined || entry.state_version >= prevRemovedVer) {
            sseRemovedDuringFetchRef.current.set(entry.id, entry.state_version);
          }
          sseUpsertsDuringFetchRef.current.delete(entry.id);
        }
        if (isCursorSyncingRef.current) {
          const prevSyncRemovedVer = sseRemovedDuringCursorSyncRef.current.get(entry.id);
          if (prevSyncRemovedVer === undefined || entry.state_version >= prevSyncRemovedVer) {
            sseRemovedDuringCursorSyncRef.current.set(entry.id, entry.state_version);
          }
          sseUpsertsDuringCursorSyncRef.current.delete(entry.id);
        }
      }

      const incomingById = new Map<string, CorrelationAlert>();
      for (const item of latestIncoming.values()) {
        if (effectiveRemovedIds.has(item.id)) continue;
        const prevState = alertVersionStateRef.current.get(item.id);
        if (prevState) {
          if (item.state_version < prevState.version) {
            // Bỏ qua bản tin cũ hơn phiên bản hiện tại
            continue;
          }
          if (prevState.removed && item.state_version <= prevState.version) {
            // Tránh làm cảnh báo đã loại bỏ xuất hiện trở lại
            continue;
          }
        }
        alertVersionStateRef.current.set(item.id, {
          version: item.state_version,
          removed: false,
        });
        incomingById.set(item.id, item);

        if (isFetchingAlertsRef.current) {
          sseRemovedDuringFetchRef.current.delete(item.id);
          const queued = sseUpsertsDuringFetchRef.current.get(item.id);
          if (!queued || item.state_version >= queued.state_version) {
            sseUpsertsDuringFetchRef.current.set(item.id, item);
          }
        }
        if (isCursorSyncingRef.current) {
          sseRemovedDuringCursorSyncRef.current.delete(item.id);
          const syncQueued = sseUpsertsDuringCursorSyncRef.current.get(item.id);
          if (!syncQueued || item.state_version >= syncQueued.state_version) {
            sseUpsertsDuringCursorSyncRef.current.set(item.id, item);
          }
        }
      }

      if (!effectiveRemovedIds.size && !incomingById.size) return;

      setAlerts((prev) => {
        const map = new Map(prev.map((item) => [item.id, item]));
        for (const id of effectiveRemovedIds) {
          map.delete(id);
        }
        for (const [id, item] of incomingById.entries()) {
          const existing = map.get(id);
          if (!existing || item.state_version >= existing.state_version) {
            map.set(id, item);
          }
        }
        return Array.from(map.values()).sort(
          (a, b) => new Date(b.last_seen).getTime() - new Date(a.last_seen).getTime()
        );
      });

      setSelectedAlert((prev) => {
        if (!prev) return prev;
        if (effectiveRemovedIds.has(prev.id)) return null;
        const nextItem = incomingById.get(prev.id);
        return nextItem && nextItem.state_version >= prev.state_version ? nextItem : prev;
      });
    },
    []
  );

  const loadAlerts = useCallback(
    async (
      signal?: AbortSignal,
      options: { resetVersionState?: boolean } = {}
    ): Promise<boolean> => {
      activeLoadAbortRef.current?.abort();
      loadMoreAbortRef.current?.abort();
      loadMoreAbortRef.current = null;
      exportAbortRef.current?.abort();
      exportAbortRef.current = null;
      cursorSyncAbortRef.current?.abort();
      cursorSyncAbortRef.current = null;
      if (cursorSyncTimerRef.current !== null) {
        window.clearTimeout(cursorSyncTimerRef.current);
        cursorSyncTimerRef.current = null;
      }
      pendingCursorSyncRef.current = false;
      setLoadingMore(false);
      const controller = new AbortController();
      activeLoadAbortRef.current = controller;
      if (signal) {
        if (signal.aborted) {
          controller.abort();
        } else {
          signal.addEventListener('abort', () => controller.abort(), { once: true });
        }
      }

      if (options.resetVersionState) {
        alertVersionStateRef.current.clear();
      }

      const seq = ++loadSeqRef.current;
      setLoading(true);
      setError(null);
      isFetchingAlertsRef.current = true;
      sseUpsertsDuringFetchRef.current.clear();
      sseRemovedDuringFetchRef.current.clear();
      try {
        const res = await correlationAlertService.listAlerts(
          { ...apiFilters, limit: 50 },
          controller.signal
        );
        if (controller.signal.aborted || seq !== loadSeqRef.current) return false;
        const fetched = res.items ?? [];
        const upsertsSnapshot = new Map(sseUpsertsDuringFetchRef.current);
        const removedSnapshot = new Map(sseRemovedDuringFetchRef.current);
        const map = new Map<string, CorrelationAlert>();

        for (const item of fetched) {
          const removedVer = removedSnapshot.get(item.id);
          if (removedSnapshot.has(item.id)) {
            if (removedVer === undefined || item.state_version <= removedVer) {
              continue;
            }
          }
          const knownState = alertVersionStateRef.current.get(item.id);
          if (knownState) {
            if (item.state_version < knownState.version) continue;
            if (knownState.removed && item.state_version <= knownState.version) continue;
          }
          alertVersionStateRef.current.set(item.id, {
            version: item.state_version,
            removed: false,
          });
          map.set(item.id, item);
        }

        for (const [id, sseItem] of upsertsSnapshot.entries()) {
          const knownState = alertVersionStateRef.current.get(id);
          if (knownState?.removed && sseItem.state_version <= knownState.version) {
            continue;
          }
          const existing = map.get(id);
          if (!existing || sseItem.state_version >= existing.state_version) {
            alertVersionStateRef.current.set(id, {
              version: sseItem.state_version,
              removed: false,
            });
            map.set(id, sseItem);
          }
        }

        const merged = Array.from(map.values()).sort(
          (a, b) => new Date(b.last_seen).getTime() - new Date(a.last_seen).getTime()
        );
        setAlerts(merged);
        setSelectedAlert((prev) => {
          if (!prev) return prev;
          const knownState = alertVersionStateRef.current.get(prev.id);
          if (knownState?.removed) return null;
          const fresh = map.get(prev.id);
          return fresh && fresh.state_version >= prev.state_version ? fresh : prev;
        });
        setNextCursor(res.next_cursor ?? null);
        setHasMore(Boolean(res.has_more));
        hasMoreRef.current = Boolean(res.has_more);
        loadedPageCountRef.current = 1;
        setLastRestSync(formatTimestampPair(new Date().toISOString()));
        return true;
      } catch (err) {
        if (controller.signal.aborted || seq !== loadSeqRef.current) return false;
        setError(classifyRestError(err, 'danh sách cảnh báo').errorMessage);
        return false;
      } finally {
        if (seq === loadSeqRef.current) {
          isFetchingAlertsRef.current = false;
          sseUpsertsDuringFetchRef.current.clear();
          sseRemovedDuringFetchRef.current.clear();
          if (!controller.signal.aborted) setLoading(false);
        }
      }
    },
    [apiFilters]
  );

  const syncAlertsCursorFromRest = useCallback(async (): Promise<{
    ok: boolean;
    nextCursor: string | null;
    hasMore: boolean;
  }> => {
    cursorSyncAbortRef.current?.abort();
    const syncController = new AbortController();
    cursorSyncAbortRef.current = syncController;
    const reqSeq = loadSeqRef.current;

    const run = (async (): Promise<{
      ok: boolean;
      nextCursor: string | null;
      hasMore: boolean;
    }> => {
      isCursorSyncingRef.current = true;
      sseUpsertsDuringCursorSyncRef.current.clear();
      sseRemovedDuringCursorSyncRef.current.clear();
      try {
        const targetCount = Math.max(50, loadedPageCountRef.current * 50);
        let cursor: string | null = null;
        let more = true;
        let collected = 0;
        const fetchedItems: CorrelationAlert[] = [];

        while (more && collected < targetCount) {
          const batchLimit = Math.min(100, targetCount - collected);
          const res = await correlationAlertService.listAlerts(
            {
              ...apiFilters,
              limit: batchLimit,
              ...(cursor ? { cursor } : {}),
            },
            syncController.signal
          );
          if (syncController.signal.aborted || reqSeq !== loadSeqRef.current) {
            return { ok: false, nextCursor: null, hasMore: hasMoreRef.current };
          }
          const pageItems = res.items ?? [];
          fetchedItems.push(...pageItems);
          collected += pageItems.length;
          cursor = res.next_cursor ?? null;
          more = Boolean(res.has_more);
          if (pageItems.length === 0) break;
        }

        if (syncController.signal.aborted || reqSeq !== loadSeqRef.current) {
          return { ok: false, nextCursor: null, hasMore: hasMoreRef.current };
        }

        const upsertsSnapshot = new Map(sseUpsertsDuringCursorSyncRef.current);
        const removedSnapshot = new Map(sseRemovedDuringCursorSyncRef.current);
        const map = new Map<string, CorrelationAlert>();

        for (const item of fetchedItems) {
          const removedVer = removedSnapshot.get(item.id);
          if (removedVer !== undefined && item.state_version <= removedVer) {
            continue;
          }
          const knownState = alertVersionStateRef.current.get(item.id);
          if (knownState) {
            if (item.state_version < knownState.version) continue;
            if (knownState.removed && item.state_version <= knownState.version) continue;
          }
          alertVersionStateRef.current.set(item.id, {
            version: item.state_version,
            removed: false,
          });
          map.set(item.id, item);
        }

        for (const [id, sseItem] of upsertsSnapshot.entries()) {
          const knownState = alertVersionStateRef.current.get(id);
          if (knownState?.removed && sseItem.state_version <= knownState.version) {
            continue;
          }
          const existing = map.get(id);
          if (!existing || sseItem.state_version >= existing.state_version) {
            alertVersionStateRef.current.set(id, {
              version: sseItem.state_version,
              removed: false,
            });
            map.set(id, sseItem);
          }
        }

        const merged = Array.from(map.values()).sort(
          (a, b) => new Date(b.last_seen).getTime() - new Date(a.last_seen).getTime()
        );
        setAlerts(merged);
        setSelectedAlert((prev) => {
          if (!prev) return prev;
          const knownState = alertVersionStateRef.current.get(prev.id);
          if (knownState?.removed) return null;
          const fresh = map.get(prev.id);
          return fresh && fresh.state_version >= prev.state_version ? fresh : prev;
        });

        pendingCursorSyncRef.current = upsertsSnapshot.size > 0 || removedSnapshot.size > 0;
        setNextCursor(cursor);
        setHasMore(more);
        hasMoreRef.current = more;
        return { ok: true, nextCursor: cursor, hasMore: more };
      } catch {
        return { ok: false, nextCursor: null, hasMore: hasMoreRef.current };
      } finally {
        if (cursorSyncAbortRef.current === syncController) {
          isCursorSyncingRef.current = false;
          sseUpsertsDuringCursorSyncRef.current.clear();
          sseRemovedDuringCursorSyncRef.current.clear();
          cursorSyncAbortRef.current = null;
          cursorSyncPromiseRef.current = null;
        }
      }
    })();

    cursorSyncPromiseRef.current = run;
    return run;
  }, [apiFilters]);

  useEffect(() => {
    streamCursorRef.current = null;
    const controller = new AbortController();
    queueMicrotask(() => {
      if (!controller.signal.aborted) {
        setNextCursor(null);
        setHasMore(false);
        hasMoreRef.current = false;
        void loadAlerts(controller.signal, { resetVersionState: true });
      }
    });
    return () => controller.abort();
  }, [loadAlerts]);

  useEffect(() => {
    if (pollingInterval === 'off') return;
    const intervalMs = POLLING_MS_MAP[pollingInterval];
    let activeController: AbortController | null = null;

    const timer = window.setInterval(() => {
      if (document.visibilityState === 'hidden') return;
      activeController?.abort();
      activeController = new AbortController();
      void loadAlerts(activeController.signal);
    }, intervalMs);

    return () => {
      window.clearInterval(timer);
      activeController?.abort();
    };
  }, [loadAlerts, pollingInterval]);

  useEffect(() => {
    if (ssePaused || typeof EventSource === 'undefined') {
      eventSourceRef.current?.close();
      eventSourceRef.current = null;
      return;
    }

    let disposed = false;
    let retryTimer: number | undefined;
    let resyncTimer: number | undefined;
    let reconnectAttempt = 0;
    let resyncAttempt = 0;
    let hadDisconnect = false;
    let current: EventSource | null = null;

    const connect = () => {
      if (disposed) return;
      const resumeCursor = streamCursorRef.current;
      let needsResyncOnReady = !resumeCursor || hadDisconnect;
      let isResyncing = false;
      setSseStatus(reconnectAttempt > 0 ? 'reconnecting' : 'connecting');

      const es = new EventSource(
        correlationAlertService.buildAlertStreamUrl(resumeCursor, apiFilters)
      );
      current = es;
      eventSourceRef.current = es;

      const reconnectFromSnapshot = (delay: number, resetCursor: boolean) => {
        if (disposed || current !== es) return;
        window.clearTimeout(resyncTimer);
        es.close();
        current = null;
        if (eventSourceRef.current === es) eventSourceRef.current = null;
        if (resetCursor) {
          streamCursorRef.current = null;
        }
        hadDisconnect = true;
        setSseStatus('disconnected');
        const effectiveDelay =
          delay > 0 ? delay : Math.min(15000, 2000 * Math.pow(2, reconnectAttempt));
        reconnectAttempt = Math.min(reconnectAttempt + 1, 4);
        retryTimer = window.setTimeout(() => {
          if (disposed) return;
          setSseStatus('reconnecting');
          connect();
        }, effectiveDelay);
      };

      const runSnapshotResync = () => {
        if (disposed || current !== es) return;
        window.clearTimeout(resyncTimer);
        isResyncing = true;
        needsResyncOnReady = false;
        void loadAlerts().then((synced) => {
          if (disposed || current !== es) return;
          isResyncing = false;
          if (synced) {
            hadDisconnect = false;
            resyncAttempt = 0;
            setSseStatus('connected');
            return;
          }
          needsResyncOnReady = true;
          setSseStatus('disconnected');
          const delay = Math.min(15000, 2000 * Math.pow(2, resyncAttempt));
          resyncAttempt = Math.min(resyncAttempt + 1, 4);
          resyncTimer = window.setTimeout(() => {
            if (disposed || current !== es) return;
            setSseStatus('reconnecting');
            runSnapshotResync();
          }, delay);
        });
      };

      es.addEventListener('ready', (msg) => {
        if (disposed || current !== es) return;
        reconnectAttempt = 0;
        try {
          const payload = JSON.parse((msg as MessageEvent).data) as { cursor?: string };
          if (payload.cursor) streamCursorRef.current = payload.cursor;
        } catch {
          // Ignore malformed frames.
        }

        if (needsResyncOnReady) {
          runSnapshotResync();
        } else if (!isResyncing) {
          setSseStatus('connected');
        }
      });

      const handleIncoming = (msg: MessageEvent) => {
        if (disposed || current !== es) return;
        reconnectAttempt = 0;
        if (!isResyncing && !needsResyncOnReady) {
          setSseStatus('connected');
        }
        try {
          const payload = JSON.parse(msg.data) as {
            items?: CorrelationAlert[];
            alert?: CorrelationAlert;
            removed?: Array<string | { id?: string; alert_id?: string; state_version?: number }>;
          };
          const list = payload.items ?? (payload.alert ? [payload.alert] : []);
          const removedEntries: RemovedAlertEntry[] = (payload.removed ?? [])
            .map((entry): RemovedAlertEntry | null => {
              if (!entry || typeof entry !== 'object') return null;
              const id = entry.id ?? entry.alert_id ?? '';
              if (!id || typeof entry.state_version !== 'number') return null;
              return { id, state_version: entry.state_version };
            })
            .filter((entry): entry is RemovedAlertEntry => entry !== null);
          applyAlertStreamDelta(list, removedEntries);
          if (msg.lastEventId) streamCursorRef.current = msg.lastEventId;

          if ((list.length > 0 || removedEntries.length > 0) && hasMoreRef.current) {
            pendingCursorSyncRef.current = true;
            if (cursorSyncTimerRef.current !== null) {
              window.clearTimeout(cursorSyncTimerRef.current);
            }
            cursorSyncTimerRef.current = window.setTimeout(() => {
              cursorSyncTimerRef.current = null;
              if (!disposed && current === es) {
                void syncAlertsCursorFromRest();
              }
            }, 400);
          }
        } catch {
          reconnectFromSnapshot(200, true);
        }
      };

      es.addEventListener('alerts', handleIncoming);
      es.addEventListener('alert', handleIncoming);
      es.addEventListener('reset', (msg) => {
        if (disposed || current !== es) return;
        let resetCode = '';
        try {
          const payload = JSON.parse((msg as MessageEvent).data) as { code?: string };
          resetCode = typeof payload.code === 'string' ? payload.code : '';
        } catch {
          // Ignore malformed reset frames.
        }
        if (resetCode === 'AUTH_EXPIRED' || resetCode === 'LOGIN_REQUIRED') {
          disposed = true;
          window.clearTimeout(retryTimer);
          window.clearTimeout(resyncTimer);
          if (cursorSyncTimerRef.current !== null) {
            window.clearTimeout(cursorSyncTimerRef.current);
            cursorSyncTimerRef.current = null;
          }
          es.close();
          current = null;
          if (eventSourceRef.current === es) eventSourceRef.current = null;
          streamCursorRef.current = null;
          setSseStatus('disconnected');
          notifyUnauthorized(resetCode);
          return;
        }
        reconnectFromSnapshot(200, true);
      });
      es.onerror = () => {
        if (disposed || current !== es) return;
        hadDisconnect = true;
        needsResyncOnReady = true;
        if (es.readyState === EventSource.CONNECTING) {
          setSseStatus('reconnecting');
          return;
        }
        reconnectFromSnapshot(0, !streamCursorRef.current);
      };
    };

    connect();

    return () => {
      disposed = true;
      window.clearTimeout(retryTimer);
      window.clearTimeout(resyncTimer);
      if (cursorSyncTimerRef.current !== null) {
        window.clearTimeout(cursorSyncTimerRef.current);
        cursorSyncTimerRef.current = null;
      }
      cursorSyncAbortRef.current?.abort();
      current?.close();
      if (eventSourceRef.current === current) {
        eventSourceRef.current = null;
      }
    };
  }, [apiFilters, applyAlertStreamDelta, loadAlerts, ssePaused, syncAlertsCursorFromRest]);

  const filteredAlerts = useMemo(() => {
    return alerts.filter((a) => {
      if (signalFilter !== 'all' && a.signal_status !== signalFilter) return false;
      if (workflowFilter !== 'all' && a.workflow_status !== workflowFilter) return false;
      if (appliedHostname && a.hostname !== appliedHostname) return false;
      if (appliedRuleKey && a.rule_key !== appliedRuleKey) return false;
      return true;
    });
  }, [alerts, appliedHostname, appliedRuleKey, signalFilter, workflowFilter]);

  const handleLoadMore = async () => {
    if (!hasMore || !nextCursor || loadingMore) return;
    loadMoreAbortRef.current?.abort();
    const controller = new AbortController();
    loadMoreAbortRef.current = controller;
    const reqSeq = loadSeqRef.current;

    setLoadingMore(true);
    try {
      let targetCursor: string | null = nextCursor;
      if (pendingCursorSyncRef.current || cursorSyncPromiseRef.current !== null) {
        if (cursorSyncTimerRef.current !== null) {
          window.clearTimeout(cursorSyncTimerRef.current);
          cursorSyncTimerRef.current = null;
        }
        const syncResult = await (cursorSyncPromiseRef.current ?? syncAlertsCursorFromRest());
        if (controller.signal.aborted || reqSeq !== loadSeqRef.current) return;
        if (!syncResult.ok) {
          setError('Không thể đồng bộ con trỏ phân trang mới nhất từ API. Vui lòng thử lại.');
          return;
        }
        if (!syncResult.hasMore || !syncResult.nextCursor) {
          return;
        }
        targetCursor = syncResult.nextCursor;
      }

      const res = await correlationAlertService.listAlerts(
        {
          ...apiFilters,
          limit: 50,
          cursor: targetCursor,
        },
        controller.signal
      );
      if (controller.signal.aborted || reqSeq !== loadSeqRef.current) return;
      applyAlertStreamDelta(res.items ?? []);
      setNextCursor(res.next_cursor ?? null);
      setHasMore(Boolean(res.has_more));
      hasMoreRef.current = Boolean(res.has_more);
      loadedPageCountRef.current += 1;
    } catch (err) {
      if (controller.signal.aborted || reqSeq !== loadSeqRef.current) return;
      setError(err instanceof Error ? err.message : 'Không tải thêm được cảnh báo.');
    } finally {
      if (loadMoreAbortRef.current === controller) {
        loadMoreAbortRef.current = null;
        if (!controller.signal.aborted) {
          setLoadingMore(false);
        }
      }
    }
  };

  const handleExportCsv = async () => {
    if (exportingCsv || filteredAlerts.length === 0) return;
    if (!hasMore) {
      exportAlertsToCsv(filteredAlerts);
      return;
    }

    exportAbortRef.current?.abort();
    const controller = new AbortController();
    exportAbortRef.current = controller;
    const reqSeq = loadSeqRef.current;

    setExportingCsv(true);
    try {
      const allMap = new Map<string, CorrelationAlert>(
        filteredAlerts.map((item) => [item.id, item])
      );
      let cursor: string | null = nextCursor;
      let more: boolean = hasMore;

      while (more && cursor) {
        const res = await correlationAlertService.listAlerts(
          {
            ...apiFilters,
            limit: 100,
            cursor,
          },
          controller.signal
        );
        if (controller.signal.aborted || reqSeq !== loadSeqRef.current) return;
        for (const item of res.items ?? []) {
          const knownState = alertVersionStateRef.current.get(item.id);
          if (knownState?.removed && item.state_version <= knownState.version) continue;
          const existing = allMap.get(item.id);
          if (!existing || item.state_version >= existing.state_version) {
            allMap.set(item.id, item);
          }
        }
        cursor = res.next_cursor ?? null;
        more = Boolean(res.has_more);
      }

      if (controller.signal.aborted || reqSeq !== loadSeqRef.current) return;
      const sorted = Array.from(allMap.values()).sort(
        (a, b) => new Date(b.last_seen).getTime() - new Date(a.last_seen).getTime()
      );
      exportAlertsToCsv(sorted);
    } catch (err) {
      if (controller.signal.aborted || reqSeq !== loadSeqRef.current) return;
      setError(err instanceof Error ? err.message : 'Không thể xuất đầy đủ CSV từ API.');
    } finally {
      if (exportAbortRef.current === controller) {
        exportAbortRef.current = null;
        setExportingCsv(false);
      }
    }
  };

  const applyTextFilters = useCallback(() => {
    setAppliedHostname(hostnameInput.trim());
    setAppliedRuleKey(ruleKeyInput.trim());
  }, [hostnameInput, ruleKeyInput]);

  const hasAnyFilter =
    signalFilter !== 'all' ||
    workflowFilter !== 'all' ||
    Boolean(appliedHostname) ||
    Boolean(appliedRuleKey) ||
    Boolean(hostnameInput.trim()) ||
    Boolean(ruleKeyInput.trim());

  const handleAlertUpdated = useCallback(
    (updated: CorrelationAlert) => {
      setSelectedAlert(updated);
      applyAlertStreamDelta([updated]);
    },
    [applyAlertStreamDelta]
  );

  const effectiveSseStatus: SseStatus = ssePaused ? 'paused' : sseStatus;

  if (selectedAlert) {
    return (
      <AlertCorrelationDetail
        alert={selectedAlert}
        onBack={() => setSelectedAlert(null)}
        onAlertUpdated={handleAlertUpdated}
      />
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-bold text-white flex items-center space-x-2">
            <Layers className="w-5 h-5 text-cyan-400" />
            <span>Cảnh báo tương quan (Correlation Engine)</span>
            <span
              className={`inline-flex items-center text-xs font-normal px-2 py-0.5 rounded border ${
                effectiveSseStatus === 'connected'
                  ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
                  : effectiveSseStatus === 'connecting'
                    ? 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30'
                    : effectiveSseStatus === 'reconnecting'
                      ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                      : effectiveSseStatus === 'paused'
                        ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                        : 'bg-rose-500/15 text-rose-300 border-rose-500/30'
              }`}
            >
              <Server className="w-3 h-3 mr-1" />
              {effectiveSseStatus === 'connected'
                ? 'API Lab + SSE'
                : effectiveSseStatus === 'connecting'
                  ? 'API Lab · Đang kết nối SSE...'
                  : effectiveSseStatus === 'reconnecting'
                    ? 'API Lab · Đang kết nối lại SSE...'
                    : effectiveSseStatus === 'paused'
                      ? 'API Lab · SSE tạm dừng'
                      : 'API Lab · Mất kết nối SSE'}
            </span>
          </h2>
          <p className="text-sm text-slate-400">
            Bấm vào bất kỳ cảnh báo nào để xem Timeline, sự kiện cấu thành, lịch sử trạng thái
            (ACTIVATE / RECOVER) và đối soát bằng chứng qua REST.
            {lastRestSync && (
              <span
                className="ml-2 font-mono text-xs text-slate-500"
                title={`UTC: ${lastRestSync.utc}`}
              >
                · Đồng bộ REST: {lastRestSync.local}
              </span>
            )}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Chu kỳ tự động làm mới REST"
            value={pollingInterval}
            onChange={(e) => setPollingInterval(e.target.value as RestPollingInterval)}
            className="bg-zinc-900 border border-white/15 rounded-lg px-2.5 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-cyan-500"
          >
            <option value="off">REST Polling: Tắt</option>
            <option value="10s">REST Polling: 10s</option>
            <option value="15s">REST Polling: 15s</option>
            <option value="30s">REST Polling: 30s</option>
          </select>

          <button
            type="button"
            onClick={() => setSsePaused((p) => !p)}
            className={`inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg border text-xs font-medium transition ${
              ssePaused
                ? 'bg-amber-500/20 text-amber-300 border-amber-500/30'
                : 'bg-zinc-900 hover:bg-slate-800 text-slate-200 border-white/10'
            }`}
          >
            {ssePaused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
            <span>{ssePaused ? 'Tiếp tục SSE' : 'Tạm dừng SSE'}</span>
          </button>

          <button
            type="button"
            onClick={() => loadAlerts()}
            disabled={loading}
            className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-200 border border-white/10 text-xs font-medium transition"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Tải lại</span>
          </button>

          <button
            type="button"
            onClick={handleExportCsv}
            disabled={exportingCsv || filteredAlerts.length === 0}
            className="inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg bg-cyan-600/20 hover:bg-cyan-600/30 disabled:opacity-45 text-cyan-300 border border-cyan-500/30 text-xs font-medium transition"
          >
            <Download className="w-3.5 h-3.5" />
            <span>
              {exportingCsv
                ? 'Đang xuất CSV...'
                : hasMore
                  ? `Xuất CSV (${filteredAlerts.length}+)`
                  : `Xuất CSV (${filteredAlerts.length})`}
            </span>
          </button>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="p-4 rounded-xl bg-[#141619] border border-white/10 flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1 bg-zinc-900 p-1 rounded-lg border border-white/10 text-xs">
              {(['all', 'active', 'recovered'] as const).map((status) => (
                <button
                  key={status}
                  type="button"
                  onClick={() => setSignalFilter(status)}
                  className={`px-3 py-1.5 rounded-md font-medium transition ${
                    signalFilter === status
                      ? 'bg-cyan-600 text-white'
                      : 'text-slate-400 hover:text-white'
                  }`}
                >
                  {status === 'all' ? 'Tất cả' : status === 'active' ? 'Active' : 'Recovered'}
                </button>
              ))}
            </div>

            <select
              aria-label="Lọc trạng thái workflow"
              value={workflowFilter}
              onChange={(e) => setWorkflowFilter(e.target.value as WorkflowFilter)}
              className="bg-zinc-900 border border-white/15 rounded-lg px-3 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-cyan-500"
            >
              <option value="all">Workflow: Tất cả</option>
              <option value="new">Workflow: New</option>
              <option value="acknowledged">Workflow: Acknowledged</option>
              <option value="closed">Workflow: Closed</option>
            </select>
          </div>

          <div className="flex flex-wrap items-center gap-2 flex-1 md:justify-end">
            <input
              type="text"
              value={hostnameInput}
              onChange={(e) => setHostnameInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') applyTextFilters();
              }}
              placeholder="Hostname (chính xác)..."
              className="w-40 bg-zinc-900 border border-white/15 rounded-lg px-3 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-cyan-500"
            />
            <input
              type="text"
              value={ruleKeyInput}
              onChange={(e) => setRuleKeyInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') applyTextFilters();
              }}
              placeholder="Rule key (chính xác)..."
              className="w-40 bg-zinc-900 border border-white/15 rounded-lg px-3 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-cyan-500"
            />
            <button
              type="button"
              onClick={applyTextFilters}
              className="px-3 py-1.5 rounded-lg bg-cyan-600/20 hover:bg-cyan-600/30 text-cyan-300 border border-cyan-500/30 text-xs font-medium transition"
            >
              Lọc API
            </button>
            {hasAnyFilter && (
              <button
                type="button"
                onClick={() => {
                  setSignalFilter('all');
                  setWorkflowFilter('all');
                  setHostnameInput('');
                  setRuleKeyInput('');
                  setAppliedHostname('');
                  setAppliedRuleKey('');
                }}
                className="inline-flex items-center space-x-1 px-2.5 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 text-slate-300 border border-white/10 text-xs"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span>Xóa lọc</span>
              </button>
            )}
          </div>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-sm text-rose-300 flex items-center justify-between">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => loadAlerts()}
            className="px-3 py-1 rounded bg-rose-500/20 hover:bg-rose-500/30 text-xs font-medium"
          >
            Thử lại
          </button>
        </div>
      )}

      {/* Alerts Table */}
      <div className="rounded-xl bg-[#141619] border border-white/10 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-900/90 text-slate-400 uppercase text-[11px] border-b border-white/10">
              <tr>
                <th className="px-4 py-3">Cập nhật cuối</th>
                <th className="px-4 py-3">Thiết bị</th>
                <th className="px-4 py-3">Đối tượng / Cổng</th>
                <th className="px-4 py-3">Loại cảnh báo / Luật</th>
                <th className="px-4 py-3">Mức độ</th>
                <th className="px-4 py-3">Signal</th>
                <th className="px-4 py-3">Workflow</th>
                <th className="px-4 py-3 text-right">Sự kiện</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {loading && filteredAlerts.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-400">
                    Đang tải danh sách cảnh báo tương quan...
                  </td>
                </tr>
              ) : filteredAlerts.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-500">
                    Không có cảnh báo tương quan nào khớp bộ lọc.
                  </td>
                </tr>
              ) : (
                filteredAlerts.map((alert) => {
                  const view = mapAlertSummary(alert);
                  return (
                    <tr
                      key={view.id}
                      onClick={() => setSelectedAlert(alert)}
                      className="hover:bg-white/[0.04] cursor-pointer transition"
                    >
                      <td
                        className="px-4 py-3 font-mono text-slate-300 whitespace-nowrap"
                        title={`UTC: ${view.lastSeen.utc}`}
                      >
                        {view.lastSeen.local}
                      </td>
                      <td className="px-4 py-3 font-mono font-semibold text-white">
                        {view.hostname}
                      </td>
                      <td className="px-4 py-3 font-mono text-cyan-300">
                        {view.targetLabel}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-1.5 font-medium text-slate-100">
                          <span>{view.incidentName}</span>
                          {view.evidenceReviewRequired && (
                            <span
                              title="Cần rà soát lại bằng chứng"
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/30 text-[10px]"
                            >
                              <AlertTriangle className="w-3 h-3" />
                              Review
                            </span>
                          )}
                        </div>
                        <div className="text-[11px] font-mono text-slate-500">
                          {view.ruleLabel} · ID: {view.id}
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        {view.severity !== null ? (
                          <SeverityBadge severity={view.severity} />
                        ) : (
                          <span className="font-mono text-slate-500">—</span>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                            SIGNAL_BADGE[view.signalStatus] ?? 'bg-zinc-800 text-slate-300'
                          }`}
                        >
                          {view.signalStatus}
                        </span>
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`px-2 py-0.5 rounded-full text-[11px] font-semibold border ${
                            WORKFLOW_BADGE[view.workflowStatus] ?? 'bg-zinc-800 text-slate-300'
                          }`}
                        >
                          {view.workflowStatus}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right font-mono font-bold text-amber-300">
                        {view.eventCount}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {hasMore && (
          <div className="p-3 border-t border-white/10 flex justify-center">
            <button
              type="button"
              onClick={handleLoadMore}
              disabled={loadingMore}
              className="px-4 py-1.5 rounded-lg bg-zinc-900 hover:bg-slate-800 border border-white/10 text-xs text-cyan-300 transition"
            >
              {loadingMore ? 'Đang tải thêm...' : 'Tải thêm cảnh báo'}
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

export default CorrelationAlertsPage;
