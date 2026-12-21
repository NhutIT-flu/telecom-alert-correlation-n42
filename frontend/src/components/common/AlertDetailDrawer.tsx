import React from 'react';
import {
  X,
  Terminal,
  Server,
  Layers,
  Copy,
  Check,
  ShieldAlert,
  Loader2,
  AlertCircle,
} from 'lucide-react';
import type { AlertEvent, EventRawView } from '../../types';
import { alertService } from '../../services/alertService';
import { SeverityBadge } from '../common/SeverityBadge';

export interface AlertDetailDrawerProps {
  event: AlertEvent | null;
  isOpen: boolean;
  source?: 'api' | 'mock';
  onClose: () => void;
}

function formatIngestSource(ingestSource: string): string {
  const normalized = ingestSource.trim().toLowerCase();
  if (normalized === 'udp' || normalized === 'udp_syslog' || normalized === 'syslog_udp') {
    return 'UDP Syslog';
  }
  if (normalized === 'api' || normalized === 'http' || normalized === 'http_api') {
    return 'HTTP API';
  }
  if (normalized === 'file' || normalized === 'file_import') {
    return 'File Import';
  }
  return ingestSource;
}

function getParseStatusBadge(parseStatus: string): { label: string; className: string } {
  const normalized = parseStatus.trim().toLowerCase();
  if (normalized === 'success' || normalized === 'parsed') {
    return {
      label: 'Chuẩn hóa OK',
      className: 'bg-emerald-950/60 text-emerald-300 border-emerald-500/40',
    };
  }
  if (normalized === 'partial') {
    return {
      label: 'Chuẩn hóa 1 phần',
      className: 'bg-amber-950/60 text-amber-300 border-amber-500/40',
    };
  }
  if (normalized === 'reused') {
    return {
      label: 'Đã gộp',
      className: 'bg-sky-950/60 text-sky-300 border-sky-500/40',
    };
  }
  return {
    label: parseStatus || 'Không rõ',
    className: 'bg-rose-950/60 text-rose-300 border-rose-500/40',
  };
}

function formatRawReceivedAt(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())} ${pad(
    date.getDate()
  )}/${pad(date.getMonth() + 1)}/${date.getFullYear()}`;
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
  source = 'api',
  onClose,
}) => {
  const [copiedState, setCopiedState] = React.useState<{ scope: string; id: string } | null>(null);
  const [rawState, setRawState] = React.useState<{
    key: string | null;
    items: EventRawView[];
    total: number;
    nextCursor: string | null;
    hasMore: boolean;
    error: string | null;
  }>({
    key: null,
    items: [],
    total: 0,
    nextCursor: null,
    hasMore: false,
    error: null,
  });
  const [rawLoadingMore, setRawLoadingMore] = React.useState<boolean>(false);
  const [base64RawIds, setBase64RawIds] = React.useState<Record<string, boolean>>({});
  const dialogRef = React.useRef<HTMLDivElement | null>(null);
  const closeButtonRef = React.useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = React.useRef<HTMLElement | null>(null);
  const onCloseRef = React.useRef(onClose);
  const loadMoreControllerRef = React.useRef<AbortController | null>(null);

  const eventKey = event ? `${event.id}:${event.received_at}` : '';
  const requestKey = isOpen && event && source === 'api' ? eventKey : null;
  const isCurrentRaw = requestKey !== null && rawState.key === requestKey;
  const rawItems = isCurrentRaw ? rawState.items : [];
  const rawTotal = isCurrentRaw ? rawState.total : 0;
  const rawNextCursor = isCurrentRaw ? rawState.nextCursor : null;
  const rawHasMore = isCurrentRaw ? rawState.hasMore : false;
  const rawError = isCurrentRaw ? rawState.error : null;
  const rawLoading = requestKey !== null && !isCurrentRaw;
  const copiedId = copiedState?.scope === eventKey ? copiedState.id : null;

  React.useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  React.useEffect(() => {
    if (!requestKey || !event) {
      return;
    }

    const controller = new AbortController();

    alertService
      .getEventRaws(event.id, event.received_at, {
        limit: 50,
        signal: controller.signal,
        forceMock: false,
      })
      .then((res) => {
        if (controller.signal.aborted) return;
        setRawState({
          key: requestKey,
          items: res.items ?? [],
          total: res.total ?? res.items?.length ?? 0,
          nextCursor: res.next_cursor ?? null,
          hasMore: Boolean(res.has_more),
          error: null,
        });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        const message =
          err instanceof Error ? err.message : 'Không thể tải bản tin thô từ API Lab.';
        setRawState({
          key: requestKey,
          items: [],
          total: 0,
          nextCursor: null,
          hasMore: false,
          error: message,
        });
      });

    return () => {
      controller.abort();
      loadMoreControllerRef.current?.abort();
      loadMoreControllerRef.current = null;
      setRawState((prev) => prev.key === requestKey ? { ...prev, key: null } : prev);
      setRawLoadingMore(false);
    };
  }, [requestKey, event]);

  const handleLoadMoreRaws = () => {
    if (!event || !requestKey || !rawNextCursor || rawLoadingMore || source === 'mock') return;
    const controller = new AbortController();
    loadMoreControllerRef.current = controller;
    setRawLoadingMore(true);

    alertService
      .getEventRaws(event.id, event.received_at, {
        limit: 50,
        cursor: rawNextCursor,
        signal: controller.signal,
        forceMock: false,
      })
      .then((res) => {
        if (controller.signal.aborted) return;
        setRawState((prev) =>
          prev.key !== requestKey
            ? prev
            : {
                key: requestKey,
                items: [...prev.items, ...(res.items ?? [])],
                total: res.total ?? prev.total,
                nextCursor: res.next_cursor ?? null,
                hasMore: Boolean(res.has_more),
                error: null,
              }
        );
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        const message =
          err instanceof Error ? err.message : 'Không thể tải thêm bản tin thô.';
        setRawState((prev) =>
          prev.key !== requestKey ? prev : { ...prev, error: message }
        );
      })
      .finally(() => {
        if (loadMoreControllerRef.current === controller) {
          loadMoreControllerRef.current = null;
          setRawLoadingMore(false);
        }
      });
  };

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

  const handleCopyText = (key: string, text: string) => {
    if (!text) return;
    navigator.clipboard.writeText(text);
    setCopiedState({ scope: eventKey, id: key });
    setTimeout(() => {
      setCopiedState((prev) =>
        prev && prev.scope === eventKey && prev.id === key ? null : prev
      );
    }, 2000);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#050507]/75 backdrop-blur-sm p-4 animate-fadeIn"
      onClick={onClose}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label={`Chi tiết sự kiện từ ${event.hostname}`}
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-2xl max-h-[90vh] rounded-xl border border-white/10 bg-[#141619]/95 shadow-2xl flex flex-col overflow-hidden"
      >
      {/* Header panel */}
      <div className="px-5 py-4 border-b border-white/10 flex items-center justify-between bg-[#050507]/60">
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
          className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-zinc-900 transition focus:outline-none focus:ring-1 focus:ring-cyan-500 shrink-0"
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
          <div className="p-3 rounded-lg bg-[#050507]/80 border border-white/10 text-slate-200 leading-relaxed font-medium">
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
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5 col-span-2">
              <span className="text-[11px] text-slate-500 block">Event UUID</span>
              <span className="font-mono text-slate-300 break-all select-all">
                {event.id}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">IP Nguồn (Lab 10.10.x)</span>
              <span className="font-mono text-cyan-400">{event.source_ip}</span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Tiến trình (Program)</span>
              <span className="font-mono text-slate-300">{event.program || '—'}</span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Thời gian sự kiện (UTC)</span>
              <span className="font-mono text-slate-300">
                {new Date(event.event_timestamp).toISOString()}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Thời gian tiếp nhận (UTC)</span>
              <span className="font-mono text-slate-300">
                {new Date(event.received_at).toISOString()}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Phân loại (Category)</span>
              <span className="font-mono text-emerald-400">{event.category || '—'}</span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Cơ sở ghi (Facility)</span>
              <span className="font-mono text-slate-300">
                {event.facility !== undefined && event.facility !== null && event.facility >= 0
                  ? event.facility
                  : '—'}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Cổng / Trạng thái</span>
              <span className="font-mono text-slate-300">
                {event.interface ? `${event.interface}${event.state ? ` (${event.state})` : ''}` : '—'}
              </span>
            </div>
            <div className="p-2.5 rounded-lg bg-[#050507]/50 border border-white/10/80 space-y-0.5">
              <span className="text-[11px] text-slate-500 block">Mã Mnemonic / Nguồn TS</span>
              <span className="font-mono text-amber-300/90">
                {event.mnemonic || '—'}{event.timestamp_origin ? ` · ${event.timestamp_origin}` : ''}
              </span>
            </div>
          </div>
        </div>

        {/* Bản tin thô gốc */}
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <label className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 flex items-center space-x-1.5">
              <Terminal className="w-3.5 h-3.5 text-cyan-400" />
              <span>
                Bản tin thô gốc (Raw Syslog)
                {source === 'api' && rawTotal > 0 ? ` · ${rawTotal}` : ''}
              </span>
            </label>
            {source === 'api' && rawItems.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  const combined = rawItems
                    .map((r) => r.payload_text || r.raw_payload || '')
                    .join('\n');
                  handleCopyText('all-raws', combined);
                }}
                className="inline-flex items-center space-x-1 text-xs text-cyan-400 hover:text-cyan-300 transition"
                title="Sao chép tất cả bản tin raw đang hiển thị"
              >
                {copiedId === 'all-raws' ? (
                  <>
                    <Check className="w-3 h-3 text-emerald-400" />
                    <span className="text-emerald-400">Đã chép tất cả</span>
                  </>
                ) : (
                  <>
                    <Copy className="w-3 h-3" />
                    <span>Sao chép tất cả</span>
                  </>
                )}
              </button>
            )}
            {source === 'mock' && event.raw_payload && (
              <button
                type="button"
                onClick={() => handleCopyText('mock', event.raw_payload)}
                className="inline-flex items-center space-x-1 text-xs text-cyan-400 hover:text-cyan-300 transition"
                title="Sao chép bản tin thô"
              >
                {copiedId === 'mock' ? (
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
            )}
          </div>

          {source === 'mock' ? (
            <div className="p-3 rounded-lg bg-[#050507] border border-white/10 font-mono text-[11px] text-slate-200 break-all leading-relaxed whitespace-pre-wrap select-all max-h-48 overflow-y-auto">
              {event.raw_payload || '—'}
            </div>
          ) : rawLoading ? (
            <div className="p-4 rounded-xl bg-[#0d1017] border border-white/10 flex items-center justify-center space-x-2 text-xs text-slate-400">
              <Loader2 className="w-4 h-4 animate-spin text-cyan-400" />
              <span>Đang tải bản tin raw syslog...</span>
            </div>
          ) : rawError ? (
            <div className="p-3 rounded-xl bg-rose-950/30 border border-rose-500/30 flex items-start space-x-2 text-xs text-rose-200">
              <AlertCircle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
              <div className="space-y-0.5">
                <p className="font-medium">Không tải được Raw Syslog</p>
                <p className="text-[11px] text-rose-300/80 break-words">{rawError}</p>
              </div>
            </div>
          ) : rawItems.length === 0 ? (
            <div className="p-3 rounded-xl bg-[#0d1017] border border-white/10 text-xs text-slate-400">
              Không có bản tin raw syslog gắn với sự kiện này.
            </div>
          ) : (
            <div className="space-y-2.5">
              {rawItems.map((raw, index) => {
                const statusBadge = getParseStatusBadge(raw.parse_status);
                const showingBase64 = Boolean(base64RawIds[raw.raw_id]);
                const payloadDisplay =
                  showingBase64 && raw.payload_encoding === 'base64'
                    ? raw.raw_payload || ''
                    : raw.payload_text || raw.raw_payload || '';
                const isCopied = copiedId === raw.raw_id;
                return (
                  <div
                    key={raw.raw_id}
                    className="rounded-xl border border-white/10 bg-[#141619] p-3.5 space-y-2.5"
                  >
                    {/* Header badges + Sao chép */}
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-mono font-medium bg-white/10 text-slate-200 border border-white/15">
                          #{index + 1}
                        </span>
                        <span
                          className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${
                            raw.is_creator
                              ? 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30'
                              : 'bg-zinc-900 text-slate-300 border-white/15'
                          }`}
                        >
                          {raw.is_creator ? 'Bản tin gốc' : 'Bản tin gộp'}
                        </span>
                        <span className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium bg-white/5 text-slate-200 border border-white/15">
                          {formatIngestSource(raw.ingest_source)}
                        </span>
                        <span
                          className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${statusBadge.className}`}
                        >
                          {statusBadge.label}
                        </span>
                      </div>

                      <button
                        type="button"
                        onClick={() => handleCopyText(raw.raw_id, payloadDisplay)}
                        className="inline-flex items-center space-x-1 px-2.5 py-1 rounded-lg text-xs font-medium bg-white/5 hover:bg-white/10 text-slate-100 border border-white/15 transition-colors shrink-0"
                        title="Sao chép bản tin thô"
                      >
                        {isCopied ? (
                          <>
                            <Check className="w-3.5 h-3.5 text-emerald-400" strokeWidth={1.5} />
                            <span className="text-emerald-300">Đã chép</span>
                          </>
                        ) : (
                          <>
                            <Copy className="w-3.5 h-3.5" strokeWidth={1.5} />
                            <span>Sao chép</span>
                          </>
                        )}
                      </button>
                    </div>

                    {/* Metadata */}
                    <div className="font-mono text-xs text-slate-400 space-y-1 break-all">
                      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                        <span>raw_id={raw.raw_id}</span>
                        <span>received={formatRawReceivedAt(raw.received_at)}</span>
                        {raw.source_ip ? <span>ip={raw.source_ip}</span> : null}
                        {raw.auth_method ? <span>auth={raw.auth_method}</span> : null}
                      </div>
                      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                        <span>enc={raw.payload_encoding}</span>
                        {raw.payload_truncated ? (
                          <span className="text-amber-300">
                            truncated=true
                            {raw.original_payload_size != null
                              ? ` (${raw.original_payload_size} bytes)`
                              : ''}
                          </span>
                        ) : null}
                        {raw.parse_error ? (
                          <span className="text-rose-300">parse_error={raw.parse_error}</span>
                        ) : null}
                      </div>
                    </div>

                    {/* Raw payload box */}
                    {raw.payload_encoding === 'base64' && (
                      <div className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg bg-amber-500/10 border border-amber-500/25 text-xs text-amber-200">
                        <span>Payload chứa byte không phải UTF-8 (lưu dạng base64)</span>
                        <button
                          type="button"
                          onClick={() =>
                            setBase64RawIds((prev) => ({
                              ...prev,
                              [raw.raw_id]: !prev[raw.raw_id],
                            }))
                          }
                          className="px-2 py-0.5 rounded bg-amber-500/20 hover:bg-amber-500/30 text-amber-100 font-medium transition-colors shrink-0"
                        >
                          {showingBase64 ? 'Xem bản giải mã' : 'Xem Base64 gốc'}
                        </button>
                      </div>
                    )}
                    <div className="p-3 rounded-lg bg-[#0a0b0d] border border-white/10 font-mono text-xs text-slate-200 break-all leading-relaxed whitespace-pre-wrap select-all max-h-48 overflow-y-auto">
                      {payloadDisplay || '—'}
                    </div>
                  </div>
                );
              })}

              {rawHasMore && (
                <button
                  type="button"
                  onClick={handleLoadMoreRaws}
                  disabled={rawLoadingMore}
                  className="w-full py-2 rounded-lg border border-white/10 bg-white/5 hover:bg-white/10 text-xs font-medium text-cyan-300 transition disabled:opacity-60 flex items-center justify-center space-x-1.5"
                >
                  {rawLoadingMore ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>Đang tải thêm...</span>
                    </>
                  ) : (
                    <span>
                      Tải thêm bản tin raw ({rawItems.length}/{rawTotal})
                    </span>
                  )}
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Footer */}
      <div className="px-5 py-3 border-t border-white/10 bg-[#050507]/60 flex items-center justify-between text-xs text-slate-500">
        <span>Nhấn Esc hoặc click bên ngoài để đóng</span>
        <button
          type="button"
          onClick={onClose}
          className="px-3 py-1 rounded-md bg-zinc-900 hover:bg-slate-700 text-slate-200 transition"
        >
          Đóng
        </button>
      </div>
      </div>
    </div>
  );
};
