import axios from 'axios';
import type {
  ApiErrorPayload,
  AuthActivateRequest,
  AuthActivateResponse,
  AuthChangePasswordRequest,
  AuthChangePasswordResponse,
  AuthLoginRequest,
  AuthLoginResponse,
  AuthLogoutResponse,
  AuthUser,
} from '../types/auth';
import apiClient from './api';

export interface ParsedApiError {
  status?: number;
  code: string;
  message: string;
}

/**
 * Trích xuất mã lỗi `detail.code` và thông điệp từ phản hồi FastAPI.
 */
export function parseApiError(error: unknown): ParsedApiError {
  if (!axios.isAxiosError<ApiErrorPayload>(error)) {
    return {
      code: 'UNKNOWN_ERROR',
      message: error instanceof Error ? error.message : 'Đã xảy ra lỗi không xác định.',
    };
  }

  const status = error.response?.status;
  const detail = error.response?.data?.detail;

  if (!error.response) {
    return {
      status: undefined,
      code: 'NETWORK_ERROR',
      message: 'Không thể kết nối đến máy chủ Backend. Vui lòng kiểm tra dịch vụ và thử lại.',
    };
  }

  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const code = typeof detail.code === 'string' ? detail.code : `HTTP_${status ?? 0}`;
    const rawMessage = typeof detail.message === 'string' ? detail.message : '';
    return {
      status,
      code,
      message: mapAuthErrorCode(code, status, rawMessage),
    };
  }

  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0];
    const field = Array.isArray(first.loc) ? String(first.loc[first.loc.length - 1] ?? '') : '';
    const msg = first.msg || 'Dữ liệu nhập không hợp lệ.';
    return {
      status,
      code: 'VALIDATION_ERROR',
      message: field ? `Trường "${field}" không hợp lệ: ${msg}` : msg,
    };
  }

  if (typeof detail === 'string' && detail.trim()) {
    return {
      status,
      code: `HTTP_${status ?? 0}`,
      message: detail,
    };
  }

  return {
    status,
    code: `HTTP_${status ?? 0}`,
    message: mapAuthErrorCode('', status, ''),
  };
}

/**
 * Ánh xạ mã lỗi Backend (handoff mục 3 & mục 8) sang thông báo tiếng Việt thân thiện.
 */
export function mapAuthErrorCode(code: string, status?: number, fallback?: string): string {
  switch (code) {
    case 'INVALID_CREDENTIALS':
      return 'Tên đăng nhập hoặc mật khẩu không chính xác.';
    case 'LOGIN_REQUIRED':
      return 'Phiên đăng nhập đã hết hạn hoặc bạn chưa đăng nhập.';
    case 'USER_AUTH_DISABLED':
      return 'Backend đang chạy ở chế độ prototype (chưa bật xác thực người dùng).';
    case 'AUTH_STORE_UNAVAILABLE':
      return 'Kho dữ liệu xác thực tạm thời không khả dụng. Vui lòng thử lại sau.';
    case 'RECENT_LOGIN_REQUIRED':
      return 'Thao tác nhạy cảm yêu cầu đăng nhập lại trong 5 phút gần nhất.';
    case 'INVALID_ORIGIN':
      return 'Nguồn truy cập (Origin) không khớp với cấu hình N42_USER_AUTH_ORIGIN của Backend.';
    case 'CSRF_TOKEN_REQUIRED':
      return 'Thiếu hoặc sai mã bảo vệ CSRF. Vui lòng tải lại trang và thử lại.';
    case 'FORBIDDEN':
      return 'Tài khoản của bạn không có quyền thực hiện thao tác này.';
    case 'ADMIN_ALREADY_EXISTS':
      return 'Hệ thống đã tồn tại tài khoản quản trị (admin).';
    default:
      break;
  }

  if (fallback) return fallback;
  if (status === 401) return 'Thông tin đăng nhập không hợp lệ hoặc phiên đã hết hạn.';
  if (status === 403) return 'Bạn không có quyền truy cập tài nguyên này.';
  if (status === 404) return 'Không tìm thấy endpoint xác thực trên Backend.';
  if (status === 422) return 'Dữ liệu gửi lên không đúng định dạng yêu cầu.';
  if (status && status >= 500) return 'Lỗi máy chủ Backend. Vui lòng thử lại sau.';
  return 'Yêu cầu thất bại. Vui lòng thử lại.';
}

/**
 * Dịch vụ gọi các API xác thực `/api/auth/*` theo handoff Backend (21/12/2026).
 * Lưu ý: KHÔNG lưu token phiên vào localStorage — trình duyệt quản lý cookie HttpOnly.
 */
export const authService = {
  /** GET /api/auth/me — khôi phục phiên hiện tại khi mở / refresh trang */
  async getMe(signal?: AbortSignal): Promise<AuthUser> {
    const response = await apiClient.get<AuthUser>('/auth/me', { signal });
    return response.data;
  },

  /** POST /api/auth/login — đăng nhập và nhận cookie phiên + n42_csrf */
  async login(payload: AuthLoginRequest): Promise<AuthLoginResponse> {
    const response = await apiClient.post<AuthLoginResponse>('/auth/login', payload);
    return response.data;
  },

  /** POST /api/auth/activate — kích hoạt tài khoản bằng mật khẩu tạm */
  async activate(payload: AuthActivateRequest): Promise<AuthActivateResponse> {
    const response = await apiClient.post<AuthActivateResponse>('/auth/activate', payload);
    return response.data;
  },

  /** POST /api/auth/logout — thu hồi phiên và xóa cookie */
  async logout(): Promise<AuthLogoutResponse> {
    const response = await apiClient.post<AuthLogoutResponse>('/auth/logout');
    return response.data;
  },

  /** POST /api/auth/change-password — đổi mật khẩu (tối thiểu 15 ký tự, xóa phiên hiện tại) */
  async changePassword(payload: AuthChangePasswordRequest): Promise<AuthChangePasswordResponse> {
    const response = await apiClient.post<AuthChangePasswordResponse>(
      '/auth/change-password',
      payload
    );
    return response.data;
  },
};

export default authService;
