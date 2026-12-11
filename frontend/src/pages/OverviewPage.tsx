import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Bot,
  Calculator,
  Check,
  CheckCircle2,
  Copy,
  Cpu,
  DatabaseBackup,
  ExternalLink,
  Flame,
  HardDrive,
  Link2,
  MessageSquare,
  Power,
  Radar,
  RefreshCw,
  Repeat,
  ShieldCheck,
  Sparkles,
  Terminal,
  Unlink,
  Video,
  Wrench,
  Zap,
} from 'lucide-react';
import { apiFetch, formatTimeShort } from '../api';
import { Modal } from '../components/Modal';
import type { OverviewData, PageKey } from '../types';

interface OverviewPageProps {
  data: OverviewData | null;
  chartRange: '24h' | '7d' | '30d';
  onChangeRange: (r: '24h' | '7d' | '30d') => void;
  onRefresh: () => void;
  onNavigate: (
    p: PageKey,
    extra?: { runtimeId?: string; accountId?: string; gpuTier?: string; gatewayTab?: 'chat' | 'video'; modelName?: string }
  ) => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
  securityModalOpen: boolean;
  onSetSecurityModalOpen: (v: boolean) => void;
}

export const OverviewPage: React.FC<OverviewPageProps> = ({
  data,
  chartRange,
  onChangeRange,
  onRefresh,
  onNavigate,
  onToast,
  securityModalOpen,
  onSetSecurityModalOpen,
}) => {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const chartBoxRef = useRef<HTMLDivElement | null>(null);
  const [chartWidth, setChartWidth] = useState<number>(640);

  const hasData = Boolean(data);

  useEffect(() => {
    if (!hasData) return;
    const el = chartBoxRef.current;
    if (!el) return;
    const syncWidth = () => {
      const nextW = Math.max(320, Math.round(el.getBoundingClientRect().width || el.clientWidth || 640));
      setChartWidth(nextW);
    };
    syncWidth();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(syncWidth);
    ro.observe(el);
    return () => ro.disconnect();
  }, [hasData]);
  const [convertOpen, setConvertOpen] = useState(false);
  const [backupOpen, setBackupOpen] = useState(false);
  const [scanOpen, setScanOpen] = useState(false);
  const [scanResult, setScanResult] = useState<{ orphan_count: number; scanned_at: string; auto_cleaned: string[] } | null>(null);
  const [scanning, setScanning] = useState(false);

  // CU converter state
  const [cuAmount, setCuAmount] = useState(500);
  const [usdPer100, setUsdPer100] = useState(9.99);
  const [cnyRate, setCnyRate] = useState(7.25);
  const [convRes, setConvRes] = useState<{
    usd: number;
    cny: number;
    cny_per_cu: number;
    hours_by_gpu: Array<{ gpu_tier: string; label: string; cu_per_hour: number; hours: number }>;
  } | null>(null);

  // Backup state
  const [backups, setBackups] = useState<Array<{ filename: string; size_bytes: number; created_at: string; note: string }>>([]);
  const [backupNote, setBackupNote] = useState('常规加密快照');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [syncingCloud, setSyncingCloud] = useState(false);
  const [copiedPrompt, setCopiedPrompt] = useState(false);
  const [promptExpanded, setPromptExpanded] = useState(false);

  if (!data) {
    return <div className="p-8 text-center text-sm text-[var(--text-muted)]">正在加载魔鬼colab辅助算力总览...</div>;
  }

  const { kpis, chart, online_models, online_runtimes, security, ai_bridge } = data;
  const vramRatio = kpis.vram_cap_total_gb > 0 ? Math.min(100, (kpis.vram_used_total_gb / kpis.vram_cap_total_gb) * 100) : 0;

  const copyAiText = async (text: string, label: string, markPrompt = false) => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
    }
    if (markPrompt) {
      setCopiedPrompt(true);
      window.setTimeout(() => setCopiedPrompt(false), 2200);
    }
    onToast(`已复制${label}，直接粘贴发给任意 AI 即可操控本工具`);
  };

  const openConverter = async () => {
    setConvertOpen(true);
    try {
      const r = await apiFetch<typeof convRes>('/api/tools/cu-convert', {
        method: 'POST',
        body: JSON.stringify({ cu_amount: cuAmount, usd_per_100_cu: usdPer100, cny_rate: cnyRate }),
      });
      setConvRes(r);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const runConvert = async () => {
    try {
      const r = await apiFetch<typeof convRes>('/api/tools/cu-convert', {
        method: 'POST',
        body: JSON.stringify({ cu_amount: cuAmount, usd_per_100_cu: usdPer100, cny_rate: cnyRate }),
      });
      setConvRes(r);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const openBackups = async () => {
    setBackupOpen(true);
    try {
      const r = await apiFetch<{ backups: typeof backups }>('/api/backups');
      setBackups(r.backups);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleCreateBackup = async () => {
    try {
      await apiFetch('/api/backups', { method: 'POST', body: JSON.stringify({ note: backupNote }) });
      onToast('已创建 AES-256-GCM 加密备份快照');
      await openBackups();
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleRestoreBackup = async (filename: string) => {
    if (!window.confirm(`确认从加密快照「${filename}」恢复配置与账本？`)) return;
    try {
      await apiFetch('/api/backups/restore', { method: 'POST', body: JSON.stringify({ filename }) });
      onToast('加密快照恢复成功');
      setBackupOpen(false);
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleScanOrphans = async (autoClean = false) => {
    setScanning(true);
    setScanOpen(true);
    try {
      const r = await apiFetch<{ orphan_count: number; scanned_at: string; auto_cleaned: string[] }>('/api/runtimes/scan-orphans', {
        method: 'POST',
        body: JSON.stringify({ auto_clean: autoClean }),
      });
      setScanResult(r);
      onToast(r.orphan_count === 0 ? '巡检完成：未发现未托管游离计费实例' : `发现 ${r.orphan_count} 个游离实例`);
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setScanning(false);
    }
  };

  const handleAckLogins = async () => {
    try {
      await apiFetch('/api/security/acknowledge-logins', { method: 'POST' });
      onToast('已确认异常登录告警，安全体检评分已实时更新');
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleStopRuntime = async (rtId: string, label: string) => {
    if (!window.confirm(`确认立即释放显卡「${label}」并停止其上运行的模型以止损？`)) return;
    setBusyId(rtId);
    try {
      await apiFetch(`/api/runtimes/${rtId}/stop`, { method: 'POST' });
      onToast(`已释放显卡实例 ${label}`);
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setBusyId(null);
    }
  };

  const handleSyncCloudRuntimes = async () => {
    setSyncingCloud(true);
    try {
      const res = await apiFetch<{
        restored_total: number;
        calibrated_total: number;
        accounts_checked: number;
      }>('/api/runtimes/sync-cloud', { method: 'POST' });
      onToast(
        `云端同步完成（巡检 ${res.accounts_checked} 个账号）：恢复/刷新 ${res.restored_total} 张实例，实测校准费率 ${res.calibrated_total} 项`
      );
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setSyncingCloud(false);
    }
  };

  const handleToggleForward = async (rtId: string, activePort?: number) => {
    setBusyId(rtId);
    try {
      if (activePort && activePort > 0) {
        await apiFetch(`/api/runtimes/${rtId}/forward`, { method: 'DELETE' });
        onToast(`已断开本地端口 127.0.0.1:${activePort} 直通`);
      } else {
        const res = await apiFetch<{ local_url: string; local_port: number }>(`/api/runtimes/${rtId}/forward`, {
          method: 'POST',
          body: JSON.stringify({ local_port: 8188, remote_port: 8188 }),
        });
        onToast(`已开启纯本地端口直通：${res.local_url}（仅限本机 127.0.0.1 访问）`);
        window.open(res.local_url, '_blank', 'noopener,noreferrer');
      }
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setBusyId(null);
    }
  };

  const handleRelayRuntime = async (rtId: string) => {
    setBusyId(rtId);
    try {
      const res = await apiFetch<{ new_account_alias: string; new_region: string; migrated_models: number }>(
        `/api/runtimes/${rtId}/relay`,
        { method: 'POST', body: JSON.stringify({}) }
      );
      onToast(`无感热迁移完成！已切至账号 ${res.new_account_alias}（${res.new_region}），迁移 ${res.migrated_models} 个模型`);
      onRefresh();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setBusyId(null);
    }
  };

  const copyEndpoint = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      onToast(`已复制 API 地址：${url}`);
    } catch {
      onToast(`API 地址：${url}`);
    }
  };

  // Build responsive SVG coordinates using real container width (zero letterboxing or axis mismatch)
  const maxVal = Math.max(10, chart.peak_cu * 1.15);
  const w = chartWidth;
  const h = 196;
  const padLeft = 36;
  const padRight = 16;
  const padTop = 14;
  const padBottom = 26;
  const plotW = Math.max(100, w - padLeft - padRight);
  const plotH = h - padTop - padBottom;
  const pts = chart.series.map((s, idx) => {
    const x = padLeft + (idx / Math.max(1, chart.series.length - 1)) * plotW;
    const y = padTop + plotH - (s.cu / maxVal) * plotH;
    return { x, y, item: s };
  });
  const linePath = pts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ');
  const areaPath = pts.length
    ? `${linePath} L ${pts[pts.length - 1].x.toFixed(1)} ${(padTop + plotH).toFixed(1)} L ${pts[0].x.toFixed(1)} ${(padTop + plotH).toFixed(1)} Z`
    : '';
  const activePoint = hoverIdx !== null && pts[hoverIdx] ? pts[hoverIdx] : pts[pts.length - 1];
  const tickIndices = Array.from(new Set([0, Math.floor(pts.length / 4), Math.floor(pts.length / 2), Math.floor((pts.length * 3) / 4), Math.max(0, pts.length - 1)])).filter((i) => pts[i]);

  return (
    <div className="space-y-5">
      {/* Top Quick Status & Action Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => onSetSecurityModalOpen(true)}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-semibold border cursor-pointer ${
              security.score >= 90
                ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                : 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300'
            }`}
          >
            <ShieldCheck className="w-3.5 h-3.5" />
            安全体检 · {security.score} 分
          </button>

          <button
            type="button"
            onClick={openConverter}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium border border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300 hover:bg-amber-500/15 cursor-pointer"
          >
            <Calculator className="w-3.5 h-3.5" />
            算力换算
          </button>

          <button
            type="button"
            onClick={openBackups}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium border border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300 hover:bg-blue-500/15 cursor-pointer"
          >
            <DatabaseBackup className="w-3.5 h-3.5" />
            备份恢复
          </button>

          {ai_bridge && (
            <button
              type="button"
              onClick={() => copyAiText(ai_bridge.ai_prompt, ' AI 调用提示词', true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-semibold border border-violet-500/35 bg-violet-500/10 text-violet-700 dark:text-violet-300 hover:bg-violet-500/18 cursor-pointer"
            >
              {copiedPrompt ? <Check className="w-3.5 h-3.5 text-emerald-500" /> : <Sparkles className="w-3.5 h-3.5" />}
              {copiedPrompt ? '已复制 AI 提示词' : '一键复制 AI 提示词'}
            </button>
          )}

          {security.unack_failed_logins > 0 && (
            <button
              type="button"
              onClick={() => onSetSecurityModalOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-semibold border border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-300 hover:bg-rose-500/15 cursor-pointer"
            >
              <AlertTriangle className="w-3.5 h-3.5" />
              {security.unack_failed_logins} 次失败登录（已联动扣分）
            </button>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            刷新
          </button>
          <button
            type="button"
            onClick={() => handleScanOrphans(false)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] cursor-pointer"
          >
            <Radar className="w-3.5 h-3.5 text-indigo-500" />
            扫游离
          </button>
          <button
            type="button"
            onClick={() => onNavigate('race')}
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 shadow-sm cursor-pointer"
          >
            <Zap className="w-3.5 h-3.5" />
            开始抢卡
          </button>
        </div>
      </div>

      {/* AI Quick-Copy Prompt Banner (Send to any AI to control 魔鬼colab辅助 immediately) */}
      {ai_bridge && (
        <div className="card p-4 border-violet-500/25 bg-gradient-to-r from-blue-500/5 via-violet-500/5 to-transparent space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 min-w-0">
              <div className="w-9 h-9 rounded-xl bg-violet-500/15 text-violet-600 dark:text-violet-300 flex items-center justify-center shrink-0">
                <Bot className="w-5 h-5" />
              </div>
              <div className="min-w-0">
                <div className="text-sm font-semibold flex items-center gap-2 flex-wrap">
                  <span>AI 助手一键接管提示词</span>
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-violet-500/15 text-violet-700 dark:text-violet-300 font-semibold">
                    自动附带当前账号与 .ipynb 清单
                  </span>
                </div>
                <div className="text-xs text-[var(--text-muted)] mt-0.5">
                  直接复制发给任意 AI（Antigravity / Cursor / Claude / Codex），AI 立刻掌握 CLI、MCP 与全部功能调用方法
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 text-xs shrink-0">
              <button
                type="button"
                onClick={() => copyAiText(ai_bridge.ai_prompt, ' AI 调用提示词', true)}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-violet-600 hover:bg-violet-700 text-white font-semibold shadow-xs cursor-pointer whitespace-nowrap"
              >
                {copiedPrompt ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                {copiedPrompt ? '已复制到剪贴板' : '一键复制发给 AI'}
              </button>
              <button
                type="button"
                onClick={() => copyAiText(ai_bridge.mcp_config_json, ' MCP 配置 JSON')}
                className="inline-flex items-center gap-1 px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] font-medium cursor-pointer whitespace-nowrap"
              >
                <Copy className="w-3.5 h-3.5" /> 复制 MCP 配置
              </button>
              <button
                type="button"
                onClick={() => setPromptExpanded((v) => !v)}
                className="px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] font-medium cursor-pointer whitespace-nowrap"
              >
                {promptExpanded ? '收起预览' : '预览提示词'}
              </button>
              <a
                href="/llms.txt"
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 px-2.5 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] font-medium no-underline text-[var(--text-secondary)] whitespace-nowrap"
              >
                <ExternalLink className="w-3.5 h-3.5" /> /llms.txt
              </a>
            </div>
          </div>

          {promptExpanded && (
            <pre className="m-0 p-3.5 rounded-xl bg-[var(--bg-surface)] border border-[var(--border-subtle)] font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap text-[var(--text-secondary)] max-h-[260px] overflow-y-auto">
              {ai_bridge.ai_prompt}
            </pre>
          )}
        </div>
      )}

      {/* 4 KPI Cards */}
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
        <div className="card p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span>全池剩余计算单元</span>
            <span className="p-1.5 rounded-lg bg-sky-500/10 text-sky-600 dark:text-sky-400">
              <HardDrive className="w-4 h-4" />
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-1.5">
            <span className="text-3xl font-bold tracking-tight">{kpis.total_cu.toFixed(1)}</span>
            <span className="text-xs text-[var(--text-secondary)]">计算单元</span>
          </div>
          <div className="mt-2 text-xs text-[var(--text-muted)] space-y-0.5">
            <div>
              可调度 {kpis.schedulable_cu.toFixed(1)} 单元 · 托管 {kpis.account_count} 个账号
            </div>
            {(kpis.expiring_soon_cu ?? 0) > 0 && (
              <div className="text-amber-600 dark:text-amber-400 font-medium">
                14 天内临期：{Number(kpis.expiring_soon_cu).toFixed(1)} CU（{kpis.expiring_accounts_count || 0} 个账号）
              </div>
            )}
          </div>
        </div>

        <div className="card p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span>实时燃烧速率</span>
            <span className="p-1.5 rounded-lg bg-amber-500/10 text-amber-600 dark:text-amber-400">
              <Flame className="w-4 h-4" />
            </span>
          </div>
          <div className="mt-2 flex items-center justify-between gap-2">
            <div className="flex items-baseline gap-1.5">
              <span className="text-3xl font-bold tracking-tight">{kpis.burn_rate_per_hour.toFixed(2)}</span>
              <span className="text-xs text-[var(--text-secondary)]">单元/时</span>
            </div>
            <span className="text-[11px] px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-700 dark:text-amber-300 font-medium">
              {kpis.billing_gpu_count} 卡计费
            </span>
          </div>
          <div className="mt-2 text-xs text-[var(--text-muted)] flex flex-col gap-0.5">
            <span>全池理论续航 {kpis.theoretical_runway_hours}h · 官方费率自动对账</span>
            {kpis.billing_gpu_count > 0 && (
              <span className="text-amber-600 dark:text-amber-400 font-medium">
                最短木桶续航：{kpis.min_barrel_ttl_hours}h（{kpis.min_barrel_account}）
              </span>
            )}
          </div>
        </div>

        <div className="card p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span>今日已耗算力</span>
            <span className="p-1.5 rounded-lg bg-violet-500/10 text-violet-600 dark:text-violet-400">
              <Activity className="w-4 h-4" />
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-1.5">
            <span className="text-3xl font-bold tracking-tight">{kpis.today_cu.toFixed(2)}</span>
            <span className="text-xs text-[var(--text-secondary)]">计算单元</span>
          </div>
          <div className="mt-2 text-xs text-[var(--text-muted)]">
            近 30 天累计 {kpis.month_cu.toFixed(2)} 计算单元
          </div>
        </div>

        <div className="card p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span>在线显卡与运行模型</span>
            <span className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
              <CheckCircle2 className="w-4 h-4" />
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-1.5">
            <span className="text-3xl font-bold tracking-tight">{kpis.online_gpu_count}</span>
            <span className="text-xs text-[var(--text-secondary)]">台在线 · 运行模型 {kpis.online_model_count} 个</span>
          </div>
          <div className="mt-2 space-y-1">
            <div className="flex items-center justify-between text-[11px] text-[var(--text-muted)]">
              <span>总显存水位</span>
              <span className="font-semibold text-[var(--text-primary)]">
                {kpis.vram_used_total_gb} / {kpis.vram_cap_total_gb} GB
              </span>
            </div>
            <div className="h-1.5 rounded-full bg-[var(--bg-surface-2)] overflow-hidden">
              <div
                className={`h-full rounded-full transition-all ${vramRatio >= 88 ? 'bg-rose-500' : 'bg-blue-600'}`}
                style={{ width: `${vramRatio}%` }}
              />
            </div>
          </div>
        </div>
      </div>

      {/* Prominent Home Section: Acquired / Won GPU Cards — Click to Use Directly! */}
      <div className="card p-5 border-emerald-500/30">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-xl bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 flex items-center justify-center shrink-0">
              <Cpu className="w-4 h-4" />
            </div>
            <div>
              <div className="text-[15px] font-bold flex items-center gap-2 flex-wrap">
                <span>已抢到的算力卡 · 点击直接使用</span>
                <span className="text-xs px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-semibold">
                  {online_runtimes.length} 张在线保活中
                </span>
              </div>
              <div className="text-xs text-[var(--text-muted)] mt-0.5">
                {online_runtimes.length > 0
                  ? `合计消耗 ${kpis.burn_rate_per_hour.toFixed(2)} CU/时 · 最短木桶续航 ${kpis.min_barrel_ttl_hours}h · 永久保活直到你手动停机`
                  : '抢到任意算力卡后将第一时间固定显示在这里，方便一键跑 .ipynb 剧本、进工作台或搭模型'}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-2.5 flex-wrap">
            <button
              type="button"
              disabled={syncingCloud}
              onClick={handleSyncCloudRuntimes}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 text-xs font-semibold hover:bg-emerald-500/20 cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${syncingCloud ? 'animate-spin' : ''}`} />
              {syncingCloud ? '同步云端中...' : '同步云端算力卡'}
            </button>
            <button
              type="button"
              onClick={() => onNavigate('race')}
              className="text-xs font-semibold text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
            >
              去抢更多算力卡 →
            </button>
          </div>
        </div>

        {online_runtimes.length === 0 ? (
          <div className="card-muted p-6 flex flex-wrap items-center justify-between gap-3">
            <div className="text-xs text-[var(--text-secondary)]">
              当前尚未抢到在线算力卡。前往「多区域抢卡」勾选你想抢的 GPU / TPU 档位，抢到后将持续声音提醒并固定显示在此处。
            </div>
            <button
              type="button"
              onClick={() => onNavigate('race')}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold cursor-pointer shrink-0"
            >
              <Zap className="w-3.5 h-3.5" /> 选择算力卡开始抢卡
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
            {online_runtimes.map((rt) => (
              <div key={rt.id} className="card-muted p-4 space-y-3 border border-emerald-500/25">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-bold text-[15px] text-emerald-700 dark:text-emerald-300">
                        {rt.gpu_tier}
                      </span>
                      <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/15 text-blue-700 dark:text-blue-300 font-semibold">
                        账号 {rt.account_alias}
                      </span>
                      <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-semibold">
                        <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                        {rt.source_label} · 持续保活
                      </span>
                      {rt.has_real_proxy && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 font-semibold">
                          云端实机
                        </span>
                      )}
                      {rt.live_rate_calibrated === 1 && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 font-semibold">
                          实测费率
                        </span>
                      )}
                      {rt.oom_risk && (
                        <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-600 dark:text-rose-300 font-semibold">
                          <AlertTriangle className="w-3 h-3" /> OOM 风险
                        </span>
                      )}
                      {rt.session_expiring_soon && (
                        <span className="text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 font-semibold">
                          临近 24h 上限
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-[var(--text-secondary)] mt-1">
                      {rt.region_code} {rt.region_name} · {rt.cu_per_hour} 单元/时 · 已运行 {rt.uptime_hours}h / 24h · 账号剩 {rt.account_cu_balance} CU (≈{rt.account_ttl_hours}h)
                    </div>
                  </div>
                </div>

                {/* Direct 1-Click Use Action Strip */}
                <div className="flex items-center gap-2 flex-wrap">
                  <button
                    type="button"
                    onClick={() =>
                      onNavigate('notebooks', {
                        runtimeId: rt.id,
                        accountId: rt.account_id,
                        gpuTier: rt.gpu_tier,
                      })
                    }
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold bg-blue-600 hover:bg-blue-700 text-white shadow-xs cursor-pointer"
                  >
                    <BookOpen className="w-3.5 h-3.5" /> 直接跑 .ipynb 剧本
                  </button>
                  <button
                    type="button"
                    onClick={() => onNavigate('workbench', { runtimeId: rt.id })}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl text-xs font-semibold border border-blue-500/35 bg-blue-500/10 text-blue-700 dark:text-blue-300 hover:bg-blue-500/20 cursor-pointer"
                  >
                    <Terminal className="w-3.5 h-3.5" /> 打开工作台
                  </button>
                  <button
                    type="button"
                    onClick={() => onNavigate('recipes', { runtimeId: rt.id })}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl text-xs font-medium border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] cursor-pointer"
                  >
                    <Wrench className="w-3.5 h-3.5" /> 一键搭模型
                  </button>
                  <button
                    type="button"
                    disabled={busyId === rt.id}
                    onClick={() => handleToggleForward(rt.id, rt.local_forward_port)}
                    title="纯本地 127.0.0.1 端口转发直连 Colab WebUI（绝不暴露公网）"
                    className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl text-xs font-semibold border cursor-pointer disabled:opacity-50 ${
                      rt.local_forward_port
                        ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/25'
                        : 'border-teal-500/35 bg-teal-500/10 text-teal-700 dark:text-teal-300 hover:bg-teal-500/20'
                    }`}
                  >
                    {rt.local_forward_port ? (
                      <>
                        <Unlink className="w-3.5 h-3.5" /> 断开 :{rt.local_forward_port}
                      </>
                    ) : (
                      <>
                        <Link2 className="w-3.5 h-3.5" /> 本地直通 (:8188)
                      </>
                    )}
                  </button>
                  <button
                    type="button"
                    disabled={busyId === rt.id}
                    onClick={() => handleRelayRuntime(rt.id)}
                    title="无感热迁移续命：抢新卡无缝切流并释放旧卡"
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl text-xs font-medium border border-indigo-500/30 bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-500/20 cursor-pointer disabled:opacity-50"
                  >
                    <Repeat className="w-3.5 h-3.5" /> 续命
                  </button>
                  <button
                    type="button"
                    disabled={busyId === rt.id}
                    onClick={() => handleStopRuntime(rt.id, `${rt.gpu_tier} (${rt.account_alias})`)}
                    title="手动停机释放（非手动绝不自动关闭）"
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl text-xs font-semibold border border-rose-500/30 bg-rose-500/10 text-rose-600 dark:text-rose-300 hover:bg-rose-500/20 cursor-pointer disabled:opacity-50 ml-auto"
                  >
                    <Power className="w-3.5 h-3.5" /> 手动停机
                  </button>
                </div>

                {/* VRAM & Load & Keepalive Bar */}
                <div className="flex flex-wrap items-center gap-3 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl px-3 py-2 text-xs">
                  <span className={`font-semibold ${rt.oom_risk ? 'text-rose-600 dark:text-rose-400' : 'text-blue-600 dark:text-blue-400'}`}>
                    显存 {rt.vram_pct}%
                  </span>
                  <div className="flex-1 min-w-[90px] h-2 rounded-full bg-[var(--bg-surface-2)] overflow-hidden">
                    <div
                      className={`h-full rounded-full ${rt.oom_risk ? 'bg-rose-500' : 'bg-blue-600'}`}
                      style={{ width: `${Math.min(100, rt.vram_pct)}%` }}
                    />
                  </div>
                  <span className="font-mono text-[11px] text-[var(--text-secondary)]">
                    {rt.vram_used_gb} / {rt.vram_total_gb} GB
                  </span>
                  <span className="text-[var(--text-secondary)]">
                    负载 <strong className="text-[var(--text-primary)]">{rt.gpu_util_pct}%</strong>
                  </span>
                  <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                    保活 #{rt.keepalive_count} · {rt.heartbeat_age_sec}s前
                  </span>
                </div>

                {rt.models.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="text-[var(--text-muted)]">托管模型：</span>
                    {rt.models.map((m) => (
                      <span
                        key={m.id}
                        className="px-2 py-0.5 rounded-md bg-[var(--bg-surface)] border border-[var(--border-subtle)] font-medium"
                      >
                        {m.model_name} ({m.vram_allocated_gb}G)
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Middle Row: Consumption Chart + Online Models */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="card p-5 lg:col-span-7 flex flex-col justify-between">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <div className="text-[15px] font-semibold">每日 / 分时算力消耗</div>
              <div className="text-xs text-[var(--text-muted)] mt-0.5">
                按 UTC 自然日自动对账真实实扣，悬停查看逐日分钟数、账号拆解与折合人民币成本
              </div>
            </div>
            <div className="flex items-center gap-2">
              <div className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-0.5 text-xs">
                {(['24h', '7d', '30d'] as const).map((r) => (
                  <button
                    key={r}
                    type="button"
                    onClick={() => onChangeRange(r)}
                    className={`px-2 py-0.5 rounded-md cursor-pointer ${
                      chartRange === r ? 'bg-[var(--bg-surface)] text-[var(--accent)] font-semibold shadow-xs' : 'text-[var(--text-secondary)]'
                    }`}
                  >
                    {r === '24h' ? '24小时' : r === '7d' ? '7天' : '30天'}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => onNavigate('ledger')}
                className="text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-0.5 cursor-pointer"
              >
                完整账本 <ArrowRight className="w-3 h-3" />
              </button>
            </div>
          </div>

          <div className="mt-3 flex items-center justify-between text-xs text-[var(--text-secondary)] bg-[var(--bg-surface-2)] px-3 py-2 rounded-xl">
            {activePoint ? (
              <>
                <span>
                  时段 <strong>{activePoint.item.label}</strong>：消耗 <strong>{activePoint.item.cu} CU</strong>（约{' '}
                  <strong>¥{activePoint.item.cost_cny}</strong> · {activePoint.item.minutes} 分钟）
                </span>
                <span className="text-[var(--text-muted)]">峰值 {chart.peak_cu} CU</span>
              </>
            ) : (
              <span>暂无消耗记录</span>
            )}
          </div>

          <div ref={chartBoxRef} className="mt-3 relative w-full" onMouseLeave={() => setHoverIdx(null)}>
            <svg viewBox={`0 0 ${w} ${h}`} width="100%" height={h} className="block overflow-visible">
              <defs>
                <linearGradient id="cuArea" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#3b82f6" stopOpacity="0.32" />
                  <stop offset="100%" stopColor="#3b82f6" stopOpacity="0.02" />
                </linearGradient>
              </defs>
              {[0, 0.25, 0.5, 0.75, 1].map((t) => {
                const y = padTop + plotH - t * plotH;
                return (
                  <g key={t}>
                    <line x1={padLeft} y1={y} x2={w - padRight} y2={y} stroke="currentColor" strokeOpacity="0.09" strokeDasharray="3 3" />
                    <text x={padLeft - 6} y={y + 3.5} textAnchor="end" fontSize="10" fill="currentColor" opacity="0.5">
                      {Math.round(maxVal * t)}
                    </text>
                  </g>
                );
              })}
              {areaPath && <path d={areaPath} fill="url(#cuArea)" />}
              {linePath && <path d={linePath} fill="none" stroke="#2563eb" strokeWidth="2.4" strokeLinejoin="round" />}
              {pts.map((p, idx) => (
                <g key={p.item.label} onMouseEnter={() => setHoverIdx(idx)} className="cursor-pointer">
                  <rect x={p.x - Math.max(8, plotW / Math.max(2, pts.length) / 2)} y={padTop} width={Math.max(16, plotW / Math.max(2, pts.length))} height={plotH} fill="transparent" />
                  {(p.item.cu > 0 || hoverIdx === idx) && (
                    <circle cx={p.x} cy={p.y} r={hoverIdx === idx ? 4.5 : 3} fill="#2563eb" stroke="#ffffff" strokeWidth="1.5" />
                  )}
                </g>
              ))}
              {tickIndices.map((idx, pos) => {
                const p = pts[idx];
                const anchor = pos === 0 ? 'start' : pos === tickIndices.length - 1 ? 'end' : 'middle';
                return (
                  <text key={idx} x={p.x} y={h - 6} textAnchor={anchor} fontSize="11" fill="currentColor" opacity="0.55">
                    {p.item.label}
                  </text>
                );
              })}
            </svg>
          </div>
        </div>

        {/* Online Models Quick Panel */}
        <div className="card p-5 lg:col-span-5 flex flex-col">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-[15px] font-semibold">在线模型速览</div>
              <div className="text-xs text-[var(--text-muted)] mt-0.5">
                运行中 {online_models.length} 个 · 累计部署 {kpis.total_deploys} 次
              </div>
            </div>
            <button
              type="button"
              onClick={() => onNavigate('models')}
              className="text-xs font-medium text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-0.5 cursor-pointer"
            >
              管理模型 <ArrowRight className="w-3 h-3" />
            </button>
          </div>

          <div className="mt-4 space-y-3 flex-1">
            {online_models.length === 0 ? (
              <div className="card-muted p-6 text-center text-xs text-[var(--text-muted)]">
                暂无运行中的模型，前往「模型配方广场」一键部署
              </div>
            ) : (
              online_models.map((m) => (
                <div key={m.id} className="card-muted p-3.5 space-y-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="w-2 h-2 rounded-full bg-emerald-500 shrink-0" />
                        <span className="text-sm font-semibold truncate">{m.model_name}</span>
                      </div>
                      <div className="text-xs text-[var(--text-secondary)] mt-0.5">
                        {m.gpu_tier} ({m.account_alias}) · {m.engine} · {formatTimeShort(m.deployed_at)}
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => copyEndpoint(m.endpoint_url)}
                        title="复制 API 端点"
                        className="p-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] cursor-pointer"
                      >
                        <Copy className="w-3.5 h-3.5 text-[var(--text-secondary)]" />
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          onNavigate('gateway', {
                            gatewayTab: m.category === 'video' ? 'video' : 'chat',
                            modelName: m.model_name,
                          })
                        }
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 cursor-pointer"
                      >
                        {m.category === 'video' ? <Video className="w-3.5 h-3.5" /> : <MessageSquare className="w-3.5 h-3.5" />}
                        {m.category === 'video' ? '生视频' : '试聊'}
                      </button>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--text-muted)] pt-1 border-t border-[var(--border-subtle)]">
                    <span>吞吐 <strong className="text-[var(--text-primary)]">{m.tokens_per_sec} tok/s</strong></span>
                    <span>延迟 <strong className="text-[var(--text-primary)]">{m.latency_ms}ms</strong></span>
                    <span>并发 <strong className="text-[var(--text-primary)]">{m.active_concurrency}</strong></span>
                    <span>显存 <strong className="text-[var(--text-primary)]">{m.vram_allocated_gb} GB</strong></span>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>

      {/* Security Health Modal */}
      <Modal open={securityModalOpen} title={`安全体检中心 · 当前评分 ${security.score} / 100`} onClose={() => onSetSecurityModalOpen(false)}>
        <div className="space-y-4">
          <div className="space-y-2">
            {security.checks.map((c) => (
              <div key={c.id} className="card-muted p-3 flex items-start justify-between gap-3">
                <div>
                  <div className="text-sm font-semibold flex items-center gap-2">
                    <span>{c.title}</span>
                    {c.deduction > 0 && (
                      <span className="text-[11px] px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-600 dark:text-rose-300">
                        -{c.deduction} 分
                      </span>
                    )}
                  </div>
                  <div className="text-xs text-[var(--text-secondary)] mt-0.5">{c.recommendation}</div>
                </div>
                {c.action === 'acknowledge_logins' && (
                  <button
                    type="button"
                    onClick={handleAckLogins}
                    className="px-3 py-1 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 shrink-0 cursor-pointer"
                  >
                    确认并消警
                  </button>
                )}
              </div>
            ))}
          </div>
          <div>
            <div className="text-xs font-semibold text-[var(--text-secondary)] mb-2">近期安全审计事件</div>
            <div className="space-y-1.5 max-h-[200px] overflow-y-auto">
              {security.events.map((ev) => (
                <div key={ev.id} className="text-xs flex items-center justify-between px-3 py-2 rounded-lg bg-[var(--bg-surface-2)]">
                  <span>{ev.detail}</span>
                  <span className="text-[var(--text-muted)] shrink-0 ml-2">{ev.source_ip} · {formatTimeShort(ev.created_at)}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </Modal>

      {/* CU Converter Modal */}
      <Modal open={convertOpen} title="算力换算器（CU ↔ 美元 / 人民币 / 各卡运行时长）" onClose={() => setConvertOpen(false)}>
        <div className="space-y-4">
          <div className="grid grid-cols-3 gap-3">
            <label className="block text-xs">
              <span className="text-[var(--text-secondary)]">计算单元 (CU)</span>
              <input
                type="number"
                value={cuAmount}
                onChange={(e) => setCuAmount(Number(e.target.value))}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              />
            </label>
            <label className="block text-xs">
              <span className="text-[var(--text-secondary)]">每 100 CU 单价 ($)</span>
              <input
                type="number"
                step="0.01"
                value={usdPer100}
                onChange={(e) => setUsdPer100(Number(e.target.value))}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              />
            </label>
            <label className="block text-xs">
              <span className="text-[var(--text-secondary)]">汇率 (CNY/USD)</span>
              <input
                type="number"
                step="0.01"
                value={cnyRate}
                onChange={(e) => setCnyRate(Number(e.target.value))}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              />
            </label>
          </div>
          <button
            type="button"
            onClick={runConvert}
            className="w-full py-2 rounded-xl bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 cursor-pointer"
          >
            立即换算
          </button>
          {convRes && (
            <div className="space-y-3">
              <div className="grid grid-cols-3 gap-3">
                <div className="card-muted p-3 text-center">
                  <div className="text-xs text-[var(--text-muted)]">折合美元</div>
                  <div className="text-lg font-bold mt-1">${convRes.usd}</div>
                </div>
                <div className="card-muted p-3 text-center">
                  <div className="text-xs text-[var(--text-muted)]">折合人民币</div>
                  <div className="text-lg font-bold mt-1 text-blue-600 dark:text-blue-400">¥{convRes.cny}</div>
                </div>
                <div className="card-muted p-3 text-center">
                  <div className="text-xs text-[var(--text-muted)]">单 CU 成本</div>
                  <div className="text-lg font-bold mt-1">¥{convRes.cny_per_cu}</div>
                </div>
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
                {convRes.hours_by_gpu.map((g) => (
                  <div key={g.gpu_tier} className="card-muted p-2.5 text-xs flex items-center justify-between">
                    <span className="font-medium">{g.label}</span>
                    <span className="font-bold text-emerald-600 dark:text-emerald-400">{g.hours} 小时</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </Modal>

      {/* Backup & Restore Modal */}
      <Modal open={backupOpen} title="AES-256-GCM 加密备份与恢复" onClose={() => setBackupOpen(false)}>
        <div className="space-y-4">
          <div className="flex gap-2">
            <input
              type="text"
              value={backupNote}
              onChange={(e) => setBackupNote(e.target.value)}
              placeholder="输入备份备注..."
              className="flex-1 px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
            <button
              type="button"
              onClick={handleCreateBackup}
              className="px-4 py-2 rounded-xl bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 cursor-pointer"
            >
              立即创建快照
            </button>
          </div>
          <div className="space-y-2 max-h-[280px] overflow-y-auto">
            {backups.length === 0 ? (
              <div className="text-center py-6 text-xs text-[var(--text-muted)]">尚无本地加密快照，点击上方按钮立即创建</div>
            ) : (
              backups.map((b) => (
                <div key={b.filename} className="card-muted p-3 flex items-center justify-between gap-2 text-xs">
                  <div className="min-w-0">
                    <div className="font-mono font-semibold truncate">{b.filename}</div>
                    <div className="text-[var(--text-muted)] mt-0.5">
                      {b.note} · {(b.size_bytes / 1024).toFixed(1)} KB · {formatTimeShort(b.created_at)}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleRestoreBackup(b.filename)}
                    className="px-3 py-1.5 rounded-lg border border-blue-500/30 bg-blue-500/10 text-blue-700 dark:text-blue-300 font-semibold hover:bg-blue-500/20 cursor-pointer shrink-0"
                  >
                    恢复
                  </button>
                </div>
              ))
            )}
          </div>
        </div>
      </Modal>

      {/* Orphan Scan Modal */}
      <Modal open={scanOpen} title="游离计费实例巡检 (Reaper)" onClose={() => setScanOpen(false)}>
        <div className="space-y-4 text-sm">
          {scanning ? (
            <div className="py-6 text-center text-[var(--text-secondary)]">正在并发扫描全池账号的未托管 Colab 运行时...</div>
          ) : scanResult ? (
            <>
              <div className="card-muted p-4 flex items-center justify-between">
                <div>
                  <div className="font-semibold">
                    {scanResult.orphan_count === 0 ? '全池健康：未发现游离计费实例' : `警告：发现 ${scanResult.orphan_count} 个未托管游离实例`}
                  </div>
                  <div className="text-xs text-[var(--text-muted)] mt-1">巡检时间：{formatTimeShort(scanResult.scanned_at)}</div>
                </div>
                {scanResult.orphan_count > 0 && (
                  <button
                    type="button"
                    onClick={() => handleScanOrphans(true)}
                    className="px-3 py-1.5 rounded-lg bg-rose-600 text-white text-xs font-semibold cursor-pointer"
                  >
                    一键回收全部
                  </button>
                )}
              </div>
              <div className="text-xs text-[var(--text-secondary)]">
                提示：后台守护进程已开启每 120 秒自动巡检；抢卡首胜取消在途协程时也会执行两阶段校验，杜绝僵尸 GPU 偷偷烧 CU。
              </div>
            </>
          ) : null}
        </div>
      </Modal>
    </div>
  );
};
