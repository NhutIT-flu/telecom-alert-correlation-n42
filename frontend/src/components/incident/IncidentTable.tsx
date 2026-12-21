import React from 'react';
import { AlertOctagon, ChevronRight, Loader2 } from 'lucide-react';
import type { Incident } from '../../types/incident';

interface IncidentTableProps {
  incidents: Incident[];
  loading: boolean;
  error: string | null;
  onSelectIncident: (incidentId: string) => void;
}

export const IncidentTable: React.FC<IncidentTableProps> = ({
  incidents,
  loading,
  error,
  onSelectIncident,
}) => {
  if (loading) {
    return (
      <div className="p-8 rounded-xl bg-[#141619] border border-white/10 flex items-center justify-center space-x-2 text-slate-400">
        <Loader2 className="w-5 h-5 animate-spin text-cyan-400" />
        <span className="text-sm">Đang tải danh sách sự cố...</span>
      </div>
    );
  }

  if (error) {
    return (
      <div className="p-6 rounded-xl bg-red-500/10 border border-red-500/30 text-red-300 text-sm">
        {error}
      </div>
    );
  }

  if (incidents.length === 0) {
    return (
      <div className="p-8 rounded-xl bg-[#141619] border border-white/10 text-center text-slate-400 text-sm">
        Không có sự cố nào phù hợp với bộ lọc hiện tại.
      </div>
    );
  }

  return (
    <div className="rounded-xl bg-[#141619] border border-white/10 overflow-hidden">
      <table className="w-full text-left text-xs">
        <thead className="bg-[#0a0b0d] text-slate-400 uppercase border-b border-white/10">
          <tr>
            <th className="px-4 py-3">Mã sự cố</th>
            <th className="px-4 py-3">Tiêu đề / Thiết bị</th>
            <th className="px-4 py-3">Mức độ</th>
            <th className="px-4 py-3">Trạng thái</th>
            <th className="px-4 py-3">Cảnh báo con</th>
            <th className="px-4 py-3">Cập nhật gần nhất</th>
            <th className="px-4 py-3 text-right">Chi tiết</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-white/5 text-slate-200">
          {incidents.map((incident) => (
            <tr
              key={incident.id}
              onClick={() => onSelectIncident(incident.id)}
              className="hover:bg-white/5 cursor-pointer transition-colors"
            >
              <td className="px-4 py-3 font-mono text-cyan-400 font-medium">{incident.id}</td>
              <td className="px-4 py-3">
                <div className="font-medium text-white flex items-center space-x-1.5">
                  <AlertOctagon className="w-3.5 h-3.5 text-red-400 shrink-0" />
                  <span>{incident.title}</span>
                </div>
                <div className="text-[11px] text-slate-400 mt-0.5">
                  {incident.device} {incident.deviceIp ? `(${incident.deviceIp})` : ''}
                </div>
              </td>
              <td className="px-4 py-3 font-semibold">{incident.severity}</td>
              <td className="px-4 py-3">{incident.status}</td>
              <td className="px-4 py-3 font-mono">{incident.alertCount}</td>
              <td className="px-4 py-3 font-mono text-slate-400">{incident.lastSeen}</td>
              <td className="px-4 py-3 text-right">
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectIncident(incident.id);
                  }}
                  aria-label={`Xem chi tiết sự cố ${incident.id}`}
                  className="p-1 rounded hover:bg-white/10 focus:outline-none focus:ring-1 focus:ring-cyan-400 text-slate-400 hover:text-white inline-flex items-center"
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};
