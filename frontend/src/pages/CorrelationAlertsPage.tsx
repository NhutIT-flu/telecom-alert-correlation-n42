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

const loadSavedFilters = (): IncidentFilterParams => {
  try {
    const raw = sessionStorage.getItem(FILTER_STORAGE_KEY);
    if (!raw) return { search: '', severity: 'ALL', status: 'ALL', page: 1, pageSize: 10 };
    return JSON.parse(raw) as IncidentFilterParams;
  } catch {
    return { search: '', severity: 'ALL', status: 'ALL', page: 1, pageSize: 10 };
  }
};

export const CorrelationAlertsPage: React.FC = () => {
  const [filters, setFilters] = useState<IncidentFilterParams>(loadSavedFilters);
  const [incidents, setIncidents] = useState<Incident[]>([]);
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
    setLoadingList(true);
    setListError(null);
    try {
      const res = await incidentService.getIncidents(currentFilters, controller.signal);
      if (reqId !== listRequestIdRef.current) return;
      setIncidents(res.items);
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
    const controller = new AbortController();
    listAbortRef.current?.abort();
    listAbortRef.current = controller;

    queueMicrotask(() => {
      if (!controller.signal.aborted) {
        fetchIncidents(filters);
      }
    });

    return () => controller.abort();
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
