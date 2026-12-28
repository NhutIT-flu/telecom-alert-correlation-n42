import React from 'react';
import { AlertTriangle, Clock, Lock, RefreshCw, ShieldAlert, WifiOff } from 'lucide-react';
import type { ApiErrorKind } from '../../services/api';

interface ApiErrorBannerProps {
  kind?: ApiErrorKind | null;
  status?: number | null;
  message: string;
  title?: string;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
}

function getPresentation(kind?: ApiErrorKind | null, status?: number | null) {
  if (kind === 'forbidden' || status === 403) {
    return {
      icon: Lock,
      title: 'Chưa được cấp quyền (HTTP 403)',
      box: 'border-amber-500/35 bg-amber-950/35 text-amber-200',
      iconClass: 'text-amber-400',
      button: 'bg-amber-600/25 hover:bg-amber-600/35 text-amber-200 border-amber-500/35',
    };
  }
  if (kind === 'unauthorized' || status === 401) {
    return {
      icon: ShieldAlert,
      title: 'Yêu cầu xác thực (HTTP 401)',
      box: 'border-amber-500/35 bg-amber-950/35 text-amber-200',
      iconClass: 'text-amber-400',
      button: 'bg-amber-600/25 hover:bg-amber-600/35 text-amber-200 border-amber-500/35',
    };
  }
  if (kind === 'timeout') {
    return {
      icon: Clock,
      title: 'Quá thời gian chờ (Timeout)',
      box: 'border-orange-500/35 bg-orange-950/35 text-orange-200',
      iconClass: 'text-orange-400',
      button: 'bg-orange-600/25 hover:bg-orange-600/35 text-orange-100 border-orange-500/35',
    };
  }
  if (kind === 'network') {
    return {
      icon: WifiOff,
      title: 'Lỗi kết nối API Lab',
      box: 'border-rose-500/35 bg-rose-950/35 text-rose-200',
      iconClass: 'text-rose-400',
      button: 'bg-rose-600/25 hover:bg-rose-600/35 text-rose-100 border-rose-500/35',
    };
  }
  return {
    icon: AlertTriangle,
    title: status ? `Lỗi API (HTTP ${status})` : 'Không thể tải dữ liệu từ API Lab',
    box: 'border-rose-500/35 bg-rose-950/35 text-rose-200',
    iconClass: 'text-rose-400',
    button: 'bg-rose-600/25 hover:bg-rose-600/35 text-rose-100 border-rose-500/35',
  };
}

export const ApiErrorBanner: React.FC<ApiErrorBannerProps> = ({
  kind,
  status,
  message,
  title,
  onRetry,
  retryLabel = 'Thử lại',
  className = '',
}) => {
  const ui = getPresentation(kind, status);
  const Icon = ui.icon;

  return (
    <div
      role="alert"
      className={`flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border p-4 text-xs ${ui.box} ${className}`}
    >
      <div className="flex items-start gap-2.5 min-w-0">
        <Icon className={`w-4 h-4 shrink-0 mt-0.5 ${ui.iconClass}`} />
        <div className="space-y-0.5 min-w-0">
          <div className="font-semibold">{title ?? ui.title}</div>
          <p className="opacity-90 leading-relaxed break-words">{message}</p>
        </div>
      </div>

      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className={`shrink-0 inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition focus:outline-none focus:ring-2 focus:ring-cyan-500 ${ui.button}`}
        >
          <RefreshCw className="w-3.5 h-3.5" />
          <span>{retryLabel}</span>
        </button>
      )}
    </div>
  );
};

export default ApiErrorBanner;
