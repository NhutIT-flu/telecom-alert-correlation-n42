import { createContext, useContext } from 'react';
import type {
  AuthActivateRequest,
  AuthChangePasswordRequest,
  AuthLoginRequest,
  AuthMode,
  AuthStatus,
  AuthUser,
} from '../types/auth';

export interface AuthContextValue {
  mode: AuthMode;
  status: AuthStatus;
  user: AuthUser | null;
  error: string | null;
  notice: string | null;
  refreshSession: () => Promise<void>;
  login: (payload: AuthLoginRequest) => Promise<boolean>;
  activate: (payload: AuthActivateRequest) => Promise<boolean>;
  logout: () => Promise<void>;
  changePassword: (payload: AuthChangePasswordRequest) => Promise<boolean>;
  clearError: () => void;
  clearNotice: () => void;
  hasRole: (role: string) => boolean;
  isAdmin: boolean;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside an AuthProvider');
  }
  return ctx;
}
