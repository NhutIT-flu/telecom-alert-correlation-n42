/**
 * Hợp đồng dữ liệu xác thực & phiên người dùng (N42_USER_AUTH_MODE=local)
 * Đối chiếu theo tài liệu Bàn giao Backend cho Frontend (21/12/2026)
 */

export const MIN_PASSWORD_LENGTH = 15;

export type AuthMode = 'checking' | 'local' | 'prototype' | 'mock';

export type AuthStatus =
  | 'checking'
  | 'authenticated'
  | 'unauthenticated'
  | 'disabled'
  | 'unavailable';

export interface AuthUserSummary {
  id: string;
  username: string;
}

export interface AuthUser extends AuthUserSummary {
  roles: string[];
}

export interface AuthLoginRequest {
  username: string;
  password: string;
}

export interface AuthLoginResponse {
  user: AuthUserSummary;
}

export interface AuthActivateRequest {
  username: string;
  temporary_password: string;
  new_password: string;
}

export interface AuthActivateResponse {
  status: 'activated' | string;
}

export interface AuthLogoutResponse {
  status: 'logged_out' | string;
}

export interface AuthChangePasswordRequest {
  old_password: string;
  new_password: string;
}

export interface AuthChangePasswordResponse {
  status: 'password_changed' | string;
}

export interface FastApiValidationError {
  type?: string;
  loc?: Array<string | number>;
  msg?: string;
  input?: unknown;
}

export interface ApiErrorObject {
  code?: string;
  message?: string;
  [key: string]: unknown;
}

export interface ApiErrorPayload {
  detail?: ApiErrorObject | FastApiValidationError[] | string;
}
