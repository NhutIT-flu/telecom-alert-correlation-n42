import React, { useState } from 'react';
import { AlertCircle, Loader2, RefreshCw } from 'lucide-react';
import { Header, Sidebar } from './components/common';
import type { ScreenTab } from './components/common';
import { AuthProvider } from './context/AuthContext';
import { useAuth } from './context/useAuth';
import {
  DashboardOverviewPage,
  DeviceDetailPage,
  AlertSearchPage,
  DeviceStatsPage,
  CorrelationAlertsPage,
  ReportsPage,
  LoginPage,
} from './pages';

const AppContent: React.FC = () => {
  const { status, error, refreshSession } = useAuth();
  const [currentTab, setCurrentTab] = useState<ScreenTab>('timeline');

  if (status === 'checking') {
    return (
      <div className="h-full w-full bg-[#050507] text-zinc-200 flex items-center justify-center">
        <div className="flex items-center gap-2.5 text-sm text-zinc-400">
          <Loader2 className="w-4 h-4 animate-spin text-cyan-400" />
          <span>Đang kiểm tra phiên đăng nhập...</span>
        </div>
      </div>
    );
  }

  if (status === 'unavailable') {
    return (
      <div className="h-full w-full bg-[#050507] text-zinc-100 flex items-center justify-center p-4">
        <div className="w-full max-w-md rounded-2xl border border-rose-500/30 bg-[#111316] p-6 space-y-4 text-center shadow-2xl">
          <div className="mx-auto w-10 h-10 rounded-full bg-rose-950/50 border border-rose-500/30 flex items-center justify-center text-rose-400">
            <AlertCircle className="w-5 h-5" />
          </div>
          <div className="space-y-1">
            <h1 className="text-base font-semibold text-zinc-100">
              Không thể kiểm tra xác thực
            </h1>
            <p className="text-xs text-zinc-400 leading-relaxed">
              {error || 'Kho dữ liệu xác thực tạm thời không khả dụng. Vui lòng thử lại.'}
            </p>
          </div>
          <button
            type="button"
            onClick={() => void refreshSession()}
            className="h-9 px-4 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white text-xs font-semibold inline-flex items-center gap-1.5 transition"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            <span>Thử lại</span>
          </button>
        </div>
      </div>
    );
  }

  if (status === 'unauthenticated') {
    return <LoginPage />;
  }

  const renderActiveScreen = () => {
    switch (currentTab) {
      case 'timeline':
        return <DashboardOverviewPage />;
      case 'devices':
        return <DeviceDetailPage />;
      case 'filter':
        return <AlertSearchPage />;
      case 'stats':
        return <DeviceStatsPage />;
      case 'correlation':
        return <CorrelationAlertsPage />;
      case 'reports':
        return <ReportsPage />;
      default:
        return <DashboardOverviewPage />;
    }
  };

  return (
    <div className="h-full overflow-hidden bg-noc-bg text-slate-100 flex flex-col font-sans">
      <Header />
      <div className="flex flex-1 min-h-0 overflow-hidden">
        <Sidebar currentTab={currentTab} onSelectTab={setCurrentTab} />
        <main className="flex-1 min-h-0 overflow-y-auto p-6 bg-[#050507]/40">
          {renderActiveScreen()}
        </main>
      </div>
    </div>
  );
};

export const App: React.FC = () => {
  return (
    <AuthProvider>
      <AppContent />
    </AuthProvider>
  );
};

export default App;
