import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Layers, Search, RotateCcw, Download } from 'lucide-react';
import type {
  Incident,
  IncidentDetailResponse,
  IncidentFilterParams,
  IncidentSeverity,
  IncidentStatus,
} from '../types/incident';
import { incidentService } from '../services/incidentService';
import { IncidentTable } from '../components/incident/IncidentTable';
import { IncidentEvidenceModal } from '../components/incident/IncidentEvidenceModal';

const FILTER_STORAGE_KEY = 'n42_47_incident_filters';

const DEFAULT_FILTERS: IncidentFilterParams = {
  search: '',
  severity: 'ALL',
  status: 'ALL',
  page: 1,
  pageSize: 10,
};

const VALID_SEVERITIES = new Set(['ALL', 'CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'INFO']);
const VALID_STATUSES = new Set(['ALL', 'OPEN', 'ACKNOWLEDGED', 'RESOLVED']);

const loadSavedFilters = (): IncidentFilterParams => {
  try {
    const raw = sessionStorage.getItem(FILTER_STORAGE_KEY);
    if (!raw) return DEFAULT_FILTERS;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return DEFAULT_FILTERS;
    }
    const obj = parsed as Record<string, unknown>;
    return {
      search: typeof obj.search === 'string' ? obj.search : '',
      severity:
        typeof obj.severity === 'string' && VALID_SEVERITIES.has(obj.severity)
          ? (obj.severity as IncidentSeverity | 'ALL')
          : 'ALL',
      status:
        typeof obj.status === 'string' && VALID_STATUSES.has(obj.status)
          ? (obj.status as IncidentStatus | 'ALL')
          : 'ALL',
      page: typeof obj.page === 'number' && Number.isInteger(obj.page) && obj.page > 0 ? obj.page : 1,
      pageSize:
        typeof obj.pageSize === 'number' && Number.isInteger(obj.pageSize) && obj.pageSize > 0
          ? obj.pageSize
          : 10,
    };
  } catch {
    return DEFAULT_FILTERS;
  }
};

export const CorrelationAlertsPage: React.FC = () => {
  const [filters, setFilters] = useState<IncidentFilterParams>(loadSavedFilters);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [totalIncidents, setTotalIncidents] = useState<number>(0);
  const [loadingList, setLoadingList] = useState<boolean>(false);
  const [listError, setListError] = useState<string | null>(null);

  const [selectedIncidentId, setSelectedIncidentId] = useState<string | null>(null);
  const [detail, setDetail] = useState<IncidentDetailResponse | null>(null);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const listAbortRef = useRef<AbortController | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);
  const listRequestIdRef = useRef<number>(0);
  const detailRequestIdRef = useRef<number>(0);

  useEffect(() => {
    try {
      sessionStorage.setItem(FILTER_STORAGE_KEY, JSON.stringify(filters));
    } catch {
      // Bỏ qua lỗi storage nếu trình duyệt chặn
    }
  }, [filters]);

  const fetchIncidents = useCallback(async (currentFilters: IncidentFilterParams) => {
    listAbortRef.current?.abort();
    const controller = new AbortController();
    listAbortRef.current = controller;
    const reqId = ++listRequestIdRef.current;

    setIncidents([]);
    setTotalIncidents(0);
    setLoadingList(true);
    setListError(null);
    try {
      const res = await incidentService.getIncidents(currentFilters, controller.signal);
      if (reqId !== listRequestIdRef.current) return;
      const maxPage = Math.max(1, Math.ceil(res.total / (currentFilters.pageSize ?? 10)));
      if ((currentFilters.page ?? 1) > maxPage) {
        setFilters((prev) => ({ ...prev, page: maxPage }));
        return;
      }
      setIncidents(res.items);
      setTotalIncidents(res.total);
    } catch (err) {
      if ((err as Error).name === 'AbortError' || reqId !== listRequestIdRef.current) return;
      setListError((err as Error).message || 'Không thể tải danh sách sự cố.');
    } finally {
      if (!controller.signal.aborted && reqId === listRequestIdRef.current) {
        setLoadingList(false);
      }
    }
  }, []);

  useEffect(() => {
    const timer = queueMicrotask(() => {
      fetchIncidents(filters);
    });
    void timer;

    return () => {
      listAbortRef.current?.abort();
    };
  }, [filters, fetchIncidents]);

  const handleSelectIncident = async (incidentId: string) => {
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    const reqId = ++detailRequestIdRef.current;

    setSelectedIncidentId(incidentId);
    setDetail(null);
    setDetailError(null);
    setLoadingDetail(true);

    try {
      const res = await incidentService.getIncidentDetail(incidentId, controller.signal);
      if (reqId !== detailRequestIdRef.current) return;
      setDetail(res);
    } catch (err) {
      if ((err as Error).name === 'AbortError' || reqId !== detailRequestIdRef.current) return;
      setDetailError((err as Error).message || 'Lỗi khi tải chi tiết sự cố.');
    } finally {
      if (!controller.signal.aborted && reqId === detailRequestIdRef.current) {
        setLoadingDetail(false);
      }
    }
  };

  const handleCloseModal = () => {
    detailAbortRef.current?.abort();
    setSelectedIncidentId(null);
    setDetail(null);
    setDetailError(null);
  };

  const handleResetFilters = () => {
    setFilters({ search: '', severity: 'ALL', status: 'ALL', page: 1, pageSize: 10 });
  };

  const pageSize = filters.pageSize ?? 10;
  const totalPages = Math.max(1, Math.ceil(totalIncidents / pageSize));
  const currentPage = Math.min(filters.page ?? 1, totalPages);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h2 className="text-xl font-bold text-white flex items-center space-x-2">
            <Layers className="w-5 h-5 text-cyan-400" />
            <span>Sự kiện gom nhóm & Cảnh báo từ luật tương quan (Incident Explorer)</span>
          </h2>
          <p className="text-sm text-slate-400">
            Danh sách sự cố và cảnh báo bằng chứng liên quan (N42-47 · Dữ liệu mô phỏng theo đặc tả N42-46)
          </p>
        </div>

        <button
          type="button"
          disabled
          title="Xuất dữ liệu theo N42-63 (đang chờ tích hợp)"
          className="inline-flex items-center space-x-1.5 px-3 py-2 rounded-lg text-xs font-medium bg-white/5 text-slate-400 border border-white/10 cursor-not-allowed"
        >
          <Download className="w-4 h-4" />
          <span>Xuất dữ liệu (N42-63)</span>
        </button>
      </div>

      {/* Bộ lọc sự cố (giữ trạng thái qua sessionStorage) */}
      <div className="p-4 rounded-xl bg-[#141619] border border-white/10 flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[220px]">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={filters.search ?? ''}
            onChange={(e) => setFilters((prev) => ({ ...prev, search: e.target.value, page: 1 }))}
            placeholder="Tìm theo mã sự cố, tiêu đề hoặc thiết bị..."
            className="w-full pl-9 pr-3 py-2 rounded-lg bg-[#0a0b0d] border border-white/10 text-xs text-white placeholder-slate-500 focus:outline-none focus:border-cyan-500"
          />
        </div>

        <select
          value={filters.severity ?? 'ALL'}
          onChange={(e) =>
            setFilters((prev) => ({
              ...prev,
              severity: e.target.value as IncidentSeverity | 'ALL',
              page: 1,
            }))
          }
          className="px-3 py-2 rounded-lg bg-[#0a0b0d] border border-white/10 text-xs text-slate-200 focus:outline-none focus:border-cyan-500"
        >
          <option value="ALL">Tất cả mức độ</option>
          <option value="CRITICAL">CRITICAL</option>
          <option value="HIGH">HIGH</option>
          <option value="MEDIUM">MEDIUM</option>
          <option value="LOW">LOW</option>
          <option value="INFO">INFO</option>
        </select>

        <select
          value={filters.status ?? 'ALL'}
          onChange={(e) =>
            setFilters((prev) => ({
              ...prev,
              status: e.target.value as IncidentStatus | 'ALL',
              page: 1,
            }))
          }
          className="px-3 py-2 rounded-lg bg-[#0a0b0d] border border-white/10 text-xs text-slate-200 focus:outline-none focus:border-cyan-500"
        >
          <option value="ALL">Tất cả trạng thái</option>
          <option value="OPEN">OPEN</option>
          <option value="ACKNOWLEDGED">ACKNOWLEDGED</option>
          <option value="RESOLVED">RESOLVED</option>
        </select>

        <button
          type="button"
          onClick={handleResetFilters}
          className="inline-flex items-center space-x-1.5 px-3 py-2 rounded-lg text-xs font-medium bg-white/5 hover:bg-white/10 text-slate-300 border border-white/10"
        >
          <RotateCcw className="w-3.5 h-3.5" />
          <span>Đặt lại</span>
        </button>
      </div>

      <IncidentTable
        incidents={incidents}
        loading={loadingList}
        error={listError}
        onSelectIncident={handleSelectIncident}
      />

      {totalIncidents > 0 && (
        <div className="flex items-center justify-between px-4 py-3 rounded-xl bg-[#141619] border border-white/10 text-xs text-slate-300">
          <span>
            Tổng <strong className="text-white">{totalIncidents}</strong> sự cố · Trang{' '}
            <strong className="text-white">{currentPage}</strong> / {totalPages}
          </span>
          <div className="flex items-center space-x-2">
            <button
              type="button"
              disabled={loadingList || currentPage <= 1}
              onClick={() => setFilters((prev) => ({ ...prev, page: Math.max(1, currentPage - 1) }))}
              className="px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed border border-white/10"
            >
              Trang trước
            </button>
            <button
              type="button"
              disabled={loadingList || currentPage >= totalPages}
              onClick={() =>
                setFilters((prev) => ({ ...prev, page: Math.min(totalPages, currentPage + 1) }))
              }
              className="px-3 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed border border-white/10"
            >
              Trang sau
            </button>
          </div>
        </div>
      )}

      <IncidentEvidenceModal
        isOpen={selectedIncidentId !== null}
        loading={loadingDetail}
        error={detailError}
        detail={detail}
        onClose={handleCloseModal}
      />
    </div>
  );
};

export default CorrelationAlertsPage;
