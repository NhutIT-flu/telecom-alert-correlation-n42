import type { AlertEvent } from '../types/alert';
import type { CorrelationAlert } from '../types/correlation';

/**
 * Escape giá trị ô CSV theo RFC 4180 + chống CSV Formula Injection (TC-EXP-001 / TC-SEC-005).
 */
export function escapeCsvCell(value: unknown): string {
  const raw = value === null || value === undefined ? '' : String(value);
  const sanitized = raw.replace(/[\r\n]+/g, ' ').trim();
  const safe = /^[=+\-@\t]/.test(sanitized) ? `'${sanitized}` : sanitized;
  return `"${safe.replace(/"/g, '""')}"`;
}

function triggerCsvDownload(filename: string, headers: string[], rows: unknown[][]): void {
  const lines = [
    headers.map(escapeCsvCell).join(','),
    ...rows.map((row) => row.map(escapeCsvCell).join(',')),
  ];
  const bom = '\uFEFF';
  const blob = new Blob([bom + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  URL.revokeObjectURL(url);
}

export function exportEventsToCsv(events: AlertEvent[], filenamePrefix = 'n42-events'): void {
  const headers = [
    'id',
    'received_at',
    'event_timestamp',
    'hostname',
    'source_ip',
    'vendor',
    'severity',
    'severity_label',
    'category',
    'interface',
    'state',
    'mnemonic',
    'parse_status',
    'message',
  ];
  const rows = events.map((e) => [
    e.id,
    e.received_at,
    e.event_timestamp,
    e.hostname,
    e.source_ip,
    e.vendor,
    e.severity,
    e.severity_label ?? '',
    e.category,
    e.interface ?? '',
    e.state ?? '',
    e.mnemonic ?? '',
    e.parse_status ?? '',
    e.message,
  ]);
  const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
  triggerCsvDownload(`${filenamePrefix}-${stamp}.csv`, headers, rows);
}

export function exportAlertsToCsv(
  alerts: CorrelationAlert[],
  filenamePrefix = 'n42-correlated-alerts'
): void {
  const headers = [
    'id',
    'incident_name',
    'rule_key',
    'rule_version',
    'hostname',
    'severity',
    'signal_status',
    'workflow_status',
    'event_count',
    'first_seen',
    'last_seen',
    'summary',
  ];
  const rows = alerts.map((a) => [
    a.id,
    a.incident_name,
    a.rule_key,
    a.rule_version,
    a.hostname,
    a.severity ?? '',
    a.signal_status,
    a.workflow_status,
    a.event_count,
    a.first_seen,
    a.last_seen,
    a.summary ?? '',
  ]);
  const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
  triggerCsvDownload(`${filenamePrefix}-${stamp}.csv`, headers, rows);
}

function escapeHtml(text: unknown): string {
  return String(text ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function openReportPreviewWindow(): Window | null {
  const win = window.open('', '_blank');
  if (!win) return null;
  win.opener = null;
  win.document.write(
    '<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Đang tạo báo cáo N4.2...</title></head><body style="font-family:Arial,sans-serif;padding:24px;color:#374151;">Đang tổng hợp dữ liệu báo cáo từ máy chủ...</body></html>'
  );
  win.document.close();
  return win;
}

export function renderPrintableIncidentReport(
  win: Window,
  params: {
    alerts: CorrelationAlert[];
    totalEventsCount: number;
    generatedAt: string;
    alertsTruncated?: boolean;
  }
): void {

  const totalAlerts = params.alerts.length;
  const activeAlerts = params.alerts.filter((a) => a.signal_status === 'active').length;
  const recoveredAlerts = params.alerts.filter((a) => a.signal_status === 'recovered').length;
  const groupedEvents = params.alerts.reduce((acc, a) => acc + (a.event_count || 0), 0);
  const denominator = Math.max(params.totalEventsCount, groupedEvents);
  const noiseReduction =
    denominator > 0 && totalAlerts > 0
      ? Math.max(0, ((denominator - totalAlerts) / denominator) * 100).toFixed(1)
      : '0.0';

  const rowsHtml = params.alerts
    .map(
      (a) => `
      <tr>
        <td>${escapeHtml(a.hostname)}</td>
        <td>${escapeHtml(a.incident_name || a.rule_key)}</td>
        <td>${escapeHtml(a.signal_status)}</td>
        <td>${escapeHtml(a.workflow_status)}</td>
        <td>${escapeHtml(a.event_count)}</td>
        <td>${escapeHtml(a.last_seen)}</td>
      </tr>`
    )
    .join('');

  win.document.write(`<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <title>Báo cáo tổng hợp sự cố N4.2</title>
  <style>
    body { font-family: Arial, sans-serif; color: #111827; margin: 28px; }
    h1 { font-size: 20px; margin-bottom: 4px; }
    .meta { color: #4b5563; font-size: 12px; margin-bottom: 20px; }
    .kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 20px; }
    .kpi { border: 1px solid #d1d5db; border-radius: 6px; padding: 10px 12px; }
    .kpi small { display: block; color: #6b7280; font-size: 11px; }
    .kpi strong { font-size: 18px; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { border: 1px solid #d1d5db; padding: 6px 8px; text-align: left; }
    th { background: #f3f4f6; }
  </style>
</head>
<body>
  <h1>Báo cáo Tổng hợp Sự cố &amp; Giảm nhiễu — Dự án N4.2</h1>
  <div class="meta">Thời điểm xuất: ${escapeHtml(params.generatedAt)}${
    params.alertsTruncated
      ? ' · <strong style="color:#b45309">Cảnh báo: Dữ liệu đạt giới hạn tải tối đa, một số cảnh báo cũ hơn có thể chưa được bao gồm.</strong>'
      : ''
  }</div>
  <div class="kpis">
    <div class="kpi"><small>Tổng Alert tương quan</small><strong>${totalAlerts}</strong></div>
    <div class="kpi"><small>Alert đang Active</small><strong>${activeAlerts}</strong></div>
    <div class="kpi"><small>Alert đã Recovered</small><strong>${recoveredAlerts}</strong></div>
    <div class="kpi"><small>Tỷ lệ giảm nhiễu ước tính</small><strong>${noiseReduction}%</strong></div>
  </div>
  <table>
    <thead>
      <tr>
        <th>Thiết bị</th>
        <th>Loại sự cố / Rule</th>
        <th>Signal</th>
        <th>Workflow</th>
        <th>Số sự kiện</th>
        <th>Cập nhật cuối</th>
      </tr>
    </thead>
    <tbody>${rowsHtml || '<tr><td colspan="6">Không có cảnh báo tương quan.</td></tr>'}</tbody>
  </table>
  <script>window.print();</script>
</body>
</html>`);
  win.document.close();
}
