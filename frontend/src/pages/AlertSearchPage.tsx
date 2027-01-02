import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  Filter,
  RotateCcw,
  Search,
} from 'lucide-react';
import type { AlertEvent, FilterCriteria } from '../types';
import { DEFAULT_FILTER_CRITERIA } from '../types';
import { alertService } from '../services';
import { classifyApiError, isRequestCanceled, type ClassifiedApiError } from '../services/api';
import { AlertDetailDrawer, ApiErrorBanner, DataSourceBadge, SeverityBadge } from '../components/common';

const RANGE_OPTIONS = [
  { value: '24h', label: '24 giờ qua', ms: 24 * 3600 * 1000 },
  { value: '7d', label: '7 ngày qua', ms: 7 * 24 * 3600 * 1000 },
  { value: '30d', label: '30 ngày qua', ms: 30 * 24 * 3600 * 1000 },
  { value: '90d', label: '90 ngày qua', ms: 90 * 24 * 3600 * 1000 },
] as const;

type RangeKey = (typeof RANGE_OPTIONS)[number]['value'];

function fmtTime(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('vi-VN', { hour12: false });
}

export const AlertSearchPage: React.FC = () => {
  const [hostname, setHostname] = useState<string>('');
  const [vendor, setVendor] = useState<string>('ALL');
  const [severityStr, setSeverityStr] = useState<string>('');
  const [sourceIp, setSourceIp] = useState<string>('');
  const [rangeKey, setRangeKey] = useState<RangeKey>('7d');

  const [events, setEvents] = useState<AlertEvent[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<ClassifiedApiError | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState<boolean>(false);
  const [cursorStack, setCursorStack] = useState<(string | null)[]>([]);
  const [currentCursor, setCurrentCursor] = useState<string | null>(null);
  const [activeScopeId, setActiveScopeId] = useState<number>(0);
  const [selectedEntry, setSelectedEntry] = useState<{
    event: AlertEvent;
    scopeId: number;
  } | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const querySeqRef = useRef<number>(0);
  const appliedRef = useRef<{ criteria: FilterCriteria; sourceIp: string } | null>(null);
  const ipResultsRef = useRef<{
    matches: AlertEvent[];
    cursor: string | null;
    done: boolean;
    seenCursors: Set<string>;
  } | null>(null);

  const buildCriteria = useCallback((): FilterCriteria => {
    const now = Date.now();
    const rangeMs = RANGE_OPTIONS.find((r) => r.value === rangeKey)?.ms ?? 7 * 24 * 3600 * 1000;
    const sevNum = severityStr !== '' ? Number(severityStr) : null;
    return {
      ...DEFAULT_FILTER_CRITERIA,
      startTime: new Date(now - rangeMs).toISOString(),
      endTime: new Date(now).toISOString(),
      hostname: hostname.trim(),
      vendor,
      severity: sevNum !== null && !Number.isNaN(sevNum) ? [sevNum] : [],
    };
  }, [hostname, rangeKey, severityStr, vendor]);

  const executeQuery = useCallback(
    async (cursor: string | null, search?: { criteria: FilterCriteria; sourceIp: string }) => {
      if (search) {
        appliedRef.current = search;
        ipResultsRef.current = null;
      }
      const applied = appliedRef.current ?? { criteria: buildCriteria(), sourceIp: '' };
      appliedRef.current = applied;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const scopeId = ++querySeqRef.current;

      setActiveScopeId(scopeId);
      setLoading(true);
      setError(null);
      setEvents([]);
      setSelectedEntry(null);
      setNextCursor(null);
      setHasMore(false);
      try {
        if (applied.sourceIp) {
          const offset = cursor ? Number(cursor) : 0;
          const cache = ipResultsRef.current ?? {
            matches: [], cursor: null, done: false, seenCursors: new Set<string>(),
          };
          // Đọc thêm đến khi biết có trang kết quả tiếp theo hay không.
          while (!cache.done && cache.matches.length <= offset + 25) {
            const page = await alertService.queryEvents({
              criteria: applied.criteria, limit: 500, cursor: cache.cursor,
              signal: controller.signal,
            });
            if (controller.signal.aborted || scopeId !== querySeqRef.current) return;
            if (page.hasMore && (!page.nextCursor || cache.seenCursors.has(page.nextCursor))) {
              throw new Error('Con trỏ phân trang API không hợp lệ.');
            }
            cache.matches.push(...page.items.filter((event) =>
              (event.source_ip || '').trim().toLowerCase() === applied.sourceIp
            ));
            cache.done = !page.hasMore;
            cache.cursor = page.nextCursor;
            if (page.nextCursor) cache.seenCursors.add(page.nextCursor);
          }
          if (controller.signal.aborted || scopeId !== querySeqRef.current) return;
          ipResultsRef.current = cache;
          setEvents(cache.matches.slice(offset, offset + 25));
          const moreMatches = offset + 25 < cache.matches.length;
          setHasMore(moreMatches);
          setNextCursor(moreMatches ? String(offset + 25) : null);
          return;
        }
        const res = await alertService.queryEvents({
          criteria: applied.criteria,
          limit: 25,
          cursor,
          signal: controller.signal,
        });
        if (controller.signal.aborted || scopeId !== querySeqRef.current) return;
        setEvents(res.items);
        setNextCursor(res.nextCursor);
        setHasMore(res.hasMore);
      } catch (err) {
        if (controller.signal.aborted || isRequestCanceled(err) || scopeId !== querySeqRef.current) {
          return;
        }
        const classified = classifyApiError(err);
        setEvents([]);
        setSelectedEntry(null);
        setNextCursor(null);
        setHasMore(false);
        ipResultsRef.current = null;
        if (classified.code === 'CURSOR_FILTER_MISMATCH') {
          setCursorStack([]);
          setCurrentCursor(null);
        }
        setError(classified);
      } finally {
        if (!controller.signal.aborted && scopeId === querySeqRef.current) setLoading(false);
      }
    },
    [buildCriteria]
  );

  useEffect(() => {
    queueMicrotask(() => {
      void executeQuery(null);
    });
    return () => abortRef.current?.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSearch = (e: React.FormEvent) => {
    e.preventDefault();
    setSelectedEntry(null);
    setCursorStack([]);
    setCurrentCursor(null);
    void executeQuery(null, { criteria: buildCriteria(), sourceIp: sourceIp.trim().toLowerCase() });
  };

  const handleReset = () => {
    setSelectedEntry(null);
    setHostname('');
    setVendor('ALL');
    setSeverityStr('');
    setSourceIp('');
    setRangeKey('7d');
    setCursorStack([]);
    setCurrentCursor(null);
    const now = Date.now();
    void executeQuery(null, {
      criteria: {
        ...DEFAULT_FILTER_CRITERIA,
        startTime: new Date(now - 7 * 24 * 3600 * 1000).toISOString(),
        endTime: new Date(now).toISOString(),
        vendor: 'ALL',
      },
      sourceIp: '',
    });
  };

  const handleNext = () => {
    if (!hasMore || !nextCursor) return;
    setSelectedEntry(null);
    setCursorStack((prev) => [...prev, currentCursor]);
    setCurrentCursor(nextCursor);
    executeQuery(nextCursor);
  };

  const handlePrev = () => {
    if (cursorStack.length === 0) return;
    setSelectedEntry(null);
    const prevCursor = cursorStack[cursorStack.length - 1] ?? null;
    setCursorStack((prev) => prev.slice(0, -1));
    setCurrentCursor(prevCursor);
    executeQuery(prevCursor);
  };

  const handleSelectEvent = (ev: AlertEvent) => {
    if (loading) return;
    setSelectedEntry({ event: ev, scopeId: activeScopeId });
  };

  const activeSelectedEvent =
    !loading && !error && selectedEntry && selectedEntry.scopeId === activeScopeId
      ? selectedEntry.event
      : null;

  const visibleEvents = useMemo(() => (loading ? [] : events), [events, loading]);

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-xl font-bold text-white flex flex-wrap items-center gap-2">
          <Filter className="w-5 h-5 text-cyan-400" />
          <span>Bộ lọc &amp; Tra cứu sự kiện đa chiều (Event Explorer)</span>
          <DataSourceBadge mode="api" />
        </h2>
        <p className="text-sm text-slate-400">
          Truy vấn trực tiếp <code className="text-slate-300">GET /api/v1/events</code> theo khoảng
          thời gian, hostname, vendor, mức độ RFC 5424 và lọc IP nguồn.
        </p>
      </div>

      {/* Filter Form */}
      <form
        onSubmit={handleSearch}
        className="p-5 rounded-xl bg-[#141619] border border-white/10 space-y-4"
      >
        <div className="grid grid-cols-1 md:grid-cols-5 gap-4">
          <div>
            <label className="block text-xs font-medium text-slate-400 mb-1">Khoảng thời gian</label>
            <select
              value={rangeKey}
              onChange={(e) => setRangeKey(e.target.value as RangeKey)}
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm text-slate-200 focus:outline-none focus:border-cyan-500"
            >
              {RANGE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-400 mb-1">
              Thiết bị (Hostname)
            </label>
            <input
              type="text"
              value={hostname}
              onChange={(e) => setHostname(e.target.value)}
              placeholder="VD: router-lab-01..."
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm font-mono text-slate-200 focus:outline-none focus:border-cyan-500"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-400 mb-1">Vendor</label>
            <select
              value={vendor}
              onChange={(e) => setVendor(e.target.value)}
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm text-slate-200 focus:outline-none focus:border-cyan-500"
            >
              <option value="ALL">Tất cả Vendor</option>
              <option value="cisco">Cisco</option>
              <option value="juniper">Juniper</option>
              <option value="huawei">Huawei</option>
              <option value="fortinet">Fortinet</option>
              <option value="linux">Linux</option>
              <option value="generic">Generic</option>
            </select>
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-400 mb-1">
              Mức độ (RFC 5424)
            </label>
            <select
              value={severityStr}
              onChange={(e) => setSeverityStr(e.target.value)}
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm text-slate-200 focus:outline-none focus:border-cyan-500"
            >
              <option value="">Tất cả (0–7)</option>
              <option value="0">0: Emergency</option>
              <option value="1">1: Alert</option>
              <option value="2">2: Critical</option>
              <option value="3">3: Error</option>
              <option value="4">4: Warning</option>
              <option value="5">5: Notice</option>
              <option value="6">6: Info</option>
              <option value="7">7: Debug</option>
            </select>
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-400 mb-1">IP nguồn</label>
            <input
              type="text"
              value={sourceIp}
              onChange={(e) => setSourceIp(e.target.value)}
              placeholder="10.10.x.x"
              className="w-full bg-zinc-900 border border-white/15 rounded-lg px-3 py-2 text-sm font-mono text-slate-200 focus:outline-none focus:border-cyan-500"
            />
          </div>
        </div>

        <div className="flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={handleReset}
            className="inline-flex items-center space-x-1.5 px-3 py-2 rounded-lg bg-zinc-900 hover:bg-slate-800 border border-white/10 text-xs text-slate-300 transition"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span>Đặt lại</span>
          </button>
          <button
            type="submit"
            disabled={loading}
            className="inline-flex items-center space-x-1.5 px-4 py-2 rounded-lg bg-cyan-600 hover:bg-cyan-500 disabled:opacity-50 text-white text-xs font-semibold transition"
          >
            <Search className="w-3.5 h-3.5" />
            <span>{loading ? 'Đang tìm...' : 'Tìm kiếm'}</span>
          </button>
        </div>
      </form>

      {error && (
        <ApiErrorBanner
          kind={error.kind}
          status={error.status}
          message={error.message}
          onRetry={() => void executeQuery(currentCursor)}
        />
      )}

      {/* Results Table */}
      <div className="rounded-xl bg-[#141619] border border-white/10 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-900/90 text-slate-400 uppercase text-[11px] border-b border-white/10">
              <tr>
                <th className="px-4 py-3">Thời gian nhận</th>
                <th className="px-4 py-3">Hostname / IP</th>
                <th className="px-4 py-3">Vendor</th>
                <th className="px-4 py-3">Mức độ</th>
                <th className="px-4 py-3">Nội dung</th>
                <th className="px-4 py-3 text-right">Raw</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {loading ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-slate-400">
                    Đang truy vấn sự kiện...
                  </td>
                </tr>
              ) : visibleEvents.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-slate-500">
                    Không có sự kiện nào khớp bộ lọc.
                  </td>
                </tr>
              ) : (
                visibleEvents.map((ev) => (
                  <tr
                    key={`${ev.id}:${ev.received_at}`}
                    onClick={() => handleSelectEvent(ev)}
                    className="hover:bg-white/[0.04] cursor-pointer transition"
                  >
                    <td className="px-4 py-3 font-mono text-slate-300 whitespace-nowrap">
                      {fmtTime(ev.received_at)}
                    </td>
                    <td className="px-4 py-3 font-mono text-white">
                      {ev.hostname}
                      {ev.source_ip ? (
                        <span className="text-slate-500"> · {ev.source_ip}</span>
                      ) : null}
                    </td>
                    <td className="px-4 py-3 uppercase font-mono text-slate-300">{ev.vendor}</td>
                    <td className="px-4 py-3">
                      <SeverityBadge severity={ev.severity} />
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-300 max-w-md truncate">
                      {ev.message || '—'}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <span className="inline-flex items-center space-x-1 text-cyan-400">
                        <Eye className="w-3.5 h-3.5" />
                        <span>Chi tiết</span>
                      </span>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        <div className="px-4 py-3 border-t border-white/10 flex items-center justify-between text-xs text-slate-400">
          <span>
            Trang {cursorStack.length + 1} · Hiển thị {visibleEvents.length} sự kiện
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={cursorStack.length === 0 || loading}
              onClick={handlePrev}
              className="inline-flex items-center space-x-1 px-2.5 py-1 rounded bg-zinc-900 hover:bg-slate-800 disabled:opacity-40 border border-white/10"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
              <span>Trước</span>
            </button>
            <button
              type="button"
              disabled={!hasMore || loading}
              onClick={handleNext}
              className="inline-flex items-center space-x-1 px-2.5 py-1 rounded bg-zinc-900 hover:bg-slate-800 disabled:opacity-40 border border-white/10"
            >
              <span>Sau</span>
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>

      <AlertDetailDrawer
        event={activeSelectedEvent}
        isOpen={Boolean(activeSelectedEvent)}
        onClose={() => setSelectedEntry(null)}
      />
    </div>
  );
};

export default AlertSearchPage;
