import React from 'react';
import { Database, Server } from 'lucide-react';

export type DataSourceBadgeMode = 'api' | 'fixture';

interface DataSourceBadgeProps {
  mode?: DataSourceBadgeMode;
  label?: string;
  className?: string;
}

/**
 * Badge dùng chung để phân biệt minh bạch dữ liệu API Lab với dữ liệu Fixture/Mock
 * trên tất cả các màn hình (N42-114 / FR-11).
 */
export const DataSourceBadge: React.FC<DataSourceBadgeProps> = ({
  mode = 'api',
  label,
  className = '',
}) => {
  const isFixture = mode === 'fixture';
  return (
    <span
      data-source-mode={mode}
      className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs font-medium border whitespace-nowrap ${
        isFixture
          ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
          : 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
      } ${className}`}
    >
      {isFixture ? (
        <Database className="w-3 h-3 shrink-0" />
      ) : (
        <Server className="w-3 h-3 shrink-0" />
      )}
      <span>{label ?? (isFixture ? 'Fixture / Mock' : 'API Lab')}</span>
    </span>
  );
};

export default DataSourceBadge;
