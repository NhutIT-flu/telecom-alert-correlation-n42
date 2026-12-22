import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import axios from 'axios';
import type {
  AuthActivateRequest,
  AuthChangePasswordRequest,
  AuthLoginRequest,
  AuthMode,
  AuthStatus,
  AuthUser,
} from '../types/auth';
import { setUnauthorizedHandler } from '../services/api';
import { authService, parseApiError } from '../services/authService';
import { AuthContext, type AuthContextValue } from './useAuth';

const USE_MOCK = import.meta.env.VITE_USE_MOCK === 'true';

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [mode, setMode] = useState<AuthMode>(USE_MOCK ? 'mock' : 'checking');
  const [status, setStatus] = useState<AuthStatus>(USE_MOCK ? 'disabled' : 'checking');
  const [user, setUser] = useState<AuthUser | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const modeRef = useRef<AuthMode>(mode);

  useEffect(() => {
    modeRef.current = mode;
  }, [mode]);

  const clearError = useCallback(() => setError(null), []);
  const clearNotice = useCallback(() => setNotice(null), []);

  const applySessionCheckError = useCallback((err: unknown) => {
    const parsed = parseApiError(err);

    if (parsed.status === 401) {
      setMode('local');
      setUser(null);
      setStatus('unauthenticated');
      return;
    }

    if (
      parsed.status === 404 &&
      (parsed.code === 'USER_AUTH_DISABLED' || parsed.code === 'HTTP_404')
    ) {
      setMode('prototype');
      setUser(null);
      setStatus('disabled');
      return;
    }

    setMode('local');
    setUser(null);
    setStatus('unavailable');
    setError(parsed.message);
  }, []);

  const refreshSession = useCallback(async () => {
    if (USE_MOCK) {
      setMode('mock');
      setStatus('disabled');
      setUser(null);
      setError(null);
      return;
    }

    setStatus('checking');
    setError(null);

    try {
      const me = await authService.getMe();
      setMode('local');
      setUser(me);
      setStatus('authenticated');
    } catch (err) {
      applySessionCheckError(err);
    }
  }, [applySessionCheckError]);

  // Kiểm tra phiên khi khởi động / refresh trang (gọi bất đồng bộ để tránh setState đồng bộ trong effect)
  useEffect(() => {
    if (USE_MOCK) return;
    const controller = new AbortController();

    authService
      .getMe(controller.signal)
      .then((me) => {
        if (controller.signal.aborted) return;
        setMode('local');
        setUser(me);
        setStatus('authenticated');
      })
      .catch((err) => {
        if (controller.signal.aborted || axios.isCancel(err)) return;
        applySessionCheckError(err);
      });

    return () => controller.abort();
  }, [applySessionCheckError]);

  // Đăng ký interceptor xử lý 401 LOGIN_REQUIRED khi phiên hết hạn giữa chừng
  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (modeRef.current === 'local') {
        setUser(null);
        setStatus('unauthenticated');
        setNotice('Phiên đăng nhập đã hết hạn hoặc bị thu hồi. Vui lòng đăng nhập lại.');
      }
    });

    return () => {
      setUnauthorizedHandler(null);
    };
  }, []);

  const login = useCallback(async (payload: AuthLoginRequest): Promise<boolean> => {
    setError(null);
    setNotice(null);

    try {
      await authService.login({
        username: payload.username.trim(),
        password: payload.password,
      });

      try {
        const me = await authService.getMe();
        setMode('local');
        setUser(me);
        setStatus('authenticated');
        return true;
      } catch (meErr) {
        const parsed = parseApiError(meErr);
        setUser(null);

        if (parsed.status === 401) {
          setMode('local');
          setStatus('unauthenticated');
          setNotice('Phiên đăng nhập chưa được xác minh hoặc đã hết hạn. Vui lòng đăng nhập lại.');
          return false;
        }

        if (
          parsed.status === 404 &&
          (parsed.code === 'USER_AUTH_DISABLED' || parsed.code === 'HTTP_404')
        ) {
          setMode('prototype');
          setStatus('disabled');
          return false;
        }

        setMode('local');
        setStatus('unavailable');
        setError(parsed.message);
        return false;
      }
    } catch (err) {
      const parsed = parseApiError(err);
      setError(parsed.message);
      return false;
    }
  }, []);

  const activate = useCallback(async (payload: AuthActivateRequest): Promise<boolean> => {
    setError(null);
    setNotice(null);

    try {
      await authService.activate({
        username: payload.username.trim(),
        temporary_password: payload.temporary_password,
        new_password: payload.new_password,
      });
      setNotice('Kích hoạt tài khoản thành công. Vui lòng đăng nhập bằng mật khẩu mới.');
      return true;
    } catch (err) {
      const parsed = parseApiError(err);
      setError(parsed.message);
      return false;
    }
  }, []);

  const logout = useCallback(async (): Promise<void> => {
    setError(null);

    try {
      await authService.logout();
    } catch (err) {
      const parsed = parseApiError(err);
      if (parsed.status !== 401) {
        setError(parsed.message);
        return;
      }
    }

    setUser(null);
    setStatus('unauthenticated');
    setNotice('Bạn đã đăng xuất khỏi hệ thống.');
  }, []);

  const changePassword = useCallback(
    async (payload: AuthChangePasswordRequest): Promise<boolean> => {
      setError(null);

      try {
        await authService.changePassword(payload);
        setUser(null);
        setStatus('unauthenticated');
        setNotice('Đổi mật khẩu thành công. Vui lòng đăng nhập lại bằng mật khẩu mới.');
        return true;
      } catch (err) {
        const parsed = parseApiError(err);
        setError(parsed.message);
        return false;
      }
    },
    []
  );

  const hasRole = useCallback(
    (role: string) => Boolean(user?.roles?.includes(role)),
    [user]
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      mode,
      status,
      user,
      error,
      notice,
      refreshSession,
      login,
      activate,
      logout,
      changePassword,
      clearError,
      clearNotice,
      hasRole,
      isAdmin: hasRole('admin'),
    }),
    [
      mode,
      status,
      user,
      error,
      notice,
      refreshSession,
      login,
      activate,
      logout,
      changePassword,
      clearError,
      clearNotice,
      hasRole,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};
