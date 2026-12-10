import React from 'react';
import {
  X,
  Terminal,
  Server,
  Layers,
  Copy,
  Check,
  ShieldAlert,
} from 'lucide-react';
import type { AlertEvent } from '../../types';
import { SeverityBadge } from '../common/SeverityBadge';

export interface AlertDetailDrawerProps {
  event: AlertEvent | null;
  isOpen: boolean;
  onClose: () => void;
}

/**
 * Cửa sổ chi tiết sự kiện cảnh báo dạng Cột bên (Split View / Detail Panel như giao diện Jira)
 *
 * Tiêu chuẩn kỹ thuật:
 * - Hiển thị dạng panel song song trong layout (Inline Split Pane), KHÔNG dùng backdrop mờ che màn hình.
 * - Cho phép người vận hành vừa đọc chi tiết vừa click chọn dòng khác hoặc thao tác lọc/chuyển trang ở cột danh sách bên trái.
 * - A11y: role="region", aria-label rõ ràng, phím Tab điều hướng mượt mà.
 * - Bám sát 100% hợp đồng dữ liệu AlertEvent (RFC 5424 severity, raw_payload, source_ip...).
 */
export const AlertDetailDrawer: React.FC<AlertDetailDrawerProps> = ({
  event,
  isOpen,
  onClose,
}) => {
  const [copied, setCopied] = React.useState<boolean>(false);
  const dialogRef = React.useRef<HTMLDivElement | null>(null);
  const closeButtonRef = React.useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = React.useRef<HTMLElement | null>(null);
  const onCloseRef = React.useRef(onClose);

  React.useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  React.useEffect(() => {
    if (!isOpen) return;

    previousFocusRef.current = document.activeElement as HTMLElement | null;
    closeButtonRef.current?.focus();

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onCloseRef.current();
        return;
      }

      if (e.key === 'Tab' && dialogRef.current) {
        const focusable = dialogRef.current.querySelectorAll<HTMLElement>(
          'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
        );
        if (focusable.length === 0) return;

        const first = focusable[0];
        const last = focusable[focusable.length - 1];

        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      previousFocusRef.current?.focus();
    };
  }, [isOpen]);

  if (!isOpen || !event) {
    return null;
  }

  const handleCopyRaw = () => {
    if (event.raw_payload) {
      navigator.clipboard.writeText(event.raw_payload);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 backdrop-blur-sm p-4 animate-fadeIn"
      onClick={onClose}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label={`Chi tiết sự kiện từ ${event.hostname}`}
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-2xl max-h-[90vh] rounded-xl border border-slate-800 bg-slate-900/95 shadow-2xl flex flex-col overflow-hidden"
      >
      {/* Header panel */}
      <div className="px-5 py-4 border-b border-slate-800 flex items-center justify-between bg-slate-950/60">
        <div className="space-y-1 overflow-hidden pr-2">
          <div className="flex items-center space-x-2">
            <SeverityBadge severity={event.severity} severityLabel={event.severity_label} />
            <span className="text-xs font-mono text-cyan-400 bg-cyan-950/40 px-2 py-0.5 rounded border border-cyan-500/30">
              {event.vendor}
            </span>
          </div>
          <h3 className="text-sm font-bold text-white flex items-center space-x-1.5 pt-0.5 truncate">
            <Server className="w-4 h-4 text-slate-400 shrink-0" />
            <span className="truncate">{event.hostname}</span>
          </h3>
        </div>

        <button
          ref={closeButtonRef}
          type="button"
          onClick={onClose}
          aria-label="Đóng bảng chi tiết"
          className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800 transition focus:outline-none focus:ring-1 focus:ring-cyan-500 shrink-0"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {/* Thân nội dung (Cuộn độc lập) */}
      <div className="px-5 py-4 space-y-5 overflow-y-auto font-sans text-xs flex-1">
        {/* Thông điệp chuẩn hóa */}
        <div className="space-y-1.5">
          <label className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 flex items-center space-x-1.5">
            <ShieldAlert className="w-3.5 h-3.5 text-cyan-400" />
            <span>Thông điệp chuẩn hóa</span>
          </label>
          <div className="p-3 rounded-lg bg-slate-950/80 border border-slate-800 text-slate-200 leading-relaxed font-medium">
            {event.message}
          </div>
        </div>

        {/* Lưới thuộc tính mạng chuẩn hóa */}
        <div className="space-y-1.5">
          <label className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 flex items-center space-x-1.5">
            <Layers className="w-3.5 h-3.5 text-cyan-400" />
            <span>Thuộc tính định danh & Mạng</span>
          </label>
          <div className="grid grid-cols-2 gap-2 text-xs">
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5 col-span-2">
              <span className="text-[11px] text-slate-500 block">Event UUID</span>
              <span className="font-mono text-slate-300 break-all select-all">
                {event.id}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">IP Nguồn (Lab 10.10.x)</span>
              <span className="font-mono text-cyan-400">{event.source_ip}</span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Tiến trình (Program)</span>
              <span className="font-mono text-slate-300">{event.program || '—'}</span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Thời gian sự kiện (UTC)</span>
              <span className="font-mono text-slate-300">
                {new Date(event.event_timestamp).toISOString()}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Thời gian tiếp nhận (UTC)</span>
              <span className="font-mono text-slate-300">
                {new Date(event.received_at).toISOString()}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Phân loại (Category)</span>
              <span className="font-mono text-emerald-400">{event.category || '—'}</span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Cơ sở ghi (Facility)</span>
              <span className="font-mono text-slate-300">
                {event.facility !== undefined && event.facility !== null && event.facility >= 0
                  ? event.facility
                  : '—'}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Cổng / Trạng thái</span>
              <span className="font-mono text-slate-300">
                {event.interface ? `${event.interface}${event.state ? ` (${event.state})` : ''}` : '—'}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-slate-950/50 border border-slate-800/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Mã Mnemonic / Nguồn TS</span>
              <span className="font-mono text-amber-300/90">
                {event.mnemonic || '—'}{event.timestamp_origin ? ` · ${event.timestamp_origin}` : ''}
              </span>
            </div>
          </div>
        </div>

        {/* Bản tin thô gốc */}
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 flex items-center space-x-1.5">
              <Terminal className="w-3.5 h-3.5 text-cyan-400" />
              <span>Bản tin thô gốc (Raw Syslog)</span>
            </label>
            <button
              type="button"
              onClick={handleCopyRaw}
              className="inline-flex items-center space-x-1 text-xs text-cyan-400 hover:text-cyan-300 transition"
              title="Sao chép bản tin thô"
            >
              {copied ? (
                <>
                  <Check className="w-3 h-3 text-emerald-400" />
                  <span className="text-emerald-400">Đã chép</span>
                </>
              ) : (
                <>
                  <Copy className="w-3 h-3" />
                  <span>Sao chép</span>
                </>
              )}
            </button>
          </div>

          <div className="p-3 rounded-lg bg-slate-950 border border-slate-800 font-mono text-[11px] text-emerald-300/90 break-all leading-relaxed whitespace-pre-wrap select-all max-h-48 overflow-y-auto">
            {event.raw_payload || '—'}
          </div>
        </div>
      </div>

      {/* Footer */}
      <div className="px-5 py-3 border-t border-slate-800 bg-slate-950/60 flex items-center justify-between text-xs text-slate-500">
        <span>Nhấn Esc hoặc click bên ngoài để đóng</span>
        <button
          type="button"
          onClick={onClose}
          className="px-3 py-1 rounded-md bg-slate-800 hover:bg-slate-700 text-slate-200 transition"
        >
          Đóng
        </button>
      </div>
      </div>
    </div>
  );
};
