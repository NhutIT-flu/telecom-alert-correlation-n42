import React, { useState } from 'react';
import {
  Download,
  FileSpreadsheet,
  FileText,
  Loader2,
  ShieldAlert,
} from 'lucide-react';
import type { CorrelationAlert } from '../types/correlation';
import type { AlertEvent } from '../types';
import { DEFAULT_FILTER_CRITERIA } from '../types';
import { fetchAlertStatistics } from '../api/statisticsApi';
import { classifyApiError } from '../services/api';
import { DataSourceBadge } from '../components/common';
import {
  alertService,
  correlationAlertService,
  exportAlertsToCsv,
  exportEventsToCsv,
  openReportPreviewWindow,
  renderPrintableIncidentReport,
} from '../services';

const MAX_ALERT_PAGES = 20;
const MAX_EVENT_PAGES = 20;

async function fetchAllEventsInRange(
  fromIso: string,
  toIso: string
): Promise<{ items: AlertEvent[]; truncated: boolean }> {
  const all: AlertEvent[] = [];
  let cursor: string | null = null;
  let truncated = false;
  for (let page = 0; page < MAX_EVENT_PAGES; page++) {
    const res = await alertService.queryEvents({
      criteria: {
        ...DEFAULT_FILTER_CRITERIA,
        startTime: fromIso,
        endTime: toIso,
      },
      limit: 500,
      cursor,
    });
    all.push(...res.items);
    if (!res.hasMore || !res.nextCursor) {
      truncated = false;
      break;
    }
    cursor = res.nextCursor;
    if (page === MAX_EVENT_PAGES - 1) {
      truncated = true;
    }
  }
  return { items: all, truncated };
}

async function fetchAllAlertsInRange(
  fromIso: string,
  toIso: string
): Promise<{ items: CorrelationAlert[]; truncated: boolean }> {
  const all: CorrelationAlert[] = [];
  let cursor: string | null = null;
  let truncated = false;
  for (let page = 0; page < MAX_ALERT_PAGES; page++) {
    const res = await correlationAlertService.listAlerts({
      from: fromIso,
      to: toIso,
      limit: 100,
      cursor,
    });
    all.push(...(res.items ?? []));
    if (!res.has_more || !res.next_cursor) {
      truncated = false;
      break;
    }
    cursor = res.next_cursor;
    if (page === MAX_ALERT_PAGES - 1) {
      truncated = true;
    }
  }
  return { items: all, truncated };
}

export const ReportsPage: React.FC = () => {
  const [rangeHours, setRangeHours] = useState<number>(24);
  const [busyKind, setBusyKind] = useState<'events-csv' | 'alerts-csv' | 'pdf' | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; text: string } | null>(
    null
  );

  const handleExportEventsCsv = async () => {
    setBusyKind('events-csv');
    setFeedback(null);
    try {
      const now = Date.now();
      const fromIso = new Date(now - rangeHours * 3600 * 1000).toISOString();
      const toIso = new Date(now).toISOString();
      const { items, truncated } = await fetchAllEventsInRange(fromIso, toIso);
      if (items.length === 0) {
        setFeedback({ type: 'error', text: 'Không có sự kiện nào trong khoảng thời gian đã chọn.' });
        return;
      }
      exportEventsToCsv(items);
      setFeedback({
        type: 'success',
        text: truncated
          ? `Đã xuất ${items.length} sự kiện ra tệp CSV (đạt giới hạn ${MAX_EVENT_PAGES} trang, có thể còn sự kiện cũ hơn).`
          : `Đã xuất ${items.length} sự kiện ra tệp CSV chuẩn RFC 4180.`,
      });
    } catch (err) {
      setFeedback({
        type: 'error',
        text: classifyApiError(err).message,
      });
    } finally {
      setBusyKind(null);
    }
  };

  const handleExportAlertsCsv = async () => {
    setBusyKind('alerts-csv');
    setFeedback(null);
    try {
      const now = Date.now();
      const fromIso = new Date(now - rangeHours * 3600 * 1000).toISOString();
      const toIso = new Date(now).toISOString();
      const { items, truncated } = await fetchAllAlertsInRange(fromIso, toIso);
      if (items.length === 0) {
        setFeedback({
          type: 'error',
          text: 'Không có cảnh báo tương quan nào trong khoảng thời gian đã chọn.',
        });
        return;
      }
      exportAlertsToCsv(items);
      setFeedback({
        type: 'success',
        text: truncated
          ? `Đã xuất ${items.length} cảnh báo tương quan ra tệp CSV (đạt giới hạn ${MAX_ALERT_PAGES} trang, có thể còn cảnh báo cũ hơn).`
          : `Đã xuất ${items.length} cảnh báo tương quan ra tệp CSV.`,
      });
    } catch (err) {
      setFeedback({
        type: 'error',
        text: classifyApiError(err).message,
      });
    } finally {
      setBusyKind(null);
    }
  };

  const handleExportPdfReport = async () => {
    const printWin = openReportPreviewWindow();
    if (!printWin) {
      setFeedback({
        type: 'error',
        text: 'Trình duyệt đang chặn cửa sổ bật lên (Popup). Vui lòng cho phép popup để in/lưu PDF.',
      });
      return;
    }

    setBusyKind('pdf');
    setFeedback(null);
    try {
      const now = Date.now();
      const fromIso = new Date(now - rangeHours * 3600 * 1000).toISOString();
      const toIso = new Date(now).toISOString();
      const [alertsResult, statsRes] = await Promise.all([
        fetchAllAlertsInRange(fromIso, toIso),
        fetchAlertStatistics({ from: fromIso, to: toIso, bucket: '1h' }, undefined, 'api'),
      ]);

      renderPrintableIncidentReport(printWin, {
        alerts: alertsResult.items,
        totalEventsCount: statsRes.summary.total,
        generatedAt: new Date().toLocaleString('vi-VN', { hour12: false }),
        alertsTruncated: alertsResult.truncated,
      });
      setFeedback({
        type: 'success',
        text: alertsResult.truncated
          ? `Đã mở báo cáo PDF (${alertsResult.items.length} cảnh báo — đạt giới hạn ${MAX_ALERT_PAGES} trang, một số cảnh báo cũ hơn có thể chưa được bao gồm).`
          : 'Đã mở hộp thoại in / lưu PDF báo cáo tổng hợp sự cố.',
      });
    } catch (err) {
      printWin.close();
      setFeedback({
        type: 'error',
        text: classifyApiError(err).message,
      });
    } finally {
      setBusyKind(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h2 className="text-xl font-bold text-white flex flex-wrap items-center gap-2">
            <FileSpreadsheet className="w-5 h-5 text-cyan-400" />
            <span>Xuất báo cáo tổng hợp (Reporting &amp; Export)</span>
            <DataSourceBadge mode="api" />
          </h2>
          <p className="text-sm text-slate-400">
            Xuất dữ liệu thực từ API Backend ra CSV (escape chuẩn RFC 4180) hoặc báo cáo tổng hợp
            sự cố PDF.
          </p>
        </div>

        <div className="flex items-center gap-2 text-xs">
          <span className="text-slate-400">Phạm vi sự kiện:</span>
          <select
            value={rangeHours}
            onChange={(e) => setRangeHours(Number(e.target.value))}
            className="bg-zinc-900 border border-white/15 rounded-lg px-3 py-1.5 text-slate-200 focus:outline-none focus:border-cyan-500"
          >
            <option value={24}>24 giờ qua</option>
            <option value={168}>7 ngày qua</option>
            <option value={720}>30 ngày qua</option>
          </select>
        </div>
      </div>

      {feedback && (
        <div
          className={`p-3 rounded-xl text-xs border ${
            feedback.type === 'success'
              ? 'bg-emerald-500/15 border-emerald-500/30 text-emerald-300'
              : 'bg-rose-500/15 border-rose-500/30 text-rose-300'
          }`}
        >
          {feedback.text}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="p-6 rounded-xl bg-[#141619] border border-white/10 space-y-4 flex flex-col justify-between">
          <div className="flex items-start space-x-3 text-white font-semibold">
            <FileSpreadsheet className="w-6 h-6 text-emerald-400 shrink-0" />
            <div>
              <div className="text-sm">Sự kiện chuẩn hóa (CSV)</div>
              <div className="text-xs text-slate-400 font-normal mt-1">
                Xuất toàn bộ sự kiện theo phân trang từ{' '}
                <code className="text-slate-300">/api/v1/events</code>, escape dấu phẩy/nháy kép và
                chống formula injection.
              </div>
            </div>
          </div>
          <button
            type="button"
            disabled={busyKind !== null}
            onClick={handleExportEventsCsv}
            className="w-full flex items-center justify-center space-x-2 px-4 py-2.5 rounded-lg bg-emerald-600/20 text-emerald-400 border border-emerald-500/30 hover:bg-emerald-600/30 disabled:opacity-50 text-sm font-medium transition"
          >
            {busyKind === 'events-csv' ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Download className="w-4 h-4" />
            )}
            <span>Tải CSV Sự kiện</span>
          </button>
        </div>

        <div className="p-6 rounded-xl bg-[#141619] border border-white/10 space-y-4 flex flex-col justify-between">
          <div className="flex items-start space-x-3 text-white font-semibold">
            <FileSpreadsheet className="w-6 h-6 text-cyan-400 shrink-0" />
            <div>
              <div className="text-sm">Cảnh báo tương quan (CSV)</div>
              <div className="text-xs text-slate-400 font-normal mt-1">
                Xuất danh sách cảnh báo từ <code className="text-slate-300">/api/v1/alerts</code>{' '}
                kèm trạng thái Signal và Workflow.
              </div>
            </div>
          </div>
          <button
            type="button"
            disabled={busyKind !== null}
            onClick={handleExportAlertsCsv}
            className="w-full flex items-center justify-center space-x-2 px-4 py-2.5 rounded-lg bg-cyan-600/20 text-cyan-300 border border-cyan-500/30 hover:bg-cyan-600/30 disabled:opacity-50 text-sm font-medium transition"
          >
            {busyKind === 'alerts-csv' ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Download className="w-4 h-4" />
            )}
            <span>Tải CSV Cảnh báo</span>
          </button>
        </div>

        <div className="p-6 rounded-xl bg-[#141619] border border-white/10 space-y-4 flex flex-col justify-between">
          <div className="flex items-start space-x-3 text-white font-semibold">
            <FileText className="w-6 h-6 text-rose-400 shrink-0" />
            <div>
              <div className="text-sm">Báo cáo tổng hợp sự cố (PDF)</div>
              <div className="text-xs text-slate-400 font-normal mt-1">
                Tổng hợp số lượng Alert, trạng thái xử lý và tỷ lệ giảm nhiễu để in hoặc lưu PDF.
              </div>
            </div>
          </div>
          <button
            type="button"
            disabled={busyKind !== null}
            onClick={handleExportPdfReport}
            className="w-full flex items-center justify-center space-x-2 px-4 py-2.5 rounded-lg bg-rose-600/20 text-rose-300 border border-rose-500/30 hover:bg-rose-600/30 disabled:opacity-50 text-sm font-medium transition"
          >
            {busyKind === 'pdf' ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Download className="w-4 h-4" />
            )}
            <span>In / Lưu PDF</span>
          </button>
        </div>
      </div>

      <div className="p-4 rounded-lg bg-[#141619] border border-white/10 flex items-start space-x-3 text-xs text-slate-400">
        <ShieldAlert className="w-4 h-4 text-cyan-400 shrink-0 mt-0.5" />
        <div>
          <span className="text-slate-300 font-semibold">Tuân thủ an toàn xuất dữ liệu:</span> Toàn
          bộ trường văn bản khi xuất CSV được escape theo RFC 4180 và vô hiệu hóa tiền tố công thức
          (=, +, -, @, tab).
        </div>
      </div>
    </div>
  );
};

export default ReportsPage;
