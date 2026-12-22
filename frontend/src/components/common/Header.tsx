import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  ShieldCheck,
  Wifi,
  Globe,
  User,
  KeyRound,
  LogOut,
  ChevronDown,
} from 'lucide-react';
import { alertService } from '../../services';
import { useAuth } from '../../context/useAuth';
import { ChangePasswordModal } from '../auth/ChangePasswordModal';

export const Header: React.FC = () => {
  const { mode, user, logout } = useAuth();
  const [timeIct, setTimeIct] = useState<string>('');
  const [timeUtc, setTimeUtc] = useState<string>('');
  const [backendStatus, setBackendStatus] = useState<'UP' | 'DOWN' | 'MOCK' | 'CHECKING'>('CHECKING');
  const [menuOpen, setMenuOpen] = useState<boolean>(false);
  const [changePwOpen, setChangePwOpen] = useState<boolean>(false);
  const [loggingOut, setLoggingOut] = useState<boolean>(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const updateClocks = () => {
      const now = new Date();
      setTimeIct(now.toLocaleTimeString('vi-VN', { timeZone: 'Asia/Ho_Chi_Minh' }));
      setTimeUtc(now.toLocaleTimeString('en-GB', { timeZone: 'UTC' }));
    };

    updateClocks();
    const timer = setInterval(updateClocks, 1000);

    let ignore = false;
    alertService
      .getHealth()
      .then((res) => {
        if (!ignore) {
          if (res.status === 'UP') setBackendStatus('UP');
          else if (res.status === 'MOCK') setBackendStatus('MOCK');
          else setBackendStatus('DOWN');
        }
      })
      .catch(() => {
        if (!ignore) setBackendStatus('DOWN');
      });

    return () => {
      ignore = true;
      clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (!menuOpen) return;
    const handleClickOutside = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', handleClickOutside);
    window.addEventListener('keydown', handleEsc);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      window.removeEventListener('keydown', handleEsc);
    };
  }, [menuOpen]);

  const handleLogout = async () => {
    setLoggingOut(true);
    setMenuOpen(false);
    await logout();
    setLoggingOut(false);
  };

  return (
    <header className="h-16 shrink-0 border-b border-white/[0.08] bg-[#111316] px-6 flex items-center justify-between text-zinc-100">
      <div className="flex items-center gap-3">
        <div className="p-2 bg-cyan-500/10 rounded-lg text-cyan-400 border border-white/[0.06]">
          <Activity className="w-4 h-4" />
        </div>
        <div>
          <div className="flex items-center gap-2">
            <h1 className="font-semibold text-sm text-zinc-100">
              N4.2 — NOC VNPT NET × UTH
            </h1>
            <span className="text-[11px] font-mono tabular-nums px-1.5 py-0.5 rounded bg-zinc-900 text-zinc-400 border border-white/[0.08]">
              Baseline 03/11/2026
            </span>
          </div>
          <p className="text-xs text-zinc-400">Hệ thống Thu thập & Phân tích Cảnh báo Viễn thông</p>
        </div>
      </div>

      <div className="flex items-center space-x-5 text-xs">
        {/* Kết nối Backend API theo Baseline */}
        <div className="flex items-center space-x-2">
          <Wifi className="w-4 h-4 text-slate-400" />
          <span className="text-slate-400">Backend Liveness:</span>
          <span
            className={`font-mono font-medium px-2 py-0.5 rounded text-[11px] ${backendStatus === 'UP'
                ? 'bg-emerald-500/20 text-emerald-400 border border-emerald-500/30'
                : backendStatus === 'MOCK'
                  ? 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/30'
                  : 'bg-amber-500/20 text-amber-300 border border-amber-500/30'
              }`}
          >
            {backendStatus === 'UP' ? 'ONLINE' : backendStatus === 'MOCK' ? 'DEV MOCK' : 'STANDBY'}
          </span>
        </div>

        {/* Khung múi giờ hiển thị minh bạch theo ARCHITECTURE_DESIGN Mục 5 */}
        <div className="flex items-center space-x-4 border-l border-white/10 pl-5">
          <div className="flex items-center space-x-1.5">
            <ShieldCheck className="w-4 h-4 text-emerald-400" />
            <span className="text-slate-400">ICT (UTC+7):</span>
            <span className="font-mono text-cyan-300">{timeIct || '--:--:--'}</span>
          </div>
          <div className="flex items-center space-x-1.5 text-slate-500">
            <Globe className="w-3.5 h-3.5" />
            <span>UTC:</span>
            <span className="font-mono text-slate-400">{timeUtc || '--:--:--'}</span>
          </div>
        </div>

        {/* Tài khoản người dùng (chế độ N42_USER_AUTH_MODE=local) */}
        {mode === 'local' && user && (
          <div ref={menuRef} className="relative border-l border-white/10 pl-5">
            <button
              type="button"
              onClick={() => setMenuOpen((v) => !v)}
              aria-expanded={menuOpen}
              aria-haspopup="menu"
              className="h-9 px-2.5 rounded-lg border border-white/10 bg-white/[0.04] hover:bg-white/[0.08] flex items-center gap-2 transition"
            >
              <div className="w-6 h-6 rounded-full bg-cyan-500/15 text-cyan-400 border border-cyan-500/30 flex items-center justify-center">
                <User className="w-3.5 h-3.5" />
              </div>
              <div className="text-left leading-tight">
                <div className="text-xs font-medium text-zinc-100 max-w-[120px] truncate">
                  {user.username}
                </div>
                {user.roles.length > 0 && (
                  <div className="text-[10px] font-mono text-cyan-400 uppercase">
                    {user.roles.join(', ')}
                  </div>
                )}
              </div>
              <ChevronDown className="w-3.5 h-3.5 text-zinc-400" />
            </button>

            {menuOpen && (
              <div
                role="menu"
                className="absolute right-0 mt-2 w-48 rounded-xl border border-white/10 bg-[#141619] shadow-2xl py-1.5 z-50"
              >
                <div className="px-3 py-2 border-b border-white/[0.08]">
                  <div className="text-xs font-semibold text-zinc-100 truncate">
                    {user.username}
                  </div>
                  <div className="text-[11px] font-mono text-zinc-400 truncate">
                    Vai trò: {user.roles.length > 0 ? user.roles.join(', ') : '—'}
                  </div>
                </div>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setMenuOpen(false);
                    setChangePwOpen(true);
                  }}
                  className="w-full px-3 py-2 text-left text-xs text-zinc-200 hover:bg-white/[0.06] flex items-center gap-2 transition"
                >
                  <KeyRound className="w-3.5 h-3.5 text-cyan-400" />
                  <span>Đổi mật khẩu</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  disabled={loggingOut}
                  onClick={handleLogout}
                  className="w-full px-3 py-2 text-left text-xs text-rose-300 hover:bg-rose-950/40 flex items-center gap-2 transition disabled:opacity-50"
                >
                  <LogOut className="w-3.5 h-3.5 text-rose-400" />
                  <span>{loggingOut ? 'Đang đăng xuất...' : 'Đăng xuất'}</span>
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      <ChangePasswordModal
        isOpen={changePwOpen}
        onClose={() => setChangePwOpen(false)}
      />
    </header>
  );
};

export default Header;
