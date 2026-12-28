import axios, { AxiosError } from 'axios';

const CSRF_COOKIE_NAME = 'n42_csrf';
const SAFE_METHODS = new Set(['get', 'head', 'options']);

/**
 * Đọc giá trị cookie `n42_csrf` (không phải HttpOnly) để gắn vào header X-CSRF-Token
 * cho mọi request ghi khi Backend chạy chế độ N42_USER_AUTH_MODE=local.
 */
export function getCsrfToken(): string {
  if (typeof document === 'undefined' || !document.cookie) {
    return '';
  }
  const prefix = `${CSRF_COOKIE_NAME}=`;
  const entry = document.cookie
    .split(';')
    .map((part) => part.trim())
    .find((cookie) => cookie.startsWith(prefix));
  return entry ? decodeURIComponent(entry.slice(prefix.length)) : '';
}

type UnauthorizedHandler = (code: string) => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

/**
 * Đăng ký callback xử lý khi nhận 401 LOGIN_REQUIRED từ các API được bảo vệ.
 */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

/**
 * Kích hoạt xử lý phiên hết hạn / bị thu hồi từ Axios interceptor hoặc SSE `reset`.
 */
export function notifyUnauthorized(code: string = 'LOGIN_REQUIRED'): void {
  unauthorizedHandler?.(code);
}

export type ApiErrorKind =
  | 'unauthorized'
  | 'forbidden'
  | 'timeout'
  | 'server'
  | 'network'
  | 'validation'
  | 'conflict'
  | 'not_found'
  | 'canceled'
  | 'unknown';

export interface ClassifiedApiError {
  kind: ApiErrorKind;
  status?: number;
  code: string;
  message: string;
}

export function isRequestCanceled(error: unknown): boolean {
  if (error instanceof DOMException && error.name === 'AbortError') return true;
  if (axios.isAxiosError(error) && error.code === 'ERR_CANCELED') return true;
  if (error instanceof Error) {
    const cause = (error as Error & { cause?: unknown }).cause;
    if (cause instanceof DOMException && cause.name === 'AbortError') return true;
    if (axios.isAxiosError(cause) && cause.code === 'ERR_CANCELED') return true;
  }
  return false;
}

function unwrapAxiosError(error: unknown): AxiosError<{ detail?: { code?: string; message?: string } | string }> | null {
  let current: unknown = error;
  for (let depth = 0; depth < 3 && current; depth++) {
    if (axios.isAxiosError(current)) {
      return current as AxiosError<{ detail?: { code?: string; message?: string } | string }>;
    }
    if (current instanceof Error) {
      current = (current as Error & { cause?: unknown }).cause;
    } else {
      break;
    }
  }
  return null;
}

export function classifyApiError(
  error: unknown,
  options?: { timeoutMs?: number }
): ClassifiedApiError {
  if (isRequestCanceled(error)) {
    return { kind: 'canceled', code: 'ERR_CANCELED', message: 'Yêu cầu đã bị hủy.' };
  }

  const axiosErr = unwrapAxiosError(error);
  if (axiosErr) {
    if (axiosErr.code === 'ECONNABORTED' || axiosErr.code === 'ETIMEDOUT') {
      const secs = options?.timeoutMs ? Math.round(options.timeoutMs / 1000) : null;
      return {
        kind: 'timeout',
        code: axiosErr.code,
        message: secs
          ? `Yêu cầu quá thời gian chờ (${secs} giây). Vui lòng thử lại.`
          : 'Kết nối tới máy chủ bị quá thời gian chờ (Timeout). Vui lòng thử lại.',
      };
    }

    const status = axiosErr.response?.status;
    const detail = axiosErr.response?.data?.detail;
    const code =
      detail && typeof detail === 'object' && 'code' in detail && typeof detail.code === 'string'
        ? detail.code
        : status
          ? `HTTP_${status}`
          : 'NETWORK_ERROR';
    const detailMessage =
      detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string'
        ? detail.message
        : typeof detail === 'string'
          ? detail
          : '';

    if (!axiosErr.response) {
      return {
        kind: 'network',
        code: 'NETWORK_ERROR',
        message: 'Không thể kết nối tới máy chủ API Lab. Vui lòng kiểm tra trạng thái Backend và thử lại.',
      };
    }
    if (code === 'RECENT_LOGIN_REQUIRED') {
      return {
        kind: 'unauthorized',
        status,
        code,
        message: 'Thao tác nhạy cảm yêu cầu đăng nhập lại trong 5 phút gần nhất.',
      };
    }
    if (status === 401) {
      return {
        kind: 'unauthorized',
        status,
        code,
        message:
          detailMessage ||
          'Chưa đăng nhập hoặc phiên đăng nhập đã hết hạn (HTTP 401). Vui lòng đăng nhập lại.',
      };
    }
    if (status === 403) {
      return {
        kind: 'forbidden',
        status,
        code,
        message:
          detailMessage ||
          'Chưa được cấp quyền truy cập chức năng hoặc phạm vi dữ liệu này (HTTP 403).',
      };
    }
    if (status === 404) {
      return {
        kind: 'not_found',
        status,
        code,
        message: detailMessage || 'Không tìm thấy tài nguyên yêu cầu trên API Lab (HTTP 404).',
      };
    }
    if (status === 409) {
      return {
        kind: 'conflict',
        status,
        code,
        message: detailMessage || 'Xung đột dữ liệu hoặc định danh bản ghi (HTTP 409).',
      };
    }
    if (status === 422) {
      return {
        kind: 'validation',
        status,
        code,
        message: detailMessage || 'Tham số truy vấn không hợp lệ theo hợp đồng API (HTTP 422).',
      };
    }
    if (status === 503) {
      return {
        kind: 'server',
        status,
        code,
        message: 'Hệ thống lưu trữ hoặc API tạm thời gián đoạn (HTTP 503). Vui lòng thử lại sau.',
      };
    }
    if (status && status >= 500) {
      return {
        kind: 'server',
        status,
        code,
        message: `Máy chủ gặp sự cố xử lý (HTTP ${status}). Vui lòng thử lại sau.`,
      };
    }
    return {
      kind: 'unknown',
      status,
      code,
      message: detailMessage || `Yêu cầu thất bại (HTTP ${status}).`,
    };
  }

  return {
    kind: 'unknown',
    code: 'UNKNOWN_ERROR',
    message: error instanceof Error ? error.message : 'Đã xảy ra lỗi không xác định.',
  };
}

export function formatApiErrorLabel(error: unknown): string {
  const classified = classifyApiError(error);
  if (classified.kind === 'unauthorized') return '401 — Chưa xác thực';
  if (classified.kind === 'forbidden') return '403 — Chưa được cấp quyền';
  if (classified.kind === 'timeout') return 'Timeout — Quá hạn';
  if (classified.kind === 'server' && classified.status) {
    return `${classified.status} — Lỗi máy chủ`;
  }
  if (classified.status) {
    return `${classified.status} — Lỗi API`;
  }
  return 'Lỗi API';
}

/**
 * Cấu hình Axios Client tập trung cho toàn bộ Frontend Module M7
 * Tách biệt hoàn toàn tầng fetch layer khỏi giao diện người dùng (UI)
 */
export const apiClient = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api',
  timeout: 10000,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
    Accept: 'application/json',
  },
});

// Request interceptor: tự động đính kèm X-CSRF-Token cho các request ghi (POST/PUT/PATCH/DELETE)
apiClient.interceptors.request.use(
  (config) => {
    const method = (config.method || 'get').toLowerCase();
    if (!SAFE_METHODS.has(method)) {
      const csrf = getCsrfToken();
      if (csrf) {
        config.headers = config.headers ?? {};
        if (!config.headers['X-CSRF-Token']) {
          config.headers['X-CSRF-Token'] = csrf;
        }
      }
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// Response interceptor chuẩn hóa lỗi & bắt phiên hết hạn (401 LOGIN_REQUIRED)
apiClient.interceptors.response.use(
  (response) => {
    return response;
  },
  (error: AxiosError<{ detail?: { code?: string } | string }>) => {
    const status = error.response?.status;
    const url = error.config?.url || '';
    const detail = error.response?.data?.detail;
    const code =
      detail && typeof detail === 'object' && 'code' in detail && typeof detail.code === 'string'
        ? detail.code
        : '';

    // Không tự redirect khi chính request là /auth/login, /auth/activate hoặc /auth/me
    const isAuthEntryEndpoint =
      url.includes('/auth/login') ||
      url.includes('/auth/activate') ||
      url.includes('/auth/me');

    if (status === 401 && !isAuthEntryEndpoint && (code === 'LOGIN_REQUIRED' || code === '')) {
      notifyUnauthorized(code || 'LOGIN_REQUIRED');
    }

    // Chỉ log lỗi trong production
    if (import.meta.env.PROD) {
      console.error('[API Service Error]:', {
        status,
        url,
      });
    }
    return Promise.reject(error);
  }
);

export default apiClient;
