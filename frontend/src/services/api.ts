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

export function formatApiErrorLabel(error: unknown): string {
  if (axios.isAxiosError(error) && error.response?.status) {
    return `${error.response.status} — Lỗi API`;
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
