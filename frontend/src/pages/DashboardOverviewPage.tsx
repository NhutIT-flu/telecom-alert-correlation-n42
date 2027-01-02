import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Layers,
  Gauge,
  CheckCircle2,
  RefreshCw,
  ChevronRight,
  FolderOpen,
  Keyboard,
  ChevronLeft,
  RotateCcw,
  SearchX,
  Server,
  Pause,
  Play,
} from 'lucide-react';
import type { AlertEvent } from '../types';
import type { StatisticsQuery } from '../types/statistics';
import { SEVERITY_COLOR_GROUP } from '../types';
import { useAlertEvents } from '../hooks';
import { useAlertStatistics } from '../hooks/useAlertStatistics';
import { SeverityBadge, AlertDetailDrawer, DataSourceBadge, ApiErrorBanner } from '../components/common';
import { AlertFilterPanel } from '../components/filter';
import { AlertStatisticsChart } from '../components/AlertStatisticsChart';
import { PipelineOverviewPanel } from '../components/PipelineOverviewPanel';
import { correlationAlertService, pipelineService } from '../services';

const PAGE_SIZE_OPTIONS = [5, 10, 25, 50];
const ALL_TIME_STATS_DAYS = 998; // Giới hạn MAX_STATISTICS_BUCKETS = 1000 với bucket '1d'

export const DashboardOverviewPage: React.FC = () => {
  const [
    {
      events,
      loading,
      error,
      errorKind,
      errorStatus,
      sourceMode,
      filterCriteria,
      appliedCriteria,
      pageNumber,
      pageSize,
      hasNextPage,
      hasPrevPage,
      totalMatched,
      ssePaused,
      sseStatus,
    },
    {
      setFilterCriteria,
      applyFilters,
      resetFilters,
      setPageSize,
      goToNextPage,
      goToPrevPage,
      retry,
      toggleSsePaused,
    },
  ] = useAlertEvents();

  const [selectedEventForDrawer, setSelectedEventForDrawer] = useState<AlertEvent | null>(null);
  if (error && selectedEventForDrawer) {
    setSelectedEventForDrawer(null);
  }
  const [openAlerts, setOpenAlerts] = useState<number | null>(null);
  const [messageRate, setMessageRate] = useState<number | null>(null);
  const [pipelineHealthError, setPipelineHealthError] = useState<boolean>(false);
  const throughputSampleRef = useRef<{ value: number; at: number } | null>(null);

  const buildAllTimeStatsQuery = useCallback((): StatisticsQuery => {
    const now = Date.now();
    return {
      from: new Date(now - ALL_TIME_STATS_DAYS * 24 * 60 * 60 * 1000).toISOString(),
      to: new Date(now + 60_000).toISOString(),
      bucket: '1d',
    };
  }, []);

  const { data: allTimeStats, refetch: refetchAllTimeStats } = useAlertStatistics({
    filterKey: 'all-time-total',
    buildQuery: buildAllTimeStatsQuery,
    sourceMode,
    refreshIntervalMs: 5_000,
  });

  useEffect(() => {
    let stopped = false;
    let pollingTimer: number | null = null;
    let loadRunning = false;
    const controller = new AbortController();

    const loadKpis = async () => {
      if (stopped || loadRunning) return;
      loadRunning = true;
      try {
        const alertPages: Array<{ items?: unknown[]; has_more?: boolean; next_cursor?: string | null }> =
          [];
        let cursor: string | null = null;
        const seenCursors = new Set<string>();
        do {
          const page = await correlationAlertService.listAlerts(
            { signal_status: 'active', limit: 100, cursor },
            controller.signal
          );
          alertPages.push(page);
          cursor = page.has_more ? page.next_cursor : null;
          if (cursor) {
            if (seenCursors.has(cursor)) throw new Error('Cursor phân trang cảnh báo không hợp lệ.');
            seenCursors.add(cursor);
          }
        } while (cursor);
        if (!stopped) setOpenAlerts(alertPages.reduce((sum, page) => sum + (page.items?.length ?? 0), 0));
      } catch {
        if (!stopped) setOpenAlerts(null);
      }

      try {
        const health = await pipelineService.getHealth(controller.signal);
        if (!stopped) setPipelineHealthError(false);
        const udpAccepted = health.udp_receiver?.accepted_packets;
        const rawCommitted = health.raw_committed ?? health.raw_writer?.committed_raws;
        const counter =
          typeof udpAccepted === 'number'
            ? udpAccepted
            : typeof rawCommitted === 'number'
              ? rawCommitted
              : null;
        if (!stopped && counter !== null) {
          const now = performance.now();
          const previous = throughputSampleRef.current;
          if (previous) {
            const elapsedSeconds = (now - previous.at) / 1000;
            if (elapsedSeconds > 0) {
              setMessageRate(Math.max(0, (counter - previous.value) / elapsedSeconds));
            }
          }
          throughputSampleRef.current = { value: counter, at: now };
        }
      } catch {
        if (!stopped) {
          setMessageRate(null);
          setPipelineHealthError(true);
        }
      } finally {
        loadRunning = false;
        if (!stopped) {
          pollingTimer = window.setTimeout(() => void loadKpis(), 5_000);
        }
      }
    };

    void loadKpis();
    return () => {
      stopped = true;
      controller.abort();
      if (pollingTimer !== null) window.clearTimeout(pollingTimer);
    };
  }, []);

  const hasActiveFilters = useMemo(() => {
    return Boolean(
      appliedCriteria.startTime?.trim() ||
        appliedCriteria.endTime?.trim() ||
        appliedCriteria.hostname?.trim() ||
        appliedCriteria.category?.trim() ||
        (appliedCriteria.vendor && appliedCriteria.vendor !== 'ALL') ||
        (appliedCriteria.severity && appliedCriteria.severity.length > 0)
    );
  }, [appliedCriteria]);

  const displayedEvents = useMemo(() => {
    const hostname = appliedCriteria.hostname?.trim().toLowerCase();
    const cat = appliedCriteria.category?.trim().toLowerCase();
    if (!hostname && !cat) return events;
    return events.filter(
      (e) =>
        (!hostname || e.hostname.toLowerCase().includes(hostname)) &&
        (!cat || (e.category || '').toLowerCase().includes(cat))
    );
  }, [appliedCriteria.category, appliedCriteria.hostname, events]);
  const hasLocalHostnameFilter = Boolean(appliedCriteria.hostname?.trim());
  const hasLocalCategoryFilter = Boolean(appliedCriteria.category?.trim());
  const hasLocalPageFilter = hasLocalHostnameFilter || hasLocalCategoryFilter;
  const localFilterLabel = [
    hasLocalHostnameFilter ? 'hostname' : '',
    hasLocalCategoryFilter ? 'category' : '',
  ]
    .filter(Boolean)
    .join('/');

  const handleApplyFilters = useCallback(() => {
    setSelectedEventForDrawer(null);
    applyFilters();
  }, [applyFilters]);

  const handleResetFilters = useCallback(() => {
    setSelectedEventForDrawer(null);
    resetFilters();
  }, [resetFilters]);

  const appliedScopeKey = useMemo(
    () =>
      JSON.stringify({
        startTime: appliedCriteria.startTime ?? '',
        endTime: appliedCriteria.endTime ?? '',
        hostname: appliedCriteria.hostname ?? '',
        vendor: appliedCriteria.vendor ?? '',
        category: appliedCriteria.category ?? '',
        severity: appliedCriteria.severity ?? [],
      }),
    [appliedCriteria]
  );

  const [drawerScopeKey, setDrawerScopeKey] = useState<string>(appliedScopeKey);
  const handleSelectEvent = useCallback(
    (evt: AlertEvent) => {
      setDrawerScopeKey(appliedScopeKey);
      setSelectedEventForDrawer(evt);
    },
    [appliedScopeKey]
  );

  const activeDrawerEvent =
    !error && drawerScopeKey === appliedScopeKey ? selectedEventForDrawer : null;

  // Xử lý phím tắt mở chi tiết dòng bằng bàn phím (TC-UI-006: A11y Enter / Space)
  const handleKeyDown = (e: React.KeyboardEvent, eventItem: AlertEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      handleSelectEvent(eventItem);
    }
  };

  // Tổng số sự kiện đã nhận từ trước đến nay (không phụ thuộc pageSize của trang 1)
  const totalReceivedEvents = allTimeStats?.summary.total ?? null;
  const totalEventsDisplay = totalReceivedEvents !== null ? totalReceivedEvents : '—';
  const isSystemDegraded = Boolean(error) || pipelineHealthError;
  const systemStatus = isSystemDegraded ? 'DEGRADED' : 'HEALTHY';

  // Thống kê phân bố mức độ RFC 5424 trên trang dữ liệu hiện hành
  const knownSeverityEvents = displayedEvents.filter((e) => e.severity >= 0 && e.severity <= 7);
  const criticalCount = knownSeverityEvents.filter(
    (e) => SEVERITY_COLOR_GROUP(e.severity) === 'critical'
  ).length;
  const majorCount = knownSeverityEvents.filter(
    (e) => SEVERITY_COLOR_GROUP(e.severity) === 'major'
  ).length;
  const warningCount = knownSeverityEvents.filter(
    (e) => SEVERITY_COLOR_GROUP(e.severity) === 'warning'
  ).length;
  const infoCount = knownSeverityEvents.filter(
    (e) => SEVERITY_COLOR_GROUP(e.severity) === 'info'
  ).length;

  return (
    <div className="space-y-6">
      <PipelineOverviewPanel sourceMode={sourceMode} totalEventsDisplay={error ? '—' : totalEventsDisplay} />
      <AlertStatisticsChart sourceMode={sourceMode} />
      {/* Thanh tiêu đề & Bộ chuyển đổi nguồn dữ liệu */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-bold text-white flex flex-wrap items-center gap-2">
            <span>Dòng thời gian cảnh báo mạng viễn thông</span>
            <DataSourceBadge mode="api" />
            {error ? (
              <span className="inline-flex items-center text-xs font-normal px-2 py-0.5 rounded bg-red-500/15 text-red-300 border border-red-500/30">
                <Server className="w-3 h-3 mr-1" /> Lỗi kết nối API
              </span>
            ) : (
              sseStatus !== 'idle' && (
                <span
                  className={`inline-flex items-center text-xs font-normal px-2 py-0.5 rounded border ${
                    sseStatus === 'connected'
                      ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
                      : sseStatus === 'connecting' || sseStatus === 'reconnecting'
                        ? 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30'
                        : sseStatus === 'paused'
                          ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                          : 'bg-rose-500/15 text-rose-300 border-rose-500/30'
                  }`}
                >
                  {sseStatus === 'connected'
                    ? 'SSE: Đã kết nối'
                    : sseStatus === 'connecting'
                      ? 'SSE: Đang kết nối...'
                      : sseStatus === 'reconnecting'
                        ? 'SSE: Đang kết nối lại...'
                        : sseStatus === 'paused'
                          ? 'SSE: Tạm dừng'
                          : 'SSE: Mất kết nối'}
                </span>
              )
            )}
          </h2>
          <p className="text-sm text-slate-400">
            Tra cứu sự kiện chuẩn hóa theo hợp đồng OpenAPI v1.0.0 và phân trang con trỏ
          </p>
        </div>

        {/* Thanh điều khiển SSE realtime */}
        <div
          role="toolbar"
          aria-label="Điều khiển luồng dữ liệu trực tiếp"
          className="flex flex-wrap items-center gap-1.5 bg-[#141619] p-1.5 rounded-lg border border-white/10 text-xs"
        >
          <span className="inline-flex items-center px-2 py-1 rounded font-medium bg-emerald-600 text-white shadow">
            API Lab
          </span>
          <button
            type="button"
            onClick={toggleSsePaused}
            aria-pressed={ssePaused}
            className={`flex items-center space-x-1 px-2.5 py-1 rounded border ml-1 transition ${
              ssePaused
                ? 'bg-amber-500/20 text-amber-300 border-amber-500/30 hover:bg-amber-500/30'
                : 'bg-zinc-900 hover:bg-slate-700 text-slate-200 border-white/15'
            }`}
            title="Tạm dừng hoặc tiếp tục luồng SSE realtime"
          >
            {ssePaused ? (
              <>
                <Play className="w-3.5 h-3.5" />
                <span>Tiếp tục SSE</span>
              </>
            ) : (
              <>
                <Pause className="w-3.5 h-3.5" />
                  <span>Tạm dừng SSE</span>
                </>
              )}
            </button>
          <button
            type="button"
            onClick={() => {
              retry();
              refetchAllTimeStats();
            }}
            disabled={loading}
            className="flex items-center space-x-1 px-2.5 py-1 rounded bg-zinc-900 hover:bg-slate-700 text-slate-200 border border-white/15 ml-1 transition"
            title="Tải lại / Thử lại (Giữ bộ lọc và thay toàn bộ snapshot mới)"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Tải lại</span>
          </button>
        </div>
      </div>

      {/* 4 THẺ KPI TỔNG QUAN (Chỉ hiển thị số liệu có nguồn xác thực) */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        {/* KPI 1: Tổng sự kiện */}
        <div className="p-4 rounded-xl bg-[#141619] border border-white/10">
          <div className="flex items-center justify-between text-cyan-400 mb-2">
            <span className="text-xs font-semibold uppercase tracking-wider">Tổng sự kiện</span>
            <Activity className="w-5 h-5" />
          </div>
          <div className="text-2xl font-bold font-mono text-white">
            {error ? '—' : totalEventsDisplay}
          </div>
          <div className="text-xs text-slate-400 mt-1">
            {error ? 'Lỗi kết nối API' : 'Tổng số sự kiện đã nhận'}
          </div>
        </div>

        {/* KPI 2: Sự cố đang mở */}
        <div className="p-4 rounded-xl bg-[#141619] border border-white/10">
          <div className="flex items-center justify-between text-slate-400 mb-2">
            <span className="text-xs font-semibold uppercase tracking-wider">Sự cố đang mở</span>
            <Layers className="w-5 h-5" />
          </div>
          <div className="text-2xl font-bold font-mono text-white">
            {openAlerts === null ? '—' : openAlerts}
          </div>
          <div className="text-xs text-slate-400 mt-1">
            {openAlerts === null ? 'Chờ dữ liệu API tương quan' : 'Cảnh báo có signal active'}
          </div>
        </div>

        {/* KPI 3: Tốc độ bản tin */}
        <div className="p-4 rounded-xl bg-[#141619] border border-white/10">
          <div className="flex items-center justify-between text-indigo-400 mb-2">
            <span className="text-xs font-semibold uppercase tracking-wider">Tốc độ bản tin</span>
            <Gauge className="w-5 h-5" />
          </div>
          <div className="text-2xl font-bold font-mono text-white">
            {messageRate === null ? '—' : `${messageRate.toFixed(1)} msg/s`}
          </div>
          <div className="text-xs text-slate-400 mt-1">
            {messageRate === null ? 'Chờ số liệu pipeline' : 'Độ tăng counter pipeline/giây'}
          </div>
        </div>

        {/* KPI 4: Trạng thái hệ thống */}
        <div
          className={`p-4 rounded-xl bg-[#141619] border ${
            isSystemDegraded ? 'border-amber-500/40' : 'border-emerald-500/30'
          }`}
        >
          <div
            className={`flex items-center justify-between mb-2 ${
              isSystemDegraded ? 'text-amber-400' : 'text-emerald-400'
            }`}
          >
            <span className="text-xs font-semibold uppercase tracking-wider">Trạng thái hệ thống</span>
            <CheckCircle2 className="w-5 h-5" />
          </div>
          <div
            className={`text-base font-bold mt-1 ${
              isSystemDegraded ? 'text-amber-400' : 'text-emerald-400'
            }`}
          >
            {systemStatus}
          </div>
          <div className="text-xs text-slate-400 mt-1">
            {pipelineHealthError
              ? 'Lỗi kết nối Pipeline Health'
              : error
                ? 'Lỗi kết nối Query API'
                : 'Đang kết nối Query API'}
          </div>
        </div>
      </div>

      {/* Thanh phân bố Mức độ nghiêm trọng (RFC 5424) */}
      <div className="p-4 rounded-xl bg-[#141619] border border-white/10 flex flex-wrap items-center justify-between gap-3 text-xs">
        <span className="font-semibold text-slate-400 uppercase tracking-wide">
          Phân bố mức độ trên trang:
        </span>
        <div className="flex flex-wrap items-center gap-6">
          <span className="flex items-center space-x-1.5 text-red-400">
            <span className="w-2.5 h-2.5 rounded-full bg-red-500" />
            <span>Critical (0–2): <b>{criticalCount}</b></span>
          </span>
          <span className="flex items-center space-x-1.5 text-cyan-400">
            <span className="w-2.5 h-2.5 rounded-full bg-orange-500" />
            <span>Major / Error (3): <b>{majorCount}</b></span>
          </span>
          <span className="flex items-center space-x-1.5 text-amber-400">
            <span className="w-2.5 h-2.5 rounded-full bg-amber-500" />
            <span>Warning (4): <b>{warningCount}</b></span>
          </span>
          <span className="flex items-center space-x-1.5 text-cyan-400">
            <span className="w-2.5 h-2.5 rounded-full bg-orange-500" />
            <span>Info (5–6): <b>{infoCount}</b></span>
          </span>
        </div>
      </div>

      {/* Bộ lọc cảnh báo đa tiêu chí */}
      <AlertFilterPanel
        criteria={filterCriteria}
        onChange={setFilterCriteria}
        onApply={handleApplyFilters}
        onReset={handleResetFilters}
        totalFilteredCount={displayedEvents.length}
        totalCount={!hasLocalPageFilter && totalMatched !== null ? totalMatched : undefined}
        singleSeverityMode={sourceMode === 'api'}
      />

      {/* Khung nội dung Split View: Bảng sự kiện (trái) + Cột chi tiết (phải) */}
      <div className="flex flex-col lg:flex-row items-start gap-4">
        {/* Bảng sự kiện (Event Explorer) */}
        <div className="flex-1 w-full min-w-0 rounded-xl bg-[#141619] border border-white/10 overflow-hidden shadow-xl">
          <div className="p-4 border-b border-white/10 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center space-x-2">
              <h3 className="font-semibold text-white text-sm">
                Bảng sự kiện tiếp nhận (Event Explorer)
              </h3>
              <span className="text-[11px] text-slate-400 flex items-center font-normal">
                <Keyboard className="w-3.5 h-3.5 mr-1 text-cyan-400" /> Hỗ trợ phím Tab + Enter/Space
              </span>
            </div>
            <div className="flex items-center space-x-3 text-xs text-slate-400 font-mono">
              <span>
                Trang <b className="text-white">{pageNumber}</b>
              </span>
              <span className="text-slate-600">|</span>
              <span>
                Hiển thị <b className="text-cyan-400">{displayedEvents.length}</b> bản ghi
                {hasLocalPageFilter
                  ? ` (lọc ${localFilterLabel} trên trang hiện tại)${totalMatched !== null ? ` · Tổng khớp server: ${totalMatched}` : ''}`
                  : totalMatched !== null ? ` / ${totalMatched}` : ''}
              </span>
            </div>
          </div>

          {/* 1. TRẠNG THÁI ĐANG TẢI (LOADING SKELETON) */}
          {loading ? (
            <div className="p-6 space-y-3 animate-pulse" role="status" aria-label="Đang nạp dữ liệu cảnh báo">
              {[1, 2, 3, 4, 5].map((i) => (
                <div key={i} className="h-10 bg-white/5 rounded-lg w-full" />
              ))}
              <p className="text-center text-xs text-slate-500 pt-2">Đang nạp dữ liệu cảnh báo...</p>
            </div>
          ) : error ? (
            <div className="p-4">
              <ApiErrorBanner
                kind={errorKind}
                status={errorStatus}
                message={error}
                title={errorKind === 'unauthorized' && errorStatus === 403 ? 'Yêu cầu đăng nhập lại' : undefined}
                onRetry={retry}
              />
            </div>
          ) : displayedEvents.length === 0 && hasActiveFilters ? (
            /* 3. TRẠNG THÁI RỖNG CHUYÊN BIỆT DO BỘ LỌC (EMPTY FILTER STATE) */
            <div role="status" aria-live="polite" className="p-12 text-center space-y-4">
              <div className="w-12 h-12 bg-cyan-950/40 text-cyan-400 rounded-full flex items-center justify-center mx-auto border border-cyan-500/30">
                <SearchX className="w-6 h-6" />
              </div>
              <div>
                <h4 className="text-white font-semibold text-sm">
                  Không tìm thấy cảnh báo nào khớp với bộ lọc
                </h4>
                <p className="text-xs text-slate-400 mt-1 max-w-md mx-auto">
                  Không có sự kiện nào thỏa mãn toàn bộ tiêu chí lọc hiện tại. Vui lòng điều chỉnh khoảng thời gian, thiết bị, hãng hoặc mức độ nghiêm trọng.
                </p>
              </div>
              <button
                type="button"
                onClick={resetFilters}
                className="inline-flex items-center space-x-2 px-4 py-2 rounded-lg bg-zinc-900 hover:bg-slate-700 text-slate-200 border border-white/15 text-xs font-medium transition shadow-md"
              >
                <RotateCcw className="w-3.5 h-3.5 text-cyan-400" />
                <span>Đặt lại bộ lọc (Reset Filter)</span>
              </button>
              {(hasPrevPage || hasNextPage) && (
                <div className="flex items-center justify-center space-x-2 pt-2">
                  <button
                    type="button"
                    disabled={loading || !hasPrevPage}
                    onClick={goToPrevPage}
                    className={`inline-flex items-center space-x-1 px-3 py-1.5 rounded-lg border text-xs font-medium transition ${
                      loading || !hasPrevPage
                        ? 'bg-[#0a0b0d] text-slate-600 border-white/10/80 cursor-not-allowed opacity-50'
                        : 'bg-zinc-900 text-slate-200 border-white/15 hover:bg-slate-700 hover:text-white cursor-pointer'
                    }`}
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                    <span>Trang trước</span>
                  </button>
                  <span className="px-3 py-1.5 rounded-lg bg-[#0a0b0d] border border-white/10 text-slate-300 font-mono text-xs">
                    Trang {pageNumber}
                  </span>
                  <button
                    type="button"
                    disabled={loading || !hasNextPage}
                    onClick={goToNextPage}
                    className={`inline-flex items-center space-x-1 px-3 py-1.5 rounded-lg border text-xs font-medium transition ${
                      loading || !hasNextPage
                        ? 'bg-[#0a0b0d] text-slate-600 border-white/10/80 cursor-not-allowed opacity-50'
                        : 'bg-zinc-900 text-slate-200 border-white/15 hover:bg-slate-700 hover:text-white cursor-pointer'
                    }`}
                  >
                    <span>Trang sau</span>
                    <ChevronRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              )}
            </div>
          ) : displayedEvents.length === 0 ? (
            /* 4. TRẠNG THÁI RỖNG DỮ LIỆU GỐC (EMPTY DATASET STATE) */
            <div role="status" className="p-12 text-center space-y-3">
              <div className="w-12 h-12 bg-zinc-900 text-slate-500 rounded-full flex items-center justify-center mx-auto">
                <FolderOpen className="w-6 h-6" />
              </div>
              <h4 className="text-white font-semibold text-sm">Không có sự kiện cảnh báo nào</h4>
              <p className="text-xs text-slate-400 max-w-sm mx-auto">
                Nguồn dữ liệu hiện tại chưa ghi nhận bản tin nào trong khoảng thời gian đã chọn.
              </p>
              <button
                type="button"
                onClick={retry}
                className="inline-flex items-center space-x-1.5 px-3.5 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-medium transition"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                <span>Tải lại dữ liệu</span>
              </button>
            </div>
          ) : (
            /* 5. BẢNG DỮ LIỆU ĐẦY ĐỦ VÀ PHÂN TRANG CON TRỎ */
            <>
              <div className="overflow-x-auto">
                <table
                  className="w-full text-left text-sm text-slate-300"
                  aria-label="Danh sách sự kiện cảnh báo"
                >
                  <thead className="bg-white/5 text-slate-400 text-xs uppercase font-mono tracking-wider">
                    <tr>
                      <th scope="col" className="py-3 px-3 w-8"></th>
                      <th scope="col" className="py-3 px-4">Thời gian (ICT / UTC+7)</th>
                      <th scope="col" className="py-3 px-4">Mức độ</th>
                      <th scope="col" className="py-3 px-4">Thiết bị (Hostname)</th>
                      <th scope="col" className="py-3 px-4">Vendor</th>
                      <th scope="col" className="py-3 px-4">IP Nguồn (Lab 10.10.x)</th>
                      <th scope="col" className="py-3 px-4">Tiến trình</th>
                      <th scope="col" className="py-3 px-4">Thông điệp chuẩn hóa</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800 font-sans">
                    {displayedEvents.map((evt) => {
                      const isSelected =
                        selectedEventForDrawer?.id === evt.id &&
                        (selectedEventForDrawer?.received_at ?? '') === (evt.received_at ?? '');
                      return (
                        <tr
                          key={`${evt.id}-${evt.received_at ?? evt.event_timestamp}`}
                          tabIndex={0}
                          role="button"
                          aria-label={`Xem chi tiết cảnh báo từ ${evt.hostname}`}
                          onClick={() => handleSelectEvent(evt)}
                          onKeyDown={(e) => handleKeyDown(e, evt)}
                          className={`cursor-pointer transition hover:bg-white/5 focus:outline-none focus:ring-1 focus:ring-cyan-500 ${
                            isSelected ? 'bg-cyan-950/30 border-l-2 border-cyan-400' : ''
                          }`}
                        >
                          <td className="py-3 px-3 text-slate-500">
                            <ChevronRight
                              className={`w-4 h-4 transition ${
                                isSelected ? 'text-cyan-400 translate-x-0.5' : ''
                              }`}
                            />
                          </td>
                          <td className="py-3 px-4 font-mono text-xs text-slate-400 whitespace-nowrap">
                            {new Date(evt.event_timestamp).toLocaleTimeString('vi-VN', {
                              timeZone: 'Asia/Ho_Chi_Minh',
                            })}
                          </td>
                          <td className="py-3 px-4 whitespace-nowrap">
                            <SeverityBadge
                              severity={evt.severity}
                              severityLabel={evt.severity_label}
                            />
                          </td>
                          <td className="py-3 px-4 font-semibold text-white whitespace-nowrap">
                            {evt.hostname}
                          </td>
                          <td className="py-3 px-4 font-mono text-xs text-cyan-400 whitespace-nowrap">
                            {evt.vendor}
                          </td>
                          <td className="py-3 px-4 font-mono text-xs text-slate-400 whitespace-nowrap">
                            {evt.source_ip}
                          </td>
                          <td className="py-3 px-4 font-mono text-xs text-slate-500 whitespace-nowrap">
                            {evt.program || '—'}
                          </td>
                          <td
                            className="py-3 px-4 text-slate-300 text-xs max-w-md truncate"
                            title={evt.message}
                          >
                            {evt.message}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {/* THANH ĐIỀU KHIỂN PHÂN TRANG CON TRỎ (TC-UI-003) */}
              <nav
                aria-label="Phân trang danh sách sự kiện"
                className="p-4 border-t border-white/10 bg-[#141619] flex flex-wrap items-center justify-between gap-3 text-xs"
              >
                <div className="flex items-center space-x-3 text-slate-400">
                  <span>
                    Hiển thị <b className="text-white font-mono">{displayedEvents.length}</b> bản ghi trên trang{' '}
                    <b className="text-cyan-400 font-mono">{pageNumber}</b>
                    {hasLocalPageFilter && ` (lọc ${localFilterLabel} trên trang hiện tại)`}
                    {totalMatched !== null && (
                      <>
                        {' '}
                        (Tổng khớp: <b className="text-white font-mono">{totalMatched}</b>)
                      </>
                    )}
                  </span>

                  <label htmlFor="events-page-size" className="sr-only">
                    Số bản ghi mỗi trang
                  </label>
                  <select
                    id="events-page-size"
                    value={pageSize}
                    disabled={loading}
                    onChange={(e) => setPageSize(Number(e.target.value))}
                    className="bg-[#0a0b0d] border border-white/10 rounded-md px-2 py-1 text-xs text-slate-300 font-mono focus:outline-none focus:border-cyan-500 disabled:opacity-50 disabled:cursor-not-allowed"
                    aria-label="Số bản ghi mỗi trang"
                  >
                    {PAGE_SIZE_OPTIONS.map((size) => (
                      <option key={size} value={size}>
                        {size} dòng / trang
                      </option>
                    ))}
                  </select>
                </div>

                <div className="flex items-center space-x-2">
                  <button
                    type="button"
                    disabled={loading || !hasPrevPage}
                    aria-label="Về trang trước"
                    onClick={goToPrevPage}
                    className={`inline-flex items-center space-x-1 px-3 py-1.5 rounded-lg border text-xs font-medium transition ${
                      loading || !hasPrevPage
                        ? 'bg-[#0a0b0d] text-slate-600 border-white/10/80 cursor-not-allowed opacity-50'
                        : 'bg-zinc-900 text-slate-200 border-white/15 hover:bg-slate-700 hover:text-white cursor-pointer'
                    }`}
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                    <span>Trang trước</span>
                  </button>

                  <div
                    aria-current="page"
                    className="px-3 py-1.5 rounded-lg bg-[#0a0b0d] border border-white/10 text-slate-300 font-mono text-xs"
                  >
                    Trang {pageNumber}
                  </div>

                  <button
                    type="button"
                    disabled={loading || !hasNextPage}
                    aria-label="Sang trang sau"
                    onClick={goToNextPage}
                    className={`inline-flex items-center space-x-1 px-3 py-1.5 rounded-lg border text-xs font-medium transition ${
                      loading || !hasNextPage
                        ? 'bg-[#0a0b0d] text-slate-600 border-white/10/80 cursor-not-allowed opacity-50'
                        : 'bg-zinc-900 text-slate-200 border-white/15 hover:bg-slate-700 hover:text-white cursor-pointer'
                    }`}
                  >
                    <span>Trang sau</span>
                    <ChevronRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </nav>
            </>
          )}
        </div>

        {/* Cửa sổ chi tiết dạng Cột kế bên */}
        <AlertDetailDrawer
          event={activeDrawerEvent}
          isOpen={Boolean(activeDrawerEvent)}
          onClose={() => setSelectedEventForDrawer(null)}
        />
      </div>
    </div>
  );
};

export default DashboardOverviewPage;
