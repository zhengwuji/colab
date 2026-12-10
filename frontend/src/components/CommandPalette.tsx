import React, { useEffect, useState } from 'react';
import { ArrowRight, Search } from 'lucide-react';
import { apiFetch } from '../api';
import type { PageKey } from '../types';
import { Modal } from './Modal';

interface SearchResultItem {
  type: string;
  id: string;
  page?: PageKey;
  title: string;
  subtitle: string;
}

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onNavigate: (page: PageKey) => void;
}

export const CommandPalette: React.FC<CommandPaletteProps> = ({ open, onClose, onNavigate }) => {
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<SearchResultItem[]>([]);

  useEffect(() => {
    if (!open) return;
    let active = true;
    const timer = setTimeout(() => {
      apiFetch<{ results: SearchResultItem[] }>(`/api/search?q=${encodeURIComponent(query)}`)
        .then((res) => {
          if (active) setResults(res.results);
        })
        .catch(() => {});
    }, 100);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [open, query]);

  const handleSelect = (item: SearchResultItem) => {
    const target = (item.type === 'page' ? item.id : item.page || 'overview') as PageKey;
    onNavigate(target);
    onClose();
  };

  return (
    <Modal open={open} title="全局快速搜索 (Ctrl + K)" onClose={onClose} maxWidth="580px">
      <div className="space-y-3">
        <div className="relative">
          <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-muted)]" />
          <input
            type="search"
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索页面模块、账号别名、在线模型、模型配方或代理节点..."
            className="w-full pl-9 pr-3 py-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm outline-none focus:border-blue-500"
          />
        </div>

        <div className="divide-y divide-[var(--border-subtle)] max-h-[360px] overflow-y-auto rounded-xl border border-[var(--border-subtle)]">
          {results.length === 0 ? (
            <div className="py-8 text-center text-sm text-[var(--text-muted)]">没有找到匹配结果</div>
          ) : (
            results.map((item) => (
              <button
                key={`${item.type}-${item.id}`}
                type="button"
                onClick={() => handleSelect(item)}
                className="w-full px-3.5 py-2.5 flex items-center justify-between text-left hover:bg-[var(--bg-surface-2)] cursor-pointer"
              >
                <div className="min-w-0">
                  <div className="text-sm font-medium truncate">{item.title}</div>
                  <div className="text-xs text-[var(--text-secondary)] truncate">{item.subtitle}</div>
                </div>
                <div className="flex items-center gap-2 shrink-0 ml-3">
                  <span className="text-[11px] px-2 py-0.5 rounded-full bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] text-[var(--text-secondary)]">
                    {item.type}
                  </span>
                  <ArrowRight className="w-3.5 h-3.5 text-[var(--text-muted)]" />
                </div>
              </button>
            ))
          )}
        </div>
      </div>
    </Modal>
  );
};
