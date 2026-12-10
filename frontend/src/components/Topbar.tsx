import React, { useEffect, useState } from 'react';
import { Coins, Moon, RefreshCw, Search, ShieldCheck, Sun } from 'lucide-react';
import type { PageKey } from '../types';

const PAGE_TITLES: Record<PageKey, string> = {
  overview: '算力总览',
  accounts: '账号与算力池',
  race: '多区域抢卡',
  proxies: '代理节点池',
  workbench: '远端工作台',
  recipes: '模型配方广场',
  notebooks: 'Notebook 剧本 (.ipynb)',
  drive: '网盘与产出 (Google Drive)',
  models: '我的在线模型',
  gateway: '统一网关试验场',
  ledger: '算力账本审计',
  settings: '系统设置',
};

interface TopbarProps {
  activePage: PageKey;
  totalCu: number;
  onlineGpuCount: number;
  securityScore: number;
  unackAlerts: number;
  onOpenSearch: () => void;
  onOpenSecurity: () => void;
  onRefresh: () => void;
  refreshing: boolean;
}

export const Topbar: React.FC<TopbarProps> = ({
  activePage,
  totalCu,
  onlineGpuCount,
  securityScore,
  unackAlerts,
  onOpenSearch,
  onOpenSecurity,
  onRefresh,
  refreshing,
}) => {
  const [fontScale, setFontScale] = useState<number>(100);
  const [scheme, setScheme] = useState<string>(() => {
    try {
      return localStorage.getItem('color-scheme') || 'light dark';
    } catch {
      return 'light dark';
    }
  });

  useEffect(() => {
    document.documentElement.style.fontSize = `${fontScale}%`;
  }, [fontScale]);

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === 'color-scheme') {
        const val = e.newValue || 'light dark';
        setScheme(val);
        const meta = document.querySelector('meta[name="color-scheme"]');
        if (meta) meta.setAttribute('content', val);
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const isDarkRendered = () => {
    if (scheme === 'dark') return true;
    if (scheme === 'light') return false;
    return window.matchMedia('(prefers-color-scheme: dark)').matches;
  };

  // Modern Web Guidance two-state color scheme toggle (system vs opposite override)
  const toggleTheme = () => {
    const sysDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    const target = isDarkRendered() ? 'light' : 'dark';
    const matchesSystem = (target === 'dark') === sysDark;
    const nextMeta = matchesSystem ? 'light dark' : target;
    try {
      if (matchesSystem) {
        localStorage.removeItem('color-scheme');
      } else {
        localStorage.setItem('color-scheme', target);
      }
    } catch {
      // ignore
    }
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.setAttribute('content', nextMeta);
    setScheme(nextMeta);
  };

  const cycleScale = () => {
    setFontScale((prev) => (prev === 100 ? 108 : prev === 108 ? 94 : 100));
  };

  return (
    <header className="h-14 sticky top-0 z-20 px-6 flex items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]/95 backdrop-blur">
      <div className="flex items-center gap-3">
        <h2 className="text-[16px] font-semibold tracking-tight m-0">{PAGE_TITLES[activePage]}</h2>
      </div>

      <div className="flex items-center gap-2.5 flex-wrap">
        <div
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-semibold border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
          title="全池剩余计算单元"
        >
          <Coins className="w-3.5 h-3.5 text-amber-500" />
          <span>{totalCu.toFixed(1)}</span>
        </div>

        <div
          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-full text-xs font-semibold border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
          title="在线 GPU 显卡数"
        >
          <span className="w-2 h-2 rounded-full bg-emerald-500" />
          <span>{onlineGpuCount}</span>
        </div>

        <button
          type="button"
          onClick={onOpenSearch}
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-full text-xs text-[var(--text-secondary)] border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)] cursor-pointer"
        >
          <Search className="w-3.5 h-3.5" />
          <span>搜索...</span>
          <kbd className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] font-mono">
            Ctrl K
          </kbd>
        </button>

        <button
          type="button"
          onClick={onOpenSecurity}
          className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium border cursor-pointer ${
            unackAlerts > 0
              ? 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300'
              : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          }`}
        >
          <ShieldCheck className="w-3.5 h-3.5 text-emerald-500" />
          <span>安全体检 {securityScore}分</span>
        </button>

        <button
          type="button"
          onClick={cycleScale}
          title="切换界面字号缩放"
          className="px-2.5 py-1.5 rounded-full text-xs font-medium text-[var(--text-secondary)] border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:text-[var(--text-primary)] cursor-pointer"
        >
          T {fontScale}%
        </button>

        <button
          type="button"
          onClick={toggleTheme}
          title="切换亮色 / 暗色主题"
          aria-label="切换亮色或暗色主题"
          className="p-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
        >
          {isDarkRendered() ? <Sun className="w-4 h-4 text-amber-400" /> : <Moon className="w-4 h-4 text-indigo-500" />}
        </button>

        <button
          type="button"
          onClick={onRefresh}
          title="刷新当前页面数据"
          aria-label="刷新数据"
          className="p-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
        >
          <RefreshCw className={`w-4 h-4 ${refreshing ? 'animate-spin' : ''}`} />
        </button>
      </div>
    </header>
  );
};
