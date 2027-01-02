import React, { useState } from 'react';
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  Lock,
  Moon,
  ShieldCheck,
  Sun,
  User,
} from 'lucide-react';
import { MIN_PASSWORD_LENGTH } from '../types/auth';
import { useAuth } from '../context/useAuth';
import { useTheme } from '../hooks/useTheme';
import { DataSourceBadge } from '../components/common/DataSourceBadge';

type AuthFormMode = 'login' | 'activate';

export const LoginPage: React.FC = () => {
  const { login, activate, error, notice, clearError, clearNotice } = useAuth();
  const { theme, toggleTheme } = useTheme();

  const [formMode, setFormMode] = useState<AuthFormMode>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [temporaryPassword, setTemporaryPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const displayError = localError || error;

  const switchMode = (nextMode: AuthFormMode) => {
    setFormMode(nextMode);
    setLocalError(null);
    clearError();
    if (nextMode === 'activate') {
      clearNotice();
    }
    setPassword('');
    setTemporaryPassword('');
    setNewPassword('');
    setConfirmPassword('');
    setShowPassword(false);
  };

  const handleLoginSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    clearError();

    const trimmedUser = username.trim();
    if (!trimmedUser) {
      setLocalError('Vui lòng nhập tên đăng nhập.');
      return;
    }
    if (!password) {
      setLocalError('Vui lòng nhập mật khẩu.');
      return;
    }

    setSubmitting(true);
    await login({ username: trimmedUser, password });
    setSubmitting(false);
  };

  const handleActivateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);
    clearError();

    const trimmedUser = username.trim();
    if (!trimmedUser) {
      setLocalError('Vui lòng nhập tên đăng nhập.');
      return;
    }
    if (!temporaryPassword) {
      setLocalError('Vui lòng nhập mật khẩu tạm do quản trị viên cấp.');
      return;
    }
    if (newPassword.length < MIN_PASSWORD_LENGTH) {
      setLocalError(`Mật khẩu mới phải có ít nhất ${MIN_PASSWORD_LENGTH} ký tự.`);
      return;
    }
    if (newPassword !== confirmPassword) {
      setLocalError('Mật khẩu mới nhập lại không khớp.');
      return;
    }

    setSubmitting(true);
    const ok = await activate({
      username: trimmedUser,
      temporary_password: temporaryPassword,
      new_password: newPassword,
    });
    setSubmitting(false);

    if (ok) {
      setFormMode('login');
      setPassword('');
      setTemporaryPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setShowPassword(false);
    }
  };

  return (
    <div className="min-h-full h-full w-full overflow-y-auto bg-[#050507] text-zinc-100 flex flex-col">
      {/* Thanh trên cùng tối giản */}
      <div className="shrink-0 flex items-center justify-between px-6 py-4">
        <div className="flex items-center gap-2.5">
          <div className="p-2 rounded-lg bg-cyan-500/10 text-cyan-400 border border-cyan-500/20">
            <Activity className="w-4 h-4" />
          </div>
          <div>
            <div className="text-sm font-semibold text-zinc-100 leading-tight">
              N4.2 — NOC VNPT NET × UTH
            </div>
            <div className="text-[11px] text-zinc-400">
              Hệ thống Thu thập & Phân tích Cảnh báo Viễn thông
            </div>
          </div>
        </div>

        <button
          type="button"
          onClick={toggleTheme}
          aria-label={theme === 'dark' ? 'Chuyển sang giao diện sáng' : 'Chuyển sang giao diện tối'}
          className="h-9 w-9 inline-flex items-center justify-center rounded-lg border border-white/10 bg-[#111316] text-zinc-400 hover:text-zinc-100 hover:bg-white/[0.06] transition"
        >
          {theme === 'dark' ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
        </button>
      </div>

      {/* Khu vực thẻ đăng nhập trung tâm */}
      <div className="flex-1 flex items-center justify-center px-4 py-8">
        <div className="w-full max-w-md rounded-2xl border border-white/[0.08] bg-[#111316] shadow-2xl overflow-hidden">
          <div className="px-6 pt-6 pb-4 space-y-1.5 border-b border-white/[0.08]">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-cyan-400 text-xs font-medium">
                <ShieldCheck className="w-4 h-4" />
                <span>Xác thực nội bộ (Cookie HttpOnly &amp; CSRF)</span>
              </div>
              <DataSourceBadge mode="api" />
            </div>
            <h1 className="text-lg font-semibold text-zinc-100">
              {formMode === 'login' ? 'Đăng nhập hệ thống' : 'Kích hoạt tài khoản'}
            </h1>
            <p className="text-xs text-zinc-400">
              {formMode === 'login'
                ? 'Nhập tài khoản do quản trị viên hoặc người vận hành Backend bàn giao.'
                : 'Dành cho tài khoản mới nhận mật khẩu tạm từ quản trị viên.'}
            </p>
          </div>

          {/* Tab chuyển đổi */}
          <div className="grid grid-cols-2 border-b border-white/[0.08] bg-[#0a0b0d]">
            <button
              type="button"
              onClick={() => switchMode('login')}
              className={`h-10 text-xs font-semibold transition border-b-2 ${
                formMode === 'login'
                  ? 'border-cyan-400 text-cyan-300 bg-[#111316]'
                  : 'border-transparent text-zinc-400 hover:text-zinc-200'
              }`}
            >
              Đăng nhập
            </button>
            <button
              type="button"
              onClick={() => switchMode('activate')}
              className={`h-10 text-xs font-semibold transition border-b-2 ${
                formMode === 'activate'
                  ? 'border-cyan-400 text-cyan-300 bg-[#111316]'
                  : 'border-transparent text-zinc-400 hover:text-zinc-200'
              }`}
            >
              Kích hoạt tài khoản
            </button>
          </div>

          <div className="p-6 space-y-4">
            {notice && (
              <div
                role="status"
                className="flex items-start gap-2 rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-3 py-2.5 text-xs text-emerald-200"
              >
                <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0 mt-0.5" />
                <span className="leading-relaxed">{notice}</span>
              </div>
            )}

            {displayError && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-lg border border-rose-500/30 bg-rose-950/30 px-3 py-2.5 text-xs text-rose-200"
              >
                <AlertCircle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                <span className="leading-relaxed">{displayError}</span>
              </div>
            )}

            {formMode === 'login' ? (
              <form onSubmit={handleLoginSubmit} className="space-y-4">
                <div className="space-y-1.5">
                  <label htmlFor="login-username" className="block text-xs font-medium text-zinc-300">
                    Tên đăng nhập
                  </label>
                  <div className="relative">
                    <User className="w-4 h-4 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2" />
                    <input
                      id="login-username"
                      type="text"
                      autoComplete="username"
                      autoFocus
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      placeholder="Ví dụ: noc-admin"
                      className="w-full h-10 rounded-lg border border-white/10 bg-[#050507] pl-9 pr-3 text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50 focus:border-cyan-500/50"
                    />
                  </div>
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="login-password" className="block text-xs font-medium text-zinc-300">
                    Mật khẩu
                  </label>
                  <div className="relative">
                    <Lock className="w-4 h-4 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2" />
                    <input
                      id="login-password"
                      type={showPassword ? 'text' : 'password'}
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Nhập mật khẩu"
                      className="w-full h-10 rounded-lg border border-white/10 bg-[#050507] pl-9 pr-10 text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50 focus:border-cyan-500/50"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((v) => !v)}
                      aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                      className="absolute right-2.5 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-200 transition"
                    >
                      {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                  </div>
                </div>

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full h-10 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-sm font-semibold transition inline-flex items-center justify-center gap-2 disabled:opacity-60"
                >
                  {submitting && <Loader2 className="w-4 h-4 animate-spin" />}
                  <span>{submitting ? 'Đang đăng nhập...' : 'Đăng nhập'}</span>
                </button>
              </form>
            ) : (
              <form onSubmit={handleActivateSubmit} className="space-y-4">
                <div className="space-y-1.5">
                  <label htmlFor="activate-username" className="block text-xs font-medium text-zinc-300">
                    Tên đăng nhập
                  </label>
                  <div className="relative">
                    <User className="w-4 h-4 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2" />
                    <input
                      id="activate-username"
                      type="text"
                      autoComplete="username"
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      placeholder="Tên đăng nhập được cấp"
                      className="w-full h-10 rounded-lg border border-white/10 bg-[#050507] pl-9 pr-3 text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50 focus:border-cyan-500/50"
                    />
                  </div>
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="temp-password" className="block text-xs font-medium text-zinc-300">
                    Mật khẩu tạm
                  </label>
                  <div className="relative">
                    <KeyRound className="w-4 h-4 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2" />
                    <input
                      id="temp-password"
                      type={showPassword ? 'text' : 'password'}
                      autoComplete="one-time-code"
                      value={temporaryPassword}
                      onChange={(e) => setTemporaryPassword(e.target.value)}
                      placeholder="Nhập mật khẩu tạm từ admin"
                      className="w-full h-10 rounded-lg border border-white/10 bg-[#050507] pl-9 pr-10 text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50 focus:border-cyan-500/50"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((v) => !v)}
                      aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                      className="absolute right-2.5 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-200 transition"
                    >
                      {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                  </div>
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <label htmlFor="activate-new-password" className="block text-xs font-medium text-zinc-300">
                      Mật khẩu mới
                    </label>
                    <span
                      className={`text-[11px] font-mono ${
                        newPassword.length >= MIN_PASSWORD_LENGTH ? 'text-emerald-400' : 'text-zinc-500'
                      }`}
                    >
                      {newPassword.length}/{MIN_PASSWORD_LENGTH} ký tự
                    </span>
                  </div>
                  <input
                    id="activate-new-password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder={`Tối thiểu ${MIN_PASSWORD_LENGTH} ký tự`}
                    className="w-full h-10 rounded-lg border border-white/10 bg-[#050507] px-3 text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50 focus:border-cyan-500/50"
                  />
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="activate-confirm-password" className="block text-xs font-medium text-zinc-300">
                    Nhập lại mật khẩu mới
                  </label>
                  <input
                    id="activate-confirm-password"
                    type={showPassword ? 'text' : 'password'}
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    placeholder="Nhập lại đúng mật khẩu mới"
                    className="w-full h-10 rounded-lg border border-white/10 bg-[#050507] px-3 text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-cyan-500/50 focus:border-cyan-500/50"
                  />
                </div>

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full h-10 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-sm font-semibold transition inline-flex items-center justify-center gap-2 disabled:opacity-60"
                >
                  {submitting && <Loader2 className="w-4 h-4 animate-spin" />}
                  <span>{submitting ? 'Đang kích hoạt...' : 'Kích hoạt tài khoản'}</span>
                </button>
              </form>
            )}

            <p className="pt-2 border-t border-white/[0.06] text-[11px] text-zinc-500 leading-relaxed">
              Hệ thống không có mật khẩu mặc định. Tài khoản <span className="font-mono text-zinc-400">admin</span> đầu tiên được khởi tạo trên máy chủ Backend bởi người vận hành.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};

export default LoginPage;
