import React from 'react';
import {
  Clock,
  Server,
  Filter,
  BarChart3,
  Layers,
  FileSpreadsheet,
  Sun,
  Moon,
} from 'lucide-react';
import { useTheme } from '../../hooks/useTheme';

export type ScreenTab =
  | 'timeline'
  | 'devices'
  | 'filter'
  | 'stats'
  | 'correlation'
  | 'reports';

interface SidebarProps {
  currentTab: ScreenTab;
  onSelectTab: (tab: ScreenTab) => void;
}

export const Sidebar: React.FC<SidebarProps> = ({ currentTab, onSelectTab }) => {
  const { theme, toggleTheme } = useTheme();
  const menuItems = [
    { id: 'timeline' as ScreenTab, label: 'Dòng thời gian', icon: Clock },
    { id: 'devices' as ScreenTab, label: 'Chi tiết thiết bị', icon: Server },
    { id: 'filter' as ScreenTab, label: 'Bộ lọc & Tra cứu', icon: Filter },
    { id: 'stats' as ScreenTab, label: 'Thống kê viễn thông', icon: BarChart3 },
    { id: 'correlation' as ScreenTab, label: 'Gom nhóm tương quan', icon: Layers },
    { id: 'reports' as ScreenTab, label: 'Xuất báo cáo', icon: FileSpreadsheet },
  ];

  return (
    <aside className="w-64 h-full shrink-0 overflow-y-auto border-r border-white/[0.08] bg-[#111316] flex flex-col justify-between p-4">
      <div>
        <div className="px-3 mb-2 text-xs font-medium text-zinc-500">
          Mục điều hành
        </div>
        <nav className="space-y-1">
          {menuItems.map((item) => {
            const Icon = item.icon;
            const isActive = currentTab === item.id;
            return (
              <button
                key={item.id}
                onClick={() => onSelectTab(item.id)}
                className={`w-full h-9 flex items-center gap-2.5 px-3 rounded-lg text-sm font-medium transition-colors ${
                  isActive
                    ? 'bg-white/[0.06] text-zinc-100 border border-white/[0.08]'
                    : 'text-zinc-400 hover:text-zinc-100 hover:bg-white/[0.04] border border-transparent'
                }`}
              >
                <Icon
                  className={`w-4 h-4 shrink-0 ${isActive ? 'text-cyan-400' : 'text-zinc-500'}`}
                  strokeWidth={1.5}
                />
                <span className="truncate">{item.label}</span>
              </button>
            );
          })}
        </nav>
      </div>

      <div className="pt-3 border-t border-white/[0.08]">
        <button
          type="button"
          onClick={toggleTheme}
          aria-label={theme === 'dark' ? 'Chuyển sang giao diện sáng' : 'Chuyển sang giao diện tối'}
          title={theme === 'dark' ? 'Giao diện sáng' : 'Giao diện tối'}
          className="w-full h-9 flex items-center gap-2.5 px-3 rounded-lg text-sm font-medium text-zinc-400 hover:text-zinc-100 hover:bg-white/[0.04] border border-transparent transition-colors focus:outline-none focus:ring-2 focus:ring-cyan-500/50"
        >
          {theme === 'dark' ? (
            <>
              <Sun className="w-4 h-4 shrink-0 text-zinc-500" strokeWidth={1.5} />
              <span className="truncate">Giao diện sáng</span>
            </>
          ) : (
            <>
              <Moon className="w-4 h-4 shrink-0 text-zinc-500" strokeWidth={1.5} />
              <span className="truncate">Giao diện tối</span>
            </>
          )}
        </button>
      </div>
    </aside>
  );
};

export default Sidebar;
