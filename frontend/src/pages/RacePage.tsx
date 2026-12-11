import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  BellRing,
  BookmarkPlus,
  Copy,
  Flame,
  Globe,
  History,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Square,
  Trash2,
  Volume2,
  Wrench,
  X,
  Zap,
} from 'lucide-react';
import { apiFetch, formatTimeShort } from '../api';
import type { GpuTier, PageKey, RaceLogItem, RacerPresetItem, RaceTaskItem, RegionSummary } from '../types';
import { playVictoryChime, unlockAlarmAudio } from '../utils/alarmAudio';

interface RaceStatePayload {
  running: boolean;
  active_task_id: string | null;
  gpu_tiers: GpuTier[];
  regions: RegionSummary[];
  accounts: Array<{ id: string; alias: string; cu_balance: number; mode: string; preferred_region: string; status: string }>;
  notebooks?: Array<{ id: string; name: string; filename: string }>;
  tasks: RaceTaskItem[];
  presets?: RacerPresetItem[];
  latest_task_id: string | null;
  logs: RaceLogItem[];
  heatmap: Array<{ region_code: string; region_name: string; attempts: number; hits: number; hit_rate_pct: number }>;
  recommended_regions: string[];
}

interface RacePageProps {
  onNavigate: (p: PageKey, extra?: { runtimeId?: string }) => void;
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
  soundEnabled: boolean;
  onToggleSound: (v: boolean) => void;
  onPreviewWinAlarm: () => void;
}

export const RacePage: React.FC<RacePageProps> = ({
  onNavigate,
  onRefreshGlobal,
  onToast,
  soundEnabled,
  onToggleSound,
  onPreviewWinAlarm,
}) => {
  const [state, setState] = useState<RaceStatePayload | null>(null);
  const [selectedGpus, setSelectedGpus] = useState<string[]>(['G4-Blackwell-96GB', 'A100-40GB', 'L4-24GB']);
  const [selectedAccountIds, setSelectedAccountIds] = useState<string[]>([]);
  const [selectedRegions, setSelectedRegions] = useState<string[]>(['SE', 'US', 'JP', 'SG', 'DE', 'NL']);
  const [pollInterval, setPollInterval] = useState(5);
  const [maxRounds, setMaxRounds] = useState(0);
  const [fallbackMode, setFallbackMode] = useState<'timeout_downgrade' | 'hold_and_upgrade'>('timeout_downgrade');
  const [downgradeRounds, setDowngradeRounds] = useState(4);
  const [stickyGeo, setStickyGeo] = useState(true);
  const [jitterEnabled, setJitterEnabled] = useState(true);
  const [useProxy, setUseProxy] = useState(true);
  const [highRam, setHighRam] = useState(true);
  const [concurrency, setConcurrency] = useState(3);
  const [targetWinCount, setTargetWinCount] = useState(1);
  const [postWinNotebookId, setPostWinNotebookId] = useState('');
  const [minVramGb, setMinVramGb] = useState(0);
  const [presetName, setPresetName] = useState('');
  const [savingPreset, setSavingPreset] = useState(false);

  // Terminal state
  const [logs, setLogs] = useState<RaceLogItem[]>([]);
  const [viewingTaskId, setViewingTaskId] = useState<string | null>(null);
  const [sseConnected, setSseConnected] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [searchKw, setSearchKw] = useState('');
  const [levelFilter, setLevelFilter] = useState<'all' | 'success' | 'info' | 'proxy'>('all');
  const [groupByRound, setGroupByRound] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const termEndRef = useRef<HTMLDivElement | null>(null);
  const esRef = useRef<EventSource | null>(null);

  const loadState = useCallback(async () => {
    try {
      const data = await apiFetch<RaceStatePayload>('/api/race/state');
      setState(data);
      setSelectedAccountIds((prev) => (prev.length === 0 ? data.accounts.map((a) => a.id) : prev));
      if (!viewingTaskId && data.logs.length > 0) {
        setLogs(data.logs);
        setViewingTaskId(data.latest_task_id);
      }
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [onToast, viewingTaskId]);

  useEffect(() => {
    loadState();
  }, [loadState]);

  const connectSse = useCallback(() => {
    if (esRef.current) {
      esRef.current.close();
    }
    const es = new EventSource('/api/race/stream');
    esRef.current = es;
    es.onopen = () => setSseConnected(true);
    es.onerror = () => setSseConnected(false);
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.kind === 'connected') {
          setSseConnected(true);
          setLogs((prev) => {
            if (prev.some((l) => l.event_type === 'connected_banner')) return prev;
            return [
              ...prev,
              {
                ts: msg.ts,
                round_num: 0,
                level: 'info',
                event_type: 'connected_banner',
                account_alias: '',
                country_code: '',
                country_name: '',
                message: msg.message,
              },
            ];
          });
        } else if (msg.kind === 'log') {
          setLogs((prev) => [...prev, msg]);
        } else if (msg.kind === 'status') {
          loadState();
          if (msg.status === 'won') {
            onRefreshGlobal();
            onToast(`抢卡成功！账号「${msg.winner_account_alias}」锁定 ${msg.winner_gpu}`);
          }
        }
      } catch {
        // ignore heartbeat
      }
    };
  }, [loadState, onRefreshGlobal, onToast]);

  useEffect(() => {
    connectSse();
    return () => {
      esRef.current?.close();
    };
  }, [connectSse]);

  useEffect(() => {
    if (autoScroll) {
      termEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }
  }, [logs, autoScroll]);

  const toggleGpu = (id: string) => {
    setSelectedGpus((prev) => (prev.includes(id) ? (prev.length > 1 ? prev.filter((x) => x !== id) : prev) : [...prev, id]));
  };

  const moveGpu = (idx: number, delta: -1 | 1) => {
    setSelectedGpus((prev) => {
      const next = [...prev];
      const target = idx + delta;
      if (target < 0 || target >= next.length) return prev;
      [next[idx], next[target]] = [next[target], next[idx]];
      return next;
    });
  };

  const toggleAccount = (id: string) => {
    setSelectedAccountIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const toggleRegion = (code: string) => {
    setSelectedRegions((prev) => (prev.includes(code) ? (prev.length > 1 ? prev.filter((x) => x !== code) : prev) : [...prev, code]));
  };

  const handleStart = async () => {
    unlockAlarmAudio();
    if (selectedGpus.length === 0) return onToast('请至少选择一个要抢的算力卡档位', 'err');
    if (selectedRegions.length === 0) return onToast('请至少选择一个探测区域', 'err');
    setSubmitting(true);
    try {
      setLogs([]);
      const res = await apiFetch<{ task_id: string }>('/api/race/start', {
        method: 'POST',
        body: JSON.stringify({
          gpu_priorities: selectedGpus,
          account_ids: selectedAccountIds,
          regions: selectedRegions,
          poll_interval_sec: pollInterval,
          max_rounds: maxRounds,
          fallback_mode: fallbackMode,
          downgrade_after_rounds: downgradeRounds,
          sticky_geo: stickyGeo,
          jitter_enabled: jitterEnabled,
          use_proxy: useProxy,
          high_ram: highRam,
          concurrency,
          target_win_count: targetWinCount,
          post_win_notebook_id: postWinNotebookId,
          min_vram_gb: minVramGb,
        }),
      });
      setViewingTaskId(res.task_id);
      onToast('已启动多区域并发抢卡引擎');
      await loadState();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setSubmitting(false);
    }
  };

  const applyPreset = (p: RacerPresetItem) => {
    setSelectedGpus(p.gpu_priorities.length ? p.gpu_priorities : ['G4-Blackwell-96GB']);
    setMinVramGb(Number(p.min_vram_gb || 0));
    if (p.account_ids?.length) setSelectedAccountIds(p.account_ids);
    if (p.regions?.length) setSelectedRegions(p.regions);
    setPollInterval(Number(p.poll_interval_sec || 5));
    setMaxRounds(Number(p.max_rounds || 0));
    setFallbackMode(p.fallback_mode || 'timeout_downgrade');
    setDowngradeRounds(Number(p.downgrade_after_rounds || 4));
    setStickyGeo(Boolean(p.sticky_geo));
    setJitterEnabled(Boolean(p.jitter_enabled));
    setConcurrency(Number(p.concurrency || 3));
    setUseProxy(Boolean(p.use_proxy));
    setHighRam(Boolean(p.high_ram));
    setTargetWinCount(Number(p.target_win_count || 1));
    setPostWinNotebookId(p.post_win_notebook_id || '');
    onToast(`已加载抢卡预设「${p.name}」`);
  };

  const handleSavePreset = async () => {
    const name = presetName.trim();
    if (!name) return onToast('请输入预设方案名称', 'err');
    if (selectedGpus.length === 0) return onToast('请先选择至少一个目标算力卡档位', 'err');
    setSavingPreset(true);
    try {
      await apiFetch('/api/race/presets', {
        method: 'POST',
        body: JSON.stringify({
          name,
          gpu_priorities: selectedGpus,
          min_vram_gb: minVramGb,
          account_ids: selectedAccountIds,
          regions: selectedRegions,
          poll_interval_sec: pollInterval,
          max_rounds: maxRounds,
          fallback_mode: fallbackMode,
          downgrade_after_rounds: downgradeRounds,
          sticky_geo: stickyGeo,
          jitter_enabled: jitterEnabled,
          concurrency,
          use_proxy: useProxy,
          high_ram: highRam,
          target_win_count: targetWinCount,
          post_win_notebook_id: postWinNotebookId,
        }),
      });
      setPresetName('');
      onToast(`已保存抢卡预设「${name}」`);
      await loadState();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setSavingPreset(false);
    }
  };

  const handleDeletePreset = async (id: string, name: string) => {
    try {
      await apiFetch(`/api/race/presets/${id}`, { method: 'DELETE' });
      onToast(`已删除预设「${name}」`);
      await loadState();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleStop = async () => {
    try {
      await apiFetch('/api/race/stop', { method: 'POST' });
      onToast('已发送停止信号');
      await loadState();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleReplayTask = async (taskId: string) => {
    try {
      const res = await apiFetch<{ logs: RaceLogItem[] }>(`/api/race/tasks/${taskId}/logs`);
      setLogs(res.logs);
      setViewingTaskId(taskId);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleDeleteTask = async (taskId: string) => {
    try {
      await apiFetch(`/api/race/tasks/${taskId}`, { method: 'DELETE' });
      onToast('已删除任务记录');
      await loadState();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleClearTasks = async () => {
    try {
      await apiFetch('/api/race/tasks', { method: 'DELETE' });
      onToast('已清空已完成的历史任务');
      await loadState();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const filteredLogs = useMemo(() => {
    const kw = searchKw.trim().toLowerCase();
    return logs.filter((l) => {
      if (levelFilter === 'success' && l.level !== 'success') return false;
      if (levelFilter === 'info' && !['dispatch', 'won', 'cancel', 'init'].includes(l.event_type)) return false;
      if (levelFilter === 'proxy' && !l.event_type.startsWith('proxy')) return false;
      if (!kw) return true;
      return (
        l.message.toLowerCase().includes(kw) ||
        (l.account_alias || '').toLowerCase().includes(kw) ||
        (l.country_code || '').toLowerCase().includes(kw) ||
        (l.country_name || '').toLowerCase().includes(kw) ||
        (l.event_type || '').toLowerCase().includes(kw)
      );
    });
  }, [logs, searchKw, levelFilter]);

  const groupedRounds = useMemo(() => {
    const map = new Map<number, RaceLogItem[]>();
    for (const l of filteredLogs) {
      const arr = map.get(l.round_num) || [];
      arr.push(l);
      map.set(l.round_num, arr);
    }
    return Array.from(map.entries());
  }, [filteredLogs]);

  const copyLogs = async () => {
    const txt = filteredLogs.map((l) => `[${l.ts}] ${l.country_code ? `[${l.country_code} ${l.country_name}] ` : ''}${l.message}`).join('\n');
    try {
      await navigator.clipboard.writeText(txt);
      onToast(`已复制 ${filteredLogs.length} 条日志`);
    } catch {
      onToast('复制失败，请手动选中终端文本', 'err');
    }
  };

  if (!state) {
    return <div className="p-8 text-center text-sm text-[var(--text-muted)]">正在加载多区域并发抢卡控制台...</div>;
  }

  return (
    <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
      {/* Left: Race Configuration Panel */}
      <div className="card p-5 xl:col-span-5 space-y-5">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-amber-500/15 text-amber-600 dark:text-amber-400 flex items-center justify-center">
              <Zap className="w-5 h-5" />
            </div>
            <div>
              <div className="font-bold text-[15px]">竞速抢卡配置</div>
              <div className="text-xs text-[var(--text-muted)]">多档位按优先级轮调 · 首胜两阶段安全释放冗余</div>
            </div>
          </div>
          <span
            className={`text-xs px-2.5 py-1 rounded-full font-semibold ${
              state.running
                ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                : 'bg-[var(--bg-surface-2)] text-[var(--text-secondary)] border border-[var(--border-subtle)]'
            }`}
          >
            {state.running ? '● 竞速中' : '● 待命'}
          </span>
        </div>

        {/* Racer Strategy Presets Bar */}
        <div className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] space-y-2 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-[var(--text-secondary)]">策略预设方案 ({(state.presets || []).length})</span>
            <div className="flex items-center gap-1.5">
              <input
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                placeholder="输入方案名（如 96G旗舰）"
                className="w-36 px-2 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-xs"
              />
              <button
                type="button"
                disabled={savingPreset}
                onClick={handleSavePreset}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer disabled:opacity-50"
              >
                <BookmarkPlus className="w-3.5 h-3.5" /> 存为预设
              </button>
            </div>
          </div>
          {(state.presets || []).length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {(state.presets || []).map((p) => (
                <div
                  key={p.id}
                  className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-blue-500/30 bg-blue-500/8 text-blue-700 dark:text-blue-300"
                >
                  <button type="button" onClick={() => applyPreset(p)} className="font-semibold hover:underline cursor-pointer">
                    {p.name}
                  </button>
                  <button
                    type="button"
                    onClick={() => handleDeletePreset(p.id, p.name)}
                    title={`删除预设 ${p.name}`}
                    className="opacity-70 hover:text-rose-500 cursor-pointer"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* 01 All Supported Colab Accelerators Priority Grid + High-RAM Toggle */}
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-blue-600 dark:text-blue-400">
              01 全部支持的算力卡档位（共 {state.gpu_tiers.length} 档 · 显示每小时点数）
            </span>
            <div className="flex items-center gap-1.5 text-[11px]">
              <button
                type="button"
                onClick={() => setSelectedGpus(['G4-Blackwell-96GB', 'H100-80GB', 'A100-80GB', 'A100-40GB'])}
                className="px-2 py-0.5 rounded bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] hover:border-blue-500 cursor-pointer"
              >
                高端 GPU
              </button>
              <button
                type="button"
                onClick={() => setSelectedGpus(state.gpu_tiers.filter((g) => (g.category || 'GPU') === 'GPU').map((g) => g.id))}
                className="px-2 py-0.5 rounded bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] hover:border-blue-500 cursor-pointer"
              >
                全选 GPU
              </button>
              <button
                type="button"
                onClick={() => setSelectedGpus(state.gpu_tiers.map((g) => g.id))}
                className="px-2 py-0.5 rounded bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] hover:border-blue-500 cursor-pointer"
              >
                全选全部
              </button>
            </div>
          </div>

          {/* High-RAM vs Standard RAM Toggle Bar */}
          <div className="p-2.5 rounded-xl border border-indigo-500/30 bg-indigo-500/8 flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="font-semibold text-indigo-700 dark:text-indigo-300">
              系统内存规格（已选：{highRam ? '高内存 High-RAM' : '标准内存 Standard'}）
            </div>
            <div className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-0.5">
              <button
                type="button"
                onClick={() => setHighRam(true)}
                className={`px-2.5 py-1 rounded-md text-xs font-semibold cursor-pointer ${
                  highRam ? 'bg-indigo-600 text-white shadow-xs' : 'text-[var(--text-secondary)]'
                }`}
              >
                高内存 High-RAM（推荐）
              </button>
              <button
                type="button"
                onClick={() => setHighRam(false)}
                className={`px-2.5 py-1 rounded-md text-xs font-semibold cursor-pointer ${
                  !highRam ? 'bg-slate-700 text-white shadow-xs' : 'text-[var(--text-secondary)]'
                }`}
              >
                标准内存
              </button>
            </div>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
            {state.gpu_tiers.map((g) => {
              const rank = selectedGpus.indexOf(g.id);
              const active = rank !== -1;
              const cat = g.category || 'GPU';
              const effectiveRate = highRam
                ? (g.cu_per_hour_high_ram ?? g.cu_per_hour)
                : (g.cu_per_hour_standard ?? g.cu_per_hour);
              const effectiveRam = highRam ? (g.ram_high_ram || '') : (g.ram_standard || '');
              const isHighRamActive = highRam || Boolean(g.fixed_high_ram);
              return (
                <button
                  key={g.id}
                  type="button"
                  title={g.description}
                  onClick={() => toggleGpu(g.id)}
                  className={`p-2.5 rounded-xl border text-left transition-all cursor-pointer space-y-1 ${
                    active
                      ? 'border-blue-500 bg-blue-500/8 shadow-xs'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className={`text-xs font-bold truncate ${active ? 'text-blue-600 dark:text-blue-400' : ''}`}>{g.label}</span>
                    {active ? (
                      <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-blue-600 text-white font-bold shrink-0">#{rank + 1}</span>
                    ) : (
                      <span className="text-[10px] px-1.5 py-0.5 rounded-md bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-muted)] shrink-0">
                        {g.badge}
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] text-[var(--text-muted)] truncate">
                    {cat === 'CPU' ? `内存 ${effectiveRam || `${g.vram_gb}G`}` : `${cat === 'TPU' ? 'HBM' : '显存'} ${g.vram_gb}G · 内存 ${effectiveRam}`}
                  </div>
                  <div className="flex items-center justify-between gap-1 pt-0.5 border-t border-[var(--border-subtle)]/70">
                    <span className="text-[11px] font-bold text-amber-600 dark:text-amber-400">
                      {effectiveRate.toFixed(2)} 点/小时
                    </span>
                    {isHighRamActive && (
                      <span className="text-[9.5px] px-1.5 py-0.2 rounded bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 font-semibold">
                        高内存
                      </span>
                    )}
                  </div>
                </button>
              );
            })}
          </div>

          {/* Priority #1 Cost & Runway Preview */}
          {(() => {
            const topTier = state.gpu_tiers.find((g) => g.id === selectedGpus[0]);
            if (!topTier) return null;
            const rate = highRam ? (topTier.cu_per_hour_high_ram ?? topTier.cu_per_hour) : (topTier.cu_per_hour_standard ?? topTier.cu_per_hour);
            const selectedCu = state.accounts
              .filter((a) => selectedAccountIds.includes(a.id))
              .reduce((sum, a) => sum + Number(a.cu_balance || 0), 0);
            const estHours = rate > 0 ? (selectedCu / rate).toFixed(1) : '∞';
            return (
              <div className="px-3 py-2 rounded-xl bg-amber-500/10 border border-amber-500/25 text-xs flex flex-wrap items-center justify-between gap-2">
                <span>
                  首选 <strong>#1 {topTier.label}</strong>（{highRam ? '高内存' : '标准内存'} {highRam ? topTier.ram_high_ram : topTier.ram_standard}）：
                  <strong className="text-amber-700 dark:text-amber-300 ml-1">{rate.toFixed(2)} 点/小时</strong>
                </span>
                <span className="text-[var(--text-secondary)]">
                  已选账号共 <strong>{selectedCu.toFixed(1)} 点</strong> ≈ 可连续跑 <strong>{estHours} 小时</strong>
                </span>
              </div>
            );
          })()}

          {/* Priority Reorder Pills */}
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="text-[var(--text-muted)]">顺序：</span>
            {selectedGpus.map((id, idx) => (
              <span
                key={id}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] font-medium"
              >
                <span className="text-blue-600 dark:text-blue-400 font-bold">#{idx + 1}</span>
                <span>{id}</span>
                <button type="button" onClick={() => moveGpu(idx, -1)} className="hover:text-blue-600 cursor-pointer" title="上移">
                  <ArrowUp className="w-3 h-3" />
                </button>
                <button type="button" onClick={() => moveGpu(idx, 1)} className="hover:text-blue-600 cursor-pointer" title="下移">
                  <ArrowDown className="w-3 h-3" />
                </button>
                {selectedGpus.length > 1 && (
                  <button type="button" onClick={() => toggleGpu(id)} className="hover:text-rose-500 cursor-pointer" title="移除">
                    <X className="w-3 h-3" />
                  </button>
                )}
              </span>
            ))}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs">
            <label className="block">
              <span className="text-[var(--text-secondary)]">轮询间隔 (秒)</span>
              <input
                type="number"
                min={1}
                max={300}
                value={pollInterval}
                onChange={(e) => setPollInterval(Number(e.target.value))}
                className="mt-1 w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">最大轮数 (0=持续)</span>
              <input
                type="number"
                min={0}
                max={500}
                value={maxRounds}
                onChange={(e) => setMaxRounds(Number(e.target.value))}
                className="mt-1 w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">并发路数</span>
              <input
                type="number"
                min={1}
                max={8}
                value={concurrency}
                onChange={(e) => setConcurrency(Number(e.target.value))}
                className="mt-1 w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
          </div>

          <div className="grid grid-cols-2 gap-2.5 text-xs">
            <label className="block">
              <span className="text-[var(--text-secondary)]">显卡降级策略</span>
              <select
                value={fallbackMode}
                onChange={(e) => setFallbackMode(e.target.value as 'timeout_downgrade' | 'hold_and_upgrade')}
                className="mt-1 w-full px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              >
                <option value="timeout_downgrade">超时轮次自动降级</option>
                <option value="hold_and_upgrade">交替保底优先 #1</option>
              </select>
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">几轮未中后降级</span>
              <input
                type="number"
                min={1}
                max={30}
                value={downgradeRounds}
                onChange={(e) => setDowngradeRounds(Number(e.target.value))}
                className="mt-1 w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs pt-1">
            <label className="block">
              <span className="text-[var(--text-secondary)]">最低显存拦截 (防降配误收)</span>
              <select
                value={minVramGb}
                onChange={(e) => setMinVramGb(Number(e.target.value))}
                className="mt-1 w-full px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              >
                <option value={0}>不限显存</option>
                <option value={24}>≥ 24 GB (L4+)</option>
                <option value={40}>≥ 40 GB (A100-40G+)</option>
                <option value={80}>≥ 80 GB (A100-80G / H100)</option>
                <option value={96}>≥ 96 GB (Blackwell)</option>
              </select>
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">目标抢卡数量 (1~5 张)</span>
              <input
                type="number"
                min={1}
                max={5}
                value={targetWinCount}
                onChange={(e) => setTargetWinCount(Math.min(5, Math.max(1, Number(e.target.value) || 1)))}
                className="mt-1 w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">抢卡胜出后自动预热 .ipynb</span>
              <select
                value={postWinNotebookId}
                onChange={(e) => setPostWinNotebookId(e.target.value)}
                className="mt-1 w-full px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              >
                <option value="">不自动执行（仅永久保活）</option>
                {(state.notebooks || []).map((nb) => (
                  <option key={nb.id} value={nb.id}>
                    运行：{nb.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </div>

        {/* 02 Account Pool */}
        <div className="space-y-2.5 pt-3 border-t border-[var(--border-subtle)]">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-blue-600 dark:text-blue-400">02 参与算力账号</span>
            <span className="text-[var(--text-muted)]">已选 {selectedAccountIds.length} / {state.accounts.length} 个</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {state.accounts.length === 0 ? (
              <div className="w-full p-3 rounded-xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-surface-2)] text-xs flex items-center justify-between gap-2">
                <span className="text-[var(--text-muted)]">尚未添加真实 Colab 账号，请先前往账号池添加。</span>
                <button
                  type="button"
                  onClick={() => onNavigate('accounts')}
                  className="text-blue-600 dark:text-blue-400 font-semibold hover:underline cursor-pointer shrink-0"
                >
                  去添加账号 →
                </button>
              </div>
            ) : (
              state.accounts.map((acc) => {
                const checked = selectedAccountIds.includes(acc.id);
                return (
                  <button
                    key={acc.id}
                    type="button"
                    onClick={() => toggleAccount(acc.id)}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl text-xs border cursor-pointer ${
                      checked
                        ? 'border-blue-500/50 bg-blue-500/10 text-[var(--text-primary)] font-semibold'
                        : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-[var(--text-muted)]'
                    }`}
                  >
                    <span className={`w-1.5 h-1.5 rounded-full ${checked ? 'bg-emerald-500' : 'bg-slate-400'}`} />
                    <span>{acc.alias}</span>
                    <span className="text-[var(--text-secondary)] font-normal">{acc.cu_balance} 单元</span>
                    <span className="text-[10px] px-1.5 py-0.2 rounded bg-blue-500/10 text-blue-600 dark:text-blue-300">{acc.mode}</span>
                  </button>
                );
              })
            )}
          </div>
        </div>

        {/* 03 Multi-Region & Anti-Risk Controls */}
        <div className="space-y-2.5 pt-3 border-t border-[var(--border-subtle)]">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-blue-600 dark:text-blue-400">03 调度通道与防风控策略</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setSelectedRegions(state.recommended_regions)}
                className="text-blue-600 dark:text-blue-400 hover:underline font-medium cursor-pointer"
              >
                全选数据推荐
              </button>
              <button
                type="button"
                onClick={() => onNavigate('proxies')}
                className="text-[var(--text-secondary)] hover:text-blue-600 cursor-pointer"
              >
                管理订阅 →
              </button>
            </div>
          </div>

          <div className="flex flex-wrap gap-1.5">
            {state.regions.map((reg) => {
              const active = selectedRegions.includes(reg.code);
              return (
                <button
                  key={reg.code}
                  type="button"
                  onClick={() => toggleRegion(reg.code)}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl text-xs border cursor-pointer ${
                    active
                      ? 'border-blue-500 bg-blue-500/10 text-blue-700 dark:text-blue-300 font-semibold'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-[var(--text-secondary)]'
                  }`}
                >
                  <Globe className="w-3 h-3" />
                  <span>{reg.code} {reg.name}</span>
                  <span className="text-[10px] opacity-75">({reg.healthy_nodes}/{reg.total_nodes})</span>
                </button>
              );
            })}
          </div>

          <div className="space-y-2 text-xs pt-1">
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={useProxy} onChange={(e) => setUseProxy(e.target.checked)} className="accent-blue-600" />
              <span>优先使用区域代理池（若代理池为空则自动切换为本机直连抢卡）</span>
            </label>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={stickyGeo} onChange={(e) => setStickyGeo(e.target.checked)} className="accent-blue-600" />
              <span>账号-区域亲和绑定（1 账号对 1 国家，避免同号秒级跨洲风控）</span>
            </label>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={jitterEnabled} onChange={(e) => setJitterEnabled(e.target.checked)} className="accent-blue-600" />
              <span>启用轮询随机抖动 + 异常指数退避保护</span>
            </label>
          </div>

          {/* Win Sound Continuous Alarm Controls */}
          <div className="p-3 rounded-xl border border-emerald-500/30 bg-emerald-500/8 space-y-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="flex items-center gap-2 cursor-pointer font-semibold text-emerald-700 dark:text-emerald-300">
                <input
                  type="checkbox"
                  checked={soundEnabled}
                  onChange={(e) => {
                    unlockAlarmAudio();
                    onToggleSound(e.target.checked);
                  }}
                  className="accent-emerald-600"
                />
                <Volume2 className="w-4 h-4 shrink-0" />
                <span>抢卡成功持续声音提醒（直到我手动查看算力卡才停止）</span>
              </label>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  unlockAlarmAudio();
                  playVictoryChime();
                  onToast('已播放一次抢卡成功提示音');
                }}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-emerald-500/40 bg-[var(--bg-surface)] text-emerald-700 dark:text-emerald-300 font-semibold hover:bg-emerald-500/10 cursor-pointer"
              >
                <Volume2 className="w-3.5 h-3.5" /> 试听提示音
              </button>
              <button
                type="button"
                onClick={onPreviewWinAlarm}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 text-white font-semibold hover:bg-emerald-700 cursor-pointer"
              >
                <BellRing className="w-3.5 h-3.5" /> 演练持续响铃与查看消音
              </button>
            </div>
          </div>
        </div>

        {/* Start / Stop CTA */}
        <div className="pt-2">
          {state.running ? (
            <button
              type="button"
              onClick={handleStop}
              className="w-full py-2.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white font-semibold text-sm inline-flex items-center justify-center gap-2 cursor-pointer"
            >
              <Square className="w-4 h-4 fill-current" />
              停止当前竞速抢卡
            </button>
          ) : (
            <button
              type="button"
              disabled={submitting}
              onClick={handleStart}
              className="w-full py-2.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white font-semibold text-sm inline-flex items-center justify-center gap-2 shadow-sm cursor-pointer disabled:opacity-50"
            >
              <Play className="w-4 h-4 fill-current" />
              {submitting ? '正在派发协程...' : '立即开始多区域并发抢卡'}
            </button>
          )}
        </div>
      </div>

      {/* Right: Real-Time SSE Event Terminal + History + Heatmap */}
      <div className="xl:col-span-7 space-y-5">
        {/* Live SSE Terminal */}
        <div className="rounded-2xl overflow-hidden border border-slate-700/60 bg-[#0f172a] text-slate-100 shadow-lg">
          <div className="px-4 py-3 bg-[#1e293b]/80 border-b border-slate-700/70 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <div className="flex items-center gap-1.5">
                <span className="w-2.5 h-2.5 rounded-full bg-rose-500" />
                <span className="w-2.5 h-2.5 rounded-full bg-amber-400" />
                <span className="w-2.5 h-2.5 rounded-full bg-emerald-500" />
              </div>
              <span className="text-xs font-semibold">并发抢卡实时事件流</span>
              <span
                className={`text-[11px] px-2 py-0.5 rounded-full font-medium ${
                  sseConnected ? 'bg-emerald-500/20 text-emerald-300' : 'bg-rose-500/20 text-rose-300'
                }`}
              >
                ● {sseConnected ? '实时流已连通' : '重连中'}
              </span>
            </div>

            <div className="flex items-center gap-2 text-xs">
              <label className="inline-flex items-center gap-1 cursor-pointer text-slate-300">
                <input type="checkbox" checked={autoScroll} onChange={(e) => setAutoScroll(e.target.checked)} className="accent-blue-500" />
                自动滚屏
              </label>
              <label className="inline-flex items-center gap-1 cursor-pointer text-slate-300">
                <input type="checkbox" checked={groupByRound} onChange={(e) => setGroupByRound(e.target.checked)} className="accent-blue-500" />
                按轮折叠
              </label>
              <button type="button" onClick={copyLogs} className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 inline-flex items-center gap-1 cursor-pointer">
                <Copy className="w-3 h-3" /> 复制
              </button>
              <button type="button" onClick={connectSse} className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 inline-flex items-center gap-1 cursor-pointer">
                <RefreshCw className="w-3 h-3" /> 重连
              </button>
              <button type="button" onClick={() => setLogs([])} className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 inline-flex items-center gap-1 cursor-pointer">
                <Trash2 className="w-3 h-3" /> 清空
              </button>
            </div>
          </div>

          {/* Search & Level Filter Chips */}
          <div className="px-4 py-2.5 border-b border-slate-800 flex flex-wrap items-center gap-2">
            <div className="relative flex-1 min-w-[200px]">
              <Search className="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" />
              <input
                type="search"
                value={searchKw}
                onChange={(e) => setSearchKw(e.target.value)}
                placeholder="过滤日志关键词、账号别名、国家代码或事件类型..."
                className="w-full pl-8 pr-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-xs text-slate-100 placeholder:text-slate-500 outline-none focus:border-blue-500"
              />
            </div>
            <div className="flex items-center gap-1 text-[11px]">
              {(
                [
                  ['all', '全部'],
                  ['success', '仅看胜出'],
                  ['info', '探测进度'],
                  ['proxy', '代理熔断'],
                ] as const
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setLevelFilter(k)}
                  className={`px-2 py-1 rounded-md cursor-pointer ${
                    levelFilter === k ? 'bg-blue-600 text-white font-semibold' : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                  }`}
                >
                  {lbl}
                </button>
              ))}
              <span className="px-2 py-1 rounded-md bg-emerald-500/15 text-emerald-300 font-mono">{filteredLogs.length} 条</span>
            </div>
          </div>

          {/* Terminal Body */}
          <div className="p-4 h-[340px] overflow-y-auto font-mono text-xs space-y-2 term-scroll">
            {filteredLogs.length === 0 ? (
              <div className="text-slate-500 py-10 text-center">暂无符合条件的事件日志，点击左侧「立即开始多区域并发抢卡」或点击下方历史任务回放。</div>
            ) : groupByRound ? (
              groupedRounds.map(([rnd, items]) => (
                <details key={rnd} open className="rounded-lg bg-slate-900/70 border border-slate-800 p-2">
                  <summary className="cursor-pointer text-slate-300 font-semibold select-none">
                    {rnd === 0 ? '系统事件' : `第 ${rnd} 轮探测`}（{items.length} 条）
                  </summary>
                  <div className="mt-2 space-y-1.5 pl-2">
                    {items.map((l, idx) => (
                      <LogRow key={l.id ?? idx} log={l} />
                    ))}
                  </div>
                </details>
              ))
            ) : (
              filteredLogs.map((l, idx) => <LogRow key={l.id ?? idx} log={l} />)
            )}
            <div ref={termEndRef} />
          </div>
        </div>

        {/* Recent Race Tasks */}
        <div className="card p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <History className="w-4 h-4 text-indigo-500" />
              <div>
                <div className="text-sm font-semibold">近期竞速任务</div>
                <div className="text-xs text-[var(--text-muted)]">点击任意卡片可在上方终端回看该任务详细日志</div>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs px-2 py-0.5 rounded-full bg-[var(--bg-surface-2)] border border-[var(--border-subtle)]">
                共 {state.tasks.length} 条
              </span>
              <button
                type="button"
                onClick={handleClearTasks}
                className="text-xs px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] hover:bg-[var(--bg-surface-2)] inline-flex items-center gap-1 cursor-pointer"
              >
                <Trash2 className="w-3 h-3" /> 一键清空
              </button>
            </div>
          </div>

          <div className="space-y-2.5">
            {state.tasks.length === 0 ? (
              <div className="card-muted p-6 text-center text-xs text-[var(--text-muted)]">暂无竞速任务记录</div>
            ) : (
              state.tasks.map((t) => (
                <div
                  key={t.id}
                  onClick={() => handleReplayTask(t.id)}
                  className={`p-3.5 rounded-xl border transition-colors cursor-pointer flex flex-wrap items-center justify-between gap-3 ${
                    viewingTaskId === t.id
                      ? 'border-blue-500 bg-blue-500/5'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)]'
                  }`}
                >
                  <div className="space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-semibold text-sm">{t.title}</span>
                      <span
                        className={`text-[11px] px-2 py-0.5 rounded-full font-semibold ${
                          t.status === 'won'
                            ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                            : t.status === 'running'
                              ? 'bg-blue-500/15 text-blue-700 dark:text-blue-300'
                              : 'bg-slate-500/15 text-slate-600 dark:text-slate-300'
                        }`}
                      >
                        ● {t.status === 'won' ? '抢卡胜出' : t.status === 'running' ? '竞速中' : '已结束'}
                      </span>
                      {t.winner_gpu && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full bg-emerald-500/10 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 font-medium">
                          胜出 {t.winner_gpu} ({t.winner_vram_gb}G · {t.winner_account_alias} · {t.winner_region_code})
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-[var(--text-muted)]">
                      目标 {t.gpu_priorities.join(' → ')} · 已测 {t.current_round} 轮 · 探测 {t.total_probes} 次 · 代理异常 {t.proxy_failures} 次 · {formatTimeShort(t.started_at)}
                    </div>
                  </div>

                  <div className="flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                    {t.winner_runtime_id && (
                      <button
                        type="button"
                        onClick={() => onNavigate('recipes', { runtimeId: t.winner_runtime_id })}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer"
                      >
                        <Wrench className="w-3.5 h-3.5" /> 一键搭模型
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={state.running}
                      onClick={handleStart}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-xs hover:bg-[var(--bg-surface-2)] cursor-pointer disabled:opacity-50"
                    >
                      <RotateCcw className="w-3 h-3" /> 重试
                    </button>
                    <button
                      type="button"
                      disabled={t.status === 'running'}
                      onClick={() => handleDeleteTask(t.id)}
                      title="删除竞速任务记录"
                      aria-label="删除竞速任务记录"
                      className="p-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:text-rose-600 cursor-pointer disabled:opacity-40"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>

        {/* Region Hit-Rate Heatmap */}
        <div className="card p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Flame className="w-4 h-4 text-amber-500" />
              <div className="text-sm font-semibold">区域历史出卡率热力图（驱动「全选数据推荐」）</div>
            </div>
            <span className="text-xs text-[var(--text-muted)]">Top 推荐：{state.recommended_regions.join(' / ')}</span>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
            {state.heatmap.map((h) => (
              <div key={h.region_code} className="card-muted p-3 space-y-1.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold">
                    {h.region_code} {h.region_name}
                  </span>
                  <span
                    className={`font-bold ${
                      h.hit_rate_pct >= 35 ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-600 dark:text-amber-400'
                    }`}
                  >
                    {h.hit_rate_pct}%
                  </span>
                </div>
                <div className="h-1.5 rounded-full bg-[var(--bg-surface)] overflow-hidden">
                  <div className="h-full rounded-full bg-gradient-to-r from-blue-500 to-emerald-500" style={{ width: `${Math.min(100, h.hit_rate_pct)}%` }} />
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">
                  命中 {h.hits} / 探测 {h.attempts}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};

const LogRow: React.FC<{ log: RaceLogItem }> = ({ log }) => {
  const dotColor =
    log.level === 'success'
      ? 'bg-emerald-400'
      : log.level === 'error'
        ? 'bg-rose-400'
        : log.level === 'warn'
          ? 'bg-amber-400'
          : 'bg-sky-400';
  const textColor =
    log.level === 'success'
      ? 'text-emerald-300 font-semibold'
      : log.level === 'error'
        ? 'text-rose-300'
        : log.level === 'warn'
          ? 'text-amber-200'
          : 'text-slate-200';

  return (
    <div className="flex items-start gap-2 leading-relaxed">
      <span className={`w-1.5 h-1.5 rounded-full mt-1.5 shrink-0 ${dotColor}`} />
      <span className="text-slate-500 shrink-0">[{log.ts}]</span>
      {log.country_code && (
        <span className="px-1.5 py-0.2 rounded bg-slate-800 border border-slate-700 text-[10px] text-sky-300 shrink-0">
          {log.country_code} {log.country_name}
        </span>
      )}
      <span className={textColor}>{log.message}</span>
    </div>
  );
};
