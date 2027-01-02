import React, { useState } from 'react';
import {
  Filter,
  RotateCcw,
  Calendar,
  Clock,
  Server,
  Layers,
  AlertCircle,
  ChevronDown,
  ChevronUp,
  Check,
} from 'lucide-react';
import type { FilterCriteria, TimePreset } from '../../types';
import { filterService } from '../../services/filterService';
import { SEVERITY_LABEL, SEVERITY_COLOR_GROUP } from '../../types';

export interface AlertFilterPanelProps {
  criteria: FilterCriteria;
  onChange: (criteria: FilterCriteria) => void;
  onApply: () => void;
  onReset: () => void;
  totalFilteredCount?: number;
  totalCount?: number;
  className?: string;
  /** Chế độ API Lab: chỉ cho chọn 1 severity hoặc Tất cả theo OpenAPI v1.0.0 */
  singleSeverityMode?: boolean;
}

const VENDOR_OPTIONS = [
  { value: '', label: 'Tất cả hãng (All)' },
  { value: 'CISCO', label: 'Cisco IOS-XE' },
  { value: 'HUAWEI', label: 'Huawei VRP' },
  { value: 'LINUX', label: 'Linux OS' },
  { value: 'RFC5424', label: 'RFC 5424 Generic' },
  { value: 'RFC3164', label: 'RFC 3164 Legacy' },
];

const PRESET_OPTIONS: { id: TimePreset; label: string }[] = [
  { id: 'all', label: 'Tất cả' },
  { id: '15m', label: '15 phút' },
  { id: '1h', label: '1 giờ' },
  { id: '6h', label: '6 giờ' },
  { id: '24h', label: '24 giờ' },
  { id: '7d', label: '7 ngày' },
];

const ALL_SEVERITIES = [0, 1, 2, 3, 4, 5, 6, 7];

/**
 * Component Giao diện Bộ lọc Cảnh báo Đa tiêu chí (Module M7)
 * Đáp ứng các yêu cầu thẻ N42-28 & Đặc tả Sprint 2:
 * - AC 1: Lọc kết hợp đa tiêu chí (Thời gian, Thiết bị, Hãng, Mức độ, Từ khóa)
 * - AC 2: Báo lỗi inline khi thời gian đảo chiều (startTime > endTime)
 * - A11y: Đầy đủ id/htmlFor, role, aria-label, aria-pressed, keyboard focus
 * - Chuẩn hóa màu sắc NOC Dark Theme, loại bỏ thông tin đánh dấu nội bộ
 */
export const AlertFilterPanel: React.FC<AlertFilterPanelProps> = ({
  criteria,
  onChange,
  onApply,
  onReset,
  totalFilteredCount,
  totalCount,
  className = '',
  singleSeverityMode = false,
}) => {
  const [isExpanded, setIsExpanded] = useState<boolean>(false);
  const [activePreset, setActivePreset] = useState<TimePreset>('all');

  // Kiểm tra tính hợp lệ của bộ lọc hiện tại (bắt lỗi thời gian đảo theo AC 2)
  const validation = filterService.validateCriteria(criteria);

  // Xử lý khi chọn nhanh Preset thời gian
  const handlePresetSelect = (preset: TimePreset) => {
    setActivePreset(preset);
    const range = filterService.getTimePresetRange(preset);
    onChange({
      ...criteria,
      startTime: range.startTime,
      endTime: range.endTime,
    });
  };

  // Xử lý bật/tắt chọn Severity (đơn chọn cho API Lab, đa chọn cho Mock)
  const handleSeverityToggle = (sev: number) => {
    const current = criteria.severity || [];
    if (singleSeverityMode) {
      const next = current.includes(sev) ? [] : [sev];
      onChange({ ...criteria, severity: next });
      return;
    }
    const next = current.includes(sev)
      ? current.filter((s) => s !== sev)
      : [...current, sev].sort((a, b) => a - b);
    onChange({ ...criteria, severity: next });
  };

  // Chọn toàn bộ hoặc bỏ chọn toàn bộ Severity
  const handleSelectAllSeverities = () => {
    if (singleSeverityMode) {
      onChange({ ...criteria, severity: [] });
      return;
    }
    const current = criteria.severity || [];
    if (current.length === ALL_SEVERITIES.length) {
      onChange({ ...criteria, severity: [] });
    } else {
      onChange({ ...criteria, severity: [...ALL_SEVERITIES] });
    }
  };

  return (
    <section
      role="region"
      aria-label="Bộ lọc cảnh báo đa chiều"
      className={`rounded-xl border border-white/10 bg-[#141619]/80 backdrop-blur-sm shadow-xl transition-all ${className}`}
    >
      {/* Tiêu đề & Thanh trạng thái thu gọn */}
      <div className="flex items-center justify-between px-5 py-3.5 border-b border-white/10/80">
        <div className="flex items-center space-x-3">
          <div className="p-1.5 rounded-lg bg-cyan-500/15 text-cyan-400 border border-cyan-500/20">
            <Filter className="w-4 h-4" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-white tracking-wide">
              Bộ lọc cảnh báo đa chiều
            </h3>
            <p className="text-xs text-slate-400">
              Lọc theo thời gian UTC, thiết bị, hãng và mức độ RFC 5424
            </p>
          </div>
        </div>

        <div className="flex items-center space-x-3">
          {totalCount !== undefined && totalFilteredCount !== undefined && (
            <div className="text-xs font-mono text-slate-400 bg-zinc-900/60 px-2.5 py-1 rounded-md border border-white/15/50">
              Khớp:{' '}
              <span className="text-cyan-400 font-bold">
                {totalFilteredCount}
              </span>
              /{totalCount}
            </div>
          )}

          <button
            type="button"
            onClick={() => setIsExpanded(!isExpanded)}
            aria-expanded={isExpanded}
            aria-label={isExpanded ? 'Thu gọn bộ lọc' : 'Mở rộng bộ lọc'}
            className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-zinc-900 transition"
            title={isExpanded ? 'Thu gọn bộ lọc' : 'Mở rộng bộ lọc'}
          >
            {isExpanded ? (
              <ChevronUp className="w-4 h-4" />
            ) : (
              <ChevronDown className="w-4 h-4" />
            )}
          </button>
        </div>
      </div>

      {/* Nội dung chi tiết bộ lọc */}
      {isExpanded && (
        <div className="p-5 space-y-4">
          {/* Cảnh báo lỗi inline khi thời gian đảo chiều (AC 2) */}
          {!validation.isValid && (
            <div
              role="alert"
              aria-live="assertive"
              className="flex items-center space-x-2 p-3 rounded-lg bg-red-950/40 border border-red-500/40 text-red-300 text-xs animate-shake"
            >
              <AlertCircle className="w-4 h-4 text-red-400 shrink-0" />
              <span>{validation.errorMessage}</span>
            </div>
          )}

          {/* Hàng 1: Khoảng thời gian & Preset */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-slate-300 flex items-center space-x-1.5">
                <Clock className="w-3.5 h-3.5 text-cyan-400" />
                <span>Khoảng thời gian (UTC)</span>
              </span>

              {/* Các nút chọn nhanh Preset */}
              <div
                role="group"
                aria-label="Chọn nhanh khoảng thời gian"
                className="flex items-center space-x-1 bg-[#050507]/60 p-0.5 rounded-lg border border-white/10 text-[11px]"
              >
                {PRESET_OPTIONS.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    aria-pressed={activePreset === p.id}
                    onClick={() => handlePresetSelect(p.id)}
                    className={`px-2 py-0.5 rounded transition font-medium ${
                      activePreset === p.id
                        ? 'bg-cyan-500 text-slate-950 shadow'
                        : 'text-slate-400 hover:text-white hover:bg-zinc-900/60'
                    }`}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label
                  htmlFor="filter-start-time"
                  className="block text-[11px] text-slate-400 mb-1 flex items-center gap-1"
                >
                  <Calendar className="w-3 h-3" /> Từ thời điểm (Start UTC)
                </label>
                <input
                  id="filter-start-time"
                  type="text"
                  placeholder="YYYY-MM-DDTHH:mm:ssZ"
                  value={criteria.startTime || ''}
                  onChange={(e) => {
                    setActivePreset('all');
                    onChange({ ...criteria, startTime: e.target.value });
                  }}
                  className={`w-full px-3 py-1.5 text-xs rounded-lg bg-[#050507] border font-mono text-slate-200 placeholder-slate-600 focus:outline-none transition ${
                    !validation.isValid
                      ? 'border-red-500/60 focus:border-red-500'
                      : 'border-white/10 focus:border-cyan-500'
                  }`}
                />
              </div>

              <div>
                <label
                  htmlFor="filter-end-time"
                  className="block text-[11px] text-slate-400 mb-1 flex items-center gap-1"
                >
                  <Calendar className="w-3 h-3" /> Đến thời điểm (End UTC)
                </label>
                <input
                  id="filter-end-time"
                  type="text"
                  placeholder="YYYY-MM-DDTHH:mm:ssZ"
                  value={criteria.endTime || ''}
                  onChange={(e) => {
                    setActivePreset('all');
                    onChange({ ...criteria, endTime: e.target.value });
                  }}
                  className={`w-full px-3 py-1.5 text-xs rounded-lg bg-[#050507] border font-mono text-slate-200 placeholder-slate-600 focus:outline-none transition ${
                    !validation.isValid
                      ? 'border-red-500/60 focus:border-red-500'
                      : 'border-white/10 focus:border-cyan-500'
                  }`}
                />
              </div>
            </div>
          </div>

          {/* Hàng 2: Thiết bị, Hãng & Phân loại */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {/* Hostname */}
            <div>
              <label
                htmlFor="filter-hostname"
                className="block text-xs font-medium text-slate-300 mb-1 flex items-center space-x-1.5"
              >
                <Server className="w-3.5 h-3.5 text-cyan-400" />
                <span>Thiết bị (Hostname)</span>
              </label>
              <input
                id="filter-hostname"
                type="text"
                placeholder="Ví dụ: R1-CORE, SW-DIST..."
                value={criteria.hostname || ''}
                onChange={(e) =>
                  onChange({ ...criteria, hostname: e.target.value })
                }
                className="w-full px-3 py-1.5 text-xs rounded-lg bg-[#050507] border border-white/10 text-slate-200 placeholder-slate-600 focus:outline-none focus:border-cyan-500 transition"
              />
            </div>

            {/* Vendor */}
            <div>
              <label
                htmlFor="filter-vendor"
                className="block text-xs font-medium text-slate-300 mb-1 flex items-center space-x-1.5"
              >
                <Layers className="w-3.5 h-3.5 text-cyan-400" />
                <span>Nhà sản xuất (Vendor)</span>
              </label>
              <select
                id="filter-vendor"
                value={criteria.vendor || ''}
                onChange={(e) =>
                  onChange({ ...criteria, vendor: e.target.value })
                }
                className="w-full px-3 py-1.5 text-xs rounded-lg bg-[#050507] border border-white/10 text-slate-200 focus:outline-none focus:border-cyan-500 transition"
              >
                {VENDOR_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            {/* Category (lọc cục bộ trên trang hiện tại) */}
            <div>
              <label
                htmlFor="filter-category"
                className="block text-xs font-medium text-slate-300 mb-1 flex items-center space-x-1.5"
              >
                <Filter className="w-3.5 h-3.5 text-cyan-400" />
                <span>Phân loại (Category)</span>
              </label>
              <input
                id="filter-category"
                type="text"
                placeholder="Lọc trên trang (VD: LINK, BGP...)"
                value={criteria.category || ''}
                onChange={(e) =>
                  onChange({ ...criteria, category: e.target.value })
                }
                className="w-full px-3 py-1.5 text-xs rounded-lg bg-[#050507] border border-white/10 text-slate-200 placeholder-slate-600 focus:outline-none focus:border-cyan-500 transition"
              />
            </div>
          </div>

          {/* Hàng 3: Dải chip chọn Severity (RFC 5424) */}
          <div className="space-y-1.5 pt-1">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-slate-300 flex items-center space-x-1.5">
                <AlertCircle className="w-3.5 h-3.5 text-cyan-400" />
                <span>Mức độ nghiêm trọng (RFC 5424 Severity)</span>
              </span>
              <button
                type="button"
                onClick={handleSelectAllSeverities}
                className="text-[11px] text-cyan-400 hover:text-cyan-300 transition"
              >
                {singleSeverityMode
                  ? 'Tất cả mức độ'
                  : criteria.severity?.length === ALL_SEVERITIES.length
                    ? 'Bỏ chọn tất cả'
                    : 'Chọn tất cả (0-7)'}
              </button>
            </div>

            <div
              role="group"
              aria-label="Danh sách mức độ nghiêm trọng"
              className="flex flex-wrap gap-1.5"
            >
              {ALL_SEVERITIES.map((sev) => {
                const isSelected = criteria.severity?.includes(sev);
                const group = SEVERITY_COLOR_GROUP(sev);
                const label = SEVERITY_LABEL[sev] ?? `SEV-${sev}`;

                const activeColor = {
                  critical:
                    'bg-red-500/20 text-red-300 border-red-500/60 shadow-red-950/50',
                  major:
                    'bg-cyan-500/20 text-cyan-300 border-cyan-500/60 shadow-orange-950/50',
                  warning:
                    'bg-amber-500/20 text-amber-300 border-amber-500/60 shadow-amber-950/50',
                  info:
                    'bg-blue-500/20 text-blue-300 border-blue-500/60 shadow-cyan-950/50',
                  debug:
                    'bg-slate-700/30 text-slate-300 border-slate-600/60',
                }[group];

                return (
                  <button
                    key={sev}
                    type="button"
                    aria-pressed={isSelected}
                    aria-label={`Mức độ ${sev}: ${label}`}
                    onClick={() => handleSeverityToggle(sev)}
                    className={`inline-flex items-center space-x-1 px-2.5 py-1 rounded-md text-xs font-medium border transition ${
                      isSelected
                        ? `${activeColor} shadow-sm font-semibold`
                        : 'bg-[#050507] text-slate-500 border-white/10 hover:border-white/15 hover:text-slate-300'
                    }`}
                  >
                    {isSelected && <Check className="w-3 h-3 mr-0.5" />}
                    <span>{label}</span>
                    <span className="text-[10px] font-mono opacity-60">
                      ({sev})
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Thanh nút hành động (Actions) */}
          <div className="flex items-center justify-end space-x-3 pt-3 border-t border-white/10/80">
            <button
              type="button"
              onClick={() => {
                setActivePreset('all');
                onReset();
              }}
              className="inline-flex items-center space-x-1.5 px-3.5 py-1.5 rounded-lg text-xs font-medium text-slate-400 hover:text-white bg-zinc-900/60 hover:bg-zinc-900 border border-white/15/50 transition"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              <span>Đặt lại bộ lọc</span>
            </button>

            <button
              type="button"
              onClick={onApply}
              disabled={!validation.isValid}
              className={`inline-flex items-center space-x-1.5 px-4 py-1.5 rounded-lg text-xs font-medium transition ${
                validation.isValid
                  ? 'bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-semibold shadow-lg shadow-cyan-950/50 cursor-pointer'
                  : 'bg-zinc-900 text-slate-500 border border-white/15 cursor-not-allowed opacity-60'
              }`}
            >
              <Filter className="w-3.5 h-3.5" />
              <span>Áp dụng bộ lọc</span>
            </button>
          </div>
        </div>
      )}
    </section>
  );
};

export default AlertFilterPanel;
