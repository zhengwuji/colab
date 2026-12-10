import React from 'react';
import {
  Activity,
  BookOpen,
  Bot,
  Box,
  Cloud,
  Cpu,
  Flame,
  Globe,
  LayoutDashboard,
  PanelLeftClose,
  PanelLeftOpen,
  ReceiptText,
  Settings,
  Terminal,
  Users,
  Zap,
} from 'lucide-react';
import type { PageKey } from '../types';

interface SidebarProps {
  activePage: PageKey;
  onNavigate: (p: PageKey) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  proxyCount: number;
  notebookCount: number;
  onlineModelCount: number;
  raceRunning: boolean;
}

interface NavGroup {
  label: string;
  items: Array<{
    key: PageKey;
    label: string;
    icon: React.FC<{ className?: string }>;
    badge?: string | number;
    badgeTone?: 'blue' | 'green' | 'amber';
  }>;
}

export const Sidebar: React.FC<SidebarProps> = ({
  activePage,
  onNavigate,
  collapsed,
  onToggleCollapse,
  proxyCount,
  notebookCount,
  onlineModelCount,
  raceRunning,
}) => {
  const groups: NavGroup[] = [
    {
      label: '算力调度',
      items: [
        { key: 'overview', label: '算力总览', icon: LayoutDashboard },
        { key: 'accounts', label: '账号与算力池', icon: Users },
        {
          key: 'race',
          label: '多区域抢卡',
          icon: Zap,
          badge: raceRunning ? '运行中' : undefined,
          badgeTone: 'amber',
        },
        {
          key: 'proxies',
          label: '代理节点池',
          icon: Globe,
          badge: proxyCount,
          badgeTone: 'green',
        },
        { key: 'workbench', label: '远端工作台', icon: Terminal },
      ],
    },
    {
      label: '模型与网关',
      items: [
        { key: 'recipes', label: '模型配方广场', icon: Box },
        {
          key: 'notebooks',
          label: 'Notebook 剧本',
          icon: BookOpen,
          badge: notebookCount > 0 ? notebookCount : undefined,
          badgeTone: 'blue',
        },
        { key: 'drive', label: '网盘与产出', icon: Cloud },
        {
          key: 'models',
          label: '我的在线模型',
          icon: Cpu,
          badge: onlineModelCount,
          badgeTone: 'green',
        },
        { key: 'gateway', label: '统一网关试验场', icon: Bot },
      ],
    },
    {
      label: '账单与系统',
      items: [
        { key: 'ledger', label: '算力账本审计', icon: ReceiptText },
        { key: 'settings', label: '系统设置', icon: Settings },
      ],
    },
  ];

  return (
    <aside
      className={`shrink-0 h-screen sticky top-0 flex flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] transition-all duration-200 ${
        collapsed ? 'w-[68px]' : 'w-[228px]'
      }`}
    >
      <div className="h-14 px-3.5 flex items-center justify-between border-b border-[var(--border-subtle)]">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-blue-600 via-indigo-600 to-violet-600 text-white flex items-center justify-center shrink-0 shadow-sm">
            <Flame className="w-4 h-4" />
          </div>
          {!collapsed && (
            <div className="min-w-0">
              <div className="text-[15px] font-bold tracking-tight truncate">魔鬼colab辅助</div>
              <div className="text-[11px] text-[var(--text-muted)] leading-tight truncate">多区域算力调度台</div>
            </div>
          )}
        </div>
        <button
          type="button"
          onClick={onToggleCollapse}
          title={collapsed ? '展开侧边栏' : '折叠侧边栏'}
          className="p-1.5 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-surface-2)] cursor-pointer"
        >
          {collapsed ? <PanelLeftOpen className="w-4 h-4" /> : <PanelLeftClose className="w-4 h-4" />}
        </button>
      </div>

      <nav className="flex-1 overflow-y-auto py-3 px-2.5 space-y-5" aria-label="主导航">
        {groups.map((group) => (
          <div key={group.label}>
            {!collapsed && (
              <div className="px-2.5 mb-1.5 text-[11px] font-semibold tracking-wider text-[var(--text-muted)] uppercase">
                {group.label}
              </div>
            )}
            <div className="space-y-0.5">
              {group.items.map((item) => {
                const Icon = item.icon;
                const active = activePage === item.key;
                return (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => onNavigate(item.key)}
                    title={collapsed ? item.label : undefined}
                    className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-xl text-[13.5px] font-medium transition-colors cursor-pointer ${
                      active
                        ? 'bg-[var(--accent-soft)] text-[var(--accent)] font-semibold'
                        : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-2)] hover:text-[var(--text-primary)]'
                    }`}
                  >
                    <Icon className={`w-4 h-4 shrink-0 ${active ? 'text-[var(--accent)]' : ''}`} />
                    {!collapsed && <span className="truncate flex-1 text-left">{item.label}</span>}
                    {!collapsed && item.badge !== undefined && (
                      <span
                        className={`text-[11px] px-1.5 py-0.5 rounded-full font-semibold ${
                          item.badgeTone === 'amber'
                            ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                            : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                        }`}
                      >
                        {item.badge}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {!collapsed && (
        <div className="p-3 border-t border-[var(--border-subtle)] text-[11px] text-[var(--text-muted)] flex items-center justify-between">
          <span className="flex items-center gap-1.5">
            <Activity className="w-3.5 h-3.5 text-emerald-500" />
            守护进程在线
          </span>
          <span>v1.0.0</span>
        </div>
      )}
    </aside>
  );
};
