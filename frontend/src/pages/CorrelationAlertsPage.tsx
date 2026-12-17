import React, { useEffect, useState } from 'react';
import { Layers, Search, RotateCcw } from 'lucide-react';
import { IncidentTable } from '../components/incident/IncidentTable';
import { IncidentEvidenceModal } from '../components/incident/IncidentEvidenceModal';
import { incidentService } from '../services/incidentService';
import type {
  Incident,
  IncidentDetailResponse,
  IncidentFilterParams,
  IncidentSeverity,
  IncidentStatus,
} from '../types/incident';

export const CorrelationAlertsPage: React.FC = () => {
  const [filters, setFilters] = useState<IncidentFilterParams>({
    search: '',
    severity: 'ALL',
    status: 'ALL',
    page: 1,
    pageSize: 10,
  });

  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [loadingList, setLoadingList] = useState<boolean>(false);
  const [listError, setListError] = useState<string | null>(null);

  const [selectedIncidentId, setSelectedIncidentId] = useState<string | null>(null);
  const [detail, setDetail] = useState<IncidentDetailResponse | null>(null);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();

    const loadIncidents = async () => {
      await Promise.resolve();
      if (controller.signal.aborted) return;
      setLoadingList(true);
      setListError(null);

      try {
        const res = await incidentService.getIncidents(filters, controller.signal);
        if (!controller.signal.aborted) {
          setIncidents(res.items);
        }
      } catch (err: unknown) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (!controller.signal.aborted) {
          setListError(err instanceof Error ? err.message : 'Không thể tải danh sách sự cố.');
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoadingList(false);
        }
      }
    };

    void loadIncidents();
    return () => controller.abort();
  }, [filters]);

  useEffect(() => {
    if (!selectedIncidentId) return;

    const controller = new AbortController();

    const loadDetail = async () => {
      await Promise.resolve();
      if (controller.signal.aborted) return;
      setLoadingDetail(true);
      setDetailError(null);

      try {
        const res = await incidentService.getIncidentDetail(selectedIncidentId, controller.signal);
        if (!controller.signal.aborted) {
          setDetail(res);
        }
      } catch (err: unknown) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        if (!controller.signal.aborted) {
          setDetailError(
            err instanceof Error ? err.message : 'Không thể tải chi tiết cảnh báo bằng chứng.'
          );
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoadingDetail(false);
        }
      }
    };

    void loadDetail();
    return () => controller.abort();
  }, [selectedIncidentId]);

  const handleResetFilters = () => {
    setFilters({
      search: '',
      severity: 'ALL',
      status: 'ALL',
      page: 1,
      pageSize: 10,
    });
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-xl font-bold text-white flex items-center space-x-2">
          <Layers className="w-5 h-5 text-cyan-400" />
          <span>Sự kiện gom nhóm & Cảnh báo từ luật tương quan (Incident Explorer)</span>
        </h2>
        <p className="text-sm text-slate-400">
          Theo dõi danh sách sự cố tương quan và mở chi tiết cảnh báo bằng chứng (N42-47)
        </p>
      </div>

      {/* Bộ lọc sự cố (giữ nguyên trạng thái khi đóng/mở chi tiết) */}
      <div className="p-4 rounded-xl bg-[#141619] border border-white/10 flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[220px]">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={filters.search ?? ''}
            onChange={(e) =>
              setFilters((prev) => ({ ...prev, search: e.target.value, page: 1 }))
            }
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
          className="px-3 py-2 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-slate-300 flex items-center space-x-1.5"
        >
          <RotateCcw className="w-3.5 h-3.5" />
          <span>Đặt lại</span>
        </button>
      </div>

      <IncidentTable
        incidents={incidents}
        loading={loadingList}
        error={listError}
        onSelectIncident={(id) => setSelectedIncidentId(id)}
      />

      <IncidentEvidenceModal
        isOpen={selectedIncidentId !== null}
        loading={loadingDetail}
        error={detailError}
        detail={detail}
        onClose={() => {
          setSelectedIncidentId(null);
          setDetail(null);
          setDetailError(null);
        }}
      />
    </div>
  );
};

export default CorrelationAlertsPage;
