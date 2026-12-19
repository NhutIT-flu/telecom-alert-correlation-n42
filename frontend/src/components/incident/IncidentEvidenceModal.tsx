import React from 'react';
import { X, Loader2, AlertTriangle } from 'lucide-react';
import type { IncidentDetailResponse } from '../../types/incident';

interface IncidentEvidenceModalProps {
  isOpen: boolean;
  loading: boolean;
  error: string | null;
  detail: IncidentDetailResponse | null;
  onClose: () => void;
}

export const IncidentEvidenceModal: React.FC<IncidentEvidenceModalProps> = ({
  isOpen,
  loading,
  error,
  detail,
  onClose,
}) => {
  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
      <div className="w-full max-w-3xl rounded-xl bg-[#141619] border border-white/15 shadow-2xl overflow-hidden">
        <div className="px-5 py-4 border-b border-white/10 flex items-center justify-between">
          <h3 className="text-base font-semibold text-white">
            Chi tiết sự cố & Cảnh báo bằng chứng
          </h3>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-white/10"
            aria-label="Đóng"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="p-5 max-h-[70vh] overflow-y-auto space-y-4">
          {loading && (
            <div className="py-10 flex items-center justify-center space-x-2 text-slate-400">
              <Loader2 className="w-5 h-5 animate-spin text-cyan-400" />
              <span className="text-sm">Đang tải cảnh báo bằng chứng...</span>
            </div>
          )}

          {!loading && error && (
            <div className="p-4 rounded-lg bg-red-500/10 border border-red-500/30 text-red-300 text-sm flex items-center space-x-2">
              <AlertTriangle className="w-4 h-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {!loading && !error && detail && (
            <>
              <div className="p-4 rounded-lg bg-[#0a0b0d] border border-white/10 flex items-start justify-between gap-3 text-xs">
                <div className="space-y-1">
                  <div className="text-sm font-bold text-white">
                    {detail.incident.id} — {detail.incident.title}
                  </div>
                  <div className="text-slate-400">
                    Thiết bị: <span className="text-slate-200">{detail.incident.device}</span> | Mức độ:{' '}
                    <span className="text-slate-200">{detail.incident.severity}</span> | Trạng thái:{' '}
                    <span className="text-slate-200">{detail.incident.status}</span>
                  </div>
                </div>
                {detail.incident.canAcknowledge && (
                  <button
                    type="button"
                    disabled
                    title="Thao tác xác nhận trạng thái đang chờ API N42-46"
                    className="shrink-0 px-3 py-1.5 rounded-lg text-xs font-medium bg-cyan-500/20 text-cyan-300 border border-cyan-500/30 cursor-not-allowed"
                  >
                    Xác nhận sự cố
                  </button>
                )}
              </div>

              {detail.evidenceAlerts.length === 0 ? (
                <div className="p-6 rounded-lg bg-[#0a0b0d] border border-white/10 text-center text-slate-400 text-xs">
                  Sự cố này hiện chưa có cảnh báo bằng chứng đi kèm.
                </div>
              ) : (
                <div className="space-y-2">
                  {detail.evidenceAlerts.map((alert) => (
                    <div
                      key={alert.id}
                      className="p-3 rounded-lg bg-[#0a0b0d] border border-white/10 text-xs space-y-1.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center space-x-2">
                          <span className="font-mono text-cyan-400">{alert.id}</span>
                          <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-red-500/15 text-red-300 border border-red-500/30">
                            {alert.severity}
                          </span>
                        </div>
                        <span className="font-mono text-slate-400">{alert.timestamp}</span>
                      </div>
                      <div className="text-slate-200">{alert.message}</div>
                      <div className="text-[11px] text-slate-400">
                        Thiết bị: <span className="text-slate-300">{alert.device}</span>
                        {alert.interfaceName ? ` | Cổng: ${alert.interfaceName}` : ''}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};
