import React from 'react';
import {
  Clock,
  Server,
  Filter,
  BarChart3,
  Layers,
  FileSpreadsheet,
} from 'lucide-react';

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
  const menuItems = [
    { id: 'timeline' as ScreenTab, label: 'Dòng thời gian', icon: Clock },
    { id: 'devices' as ScreenTab, label: 'Chi tiết thiết bị', icon: Server },
    { id: 'filter' as ScreenTab, label: 'Bộ lọc & Tra cứu', icon: Filter },
    { id: 'stats' as ScreenTab, label: 'Thống kê viễn thông', icon: BarChart3 },
    { id: 'correlation' as ScreenTab, label: 'Gom nhóm tương quan', icon: Layers },
    { id: 'reports' as ScreenTab, label: 'Xuất báo cáo', icon: FileSpreadsheet },
  ];

  return (
    <aside className="w-64 border-r border-white/10 bg-[#111316] flex flex-col justify-between p-4">
      <div>
        <div className="px-3 mb-3 text-xs font-medium text-slate-500">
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
                className={`w-full flex items-center space-x-3 px-3 py-2.5 rounded-lg text-sm font-medium transition-all ${
                  isActive
                    ? 'bg-cyan-500/15 text-cyan-400 border border-cyan-500/35'
                    : 'text-zinc-400 hover:text-zinc-100 hover:bg-white/5'
                }`}
              >
                <Icon className={`w-4 h-4 ${isActive ? 'text-cyan-400' : 'text-zinc-500'}`} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>
      </div>
    </aside>
  );
};

export default Sidebar;
