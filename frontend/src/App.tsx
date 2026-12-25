import React, { useCallback, useEffect, useRef, useState } from 'react';
import { BellRing, CheckCircle2, Eye, RefreshCw, VolumeX, WifiOff } from 'lucide-react';
import { apiFetch } from './api';
import { CommandPalette } from './components/CommandPalette';
import { Sidebar } from './components/Sidebar';
import { Topbar } from './components/Topbar';
import { AccountsPage } from './pages/AccountsPage';
import { DrivePage } from './pages/DrivePage';
import { GatewayPage } from './pages/GatewayPage';
import { LedgerPage } from './pages/LedgerPage';
import { ModelsPage } from './pages/ModelsPage';
import { NotebooksPage } from './pages/NotebooksPage';
import { OverviewPage } from './pages/OverviewPage';
import { ProxiesPage } from './pages/ProxiesPage';
import { RacePage } from './pages/RacePage';
import { RecipesPage } from './pages/RecipesPage';
import { SettingsPage } from './pages/SettingsPage';
import { WorkbenchPage } from './pages/WorkbenchPage';
import type { OverviewData, PageKey, RaceTaskItem } from './types';
import { startContinuousWinAlarm, stopContinuousWinAlarm, unlockAlarmAudio } from './utils/alarmAudio';

export interface ActiveWinAlert {
  taskId: string;
  gpu: string;
  vramGb: number;
  accountAlias: string;
  regionCode: string;
  regionName: string;
  runtimeId: string;
  isPreview?: boolean;
}

const DEFAULT_TITLE = '魔鬼colab辅助 · 多区域算力与模型调度台';

export const App: React.FC = () => {
  const [page, setPage] = useState<PageKey>('overview');
  const [collapsed, setCollapsed] = useState(false);
  const [chartRange, setChartRange] = useState<'24h' | '7d' | '30d'>('30d');
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [overviewError, setOverviewError] = useState<string | null>(null);
  const [overviewUpdatedAt, setOverviewUpdatedAt] = useState<string | null>(null);
  const [raceLoading, setRaceLoading] = useState(false);
  const [raceError, setRaceError] = useState<string | null>(null);
  const [raceUpdatedAt, setRaceUpdatedAt] = useState<string | null>(null);
  const [sseDisconnected, setSseDisconnected] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [securityModalOpen, setSecurityModalOpen] = useState(false);
  const [raceRunning, setRaceRunning] = useState(false);

  const overviewSeqRef = useRef(0);
  const overviewAbortRef = useRef<AbortController | null>(null);
  const raceSeqRef = useRef(0);
  const ackedTaskIdsRef = useRef<Set<string>>(new Set());
  const sseWasDownRef = useRef(false);
  const refreshing = overviewLoading || raceLoading;

  // Persistent win alarm state — rings continuously until user manually views/acknowledges the won GPU
  const [winAlert, setWinAlert] = useState<ActiveWinAlert | null>(null);
  const [soundEnabled, setSoundEnabled] = useState<boolean>(() => {
    try {
      return localStorage.getItem('devil_colab_win_sound') !== 'false';
    } catch {
      return true;
    }
  });

  // Contextual navigation payloads
  const [selectedRuntimeId, setSelectedRuntimeId] = useState<string | undefined>(undefined);
  const [selectedAccountId, setSelectedAccountId] = useState<string | undefined>(undefined);
  const [selectedGpuTier, setSelectedGpuTier] = useState<string | undefined>(undefined);
  const [gatewayTab, setGatewayTab] = useState<'chat' | 'video' | 'arena' | 'benchmark' | undefined>(undefined);
  const [gatewayModel, setGatewayModel] = useState<string | undefined>(undefined);

  // Toast notification
  const [toast, setToast] = useState<{ msg: string; tone: 'ok' | 'err' } | null>(null);

  const showToast = useCallback((msg: string, tone: 'ok' | 'err' = 'ok') => {
    setToast({ msg, tone });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 3800);
    return () => clearTimeout(t);
  }, [toast]);

  // Unlock browser Web Audio on first user interaction so alarm never gets blocked
  useEffect(() => {
    const unlock = () => unlockAlarmAudio();
    window.addEventListener('pointerdown', unlock, { once: true });
    return () => window.removeEventListener('pointerdown', unlock);
  }, []);

  const toggleSoundEnabled = useCallback((v: boolean) => {
    setSoundEnabled(v);
    try {
      localStorage.setItem('devil_colab_win_sound', v ? 'true' : 'false');
    } catch {
      // ignore
    }
    if (!v) stopContinuousWinAlarm();
  }, []);

  // Control continuous Web Audio chime + flashing browser tab title while winAlert is active
  useEffect(() => {
    if (!winAlert) {
      stopContinuousWinAlarm();
      document.title = DEFAULT_TITLE;
      return;
    }
    if (soundEnabled) {
      startContinuousWinAlarm(3200);
    }
    let flip = false;
    const titleTimer = window.setInterval(() => {
      flip = !flip;
      document.title = flip ? `🔔【抢卡成功！】${winAlert.gpu} (${winAlert.accountAlias})` : DEFAULT_TITLE;
    }, 900);
    return () => {
      window.clearInterval(titleTimer);
      stopContinuousWinAlarm();
      document.title = DEFAULT_TITLE;
    };
  }, [winAlert, soundEnabled]);

  const applyIncomingWinAlert = useCallback((candidate: ActiveWinAlert) => {
    if (!candidate.taskId || ackedTaskIdsRef.current.has(candidate.taskId)) {
      return;
    }
    setWinAlert((prev) => (prev?.taskId === candidate.taskId ? prev : candidate));
  }, []);

  const acknowledgeWinAlert = useCallback(
    async (goToWorkbench: boolean) => {
      const current = winAlert;
      stopContinuousWinAlarm();
      setWinAlert(null);
      document.title = DEFAULT_TITLE;
      if (!current) return;
      if (current.taskId && !current.isPreview) {
        ackedTaskIdsRef.current.add(current.taskId);
      }

      if (!current.isPreview) {
        try {
          await apiFetch(`/api/race/tasks/${encodeURIComponent(current.taskId)}/acknowledge`, { method: 'POST' });
        } catch {
          // ignore
        }
      }
      if (goToWorkbench) {
        if (current.runtimeId) setSelectedRuntimeId(current.runtimeId);
        setPage(current.runtimeId ? 'workbench' : 'overview');
        showToast(`已查看算力卡 ${current.gpu}（提示音已停止，算力卡将持续保活）`);
      } else {
        showToast('已确认收到抢卡通知，提示音已停止');
      }
    },
    [winAlert, showToast]
  );

  const fetchOverviewOnly = useCallback(async () => {
    const seq = ++overviewSeqRef.current;
    overviewAbortRef.current?.abort();
    const controller = new AbortController();
    overviewAbortRef.current = controller;
    setOverviewLoading(true);
    try {
      const ov = await apiFetch<OverviewData>(`/api/overview?range=${chartRange}`, {
        signal: controller.signal,
      });
      if (seq !== overviewSeqRef.current) return;
      setOverview(ov);
      setOverviewError(null);
      setOverviewUpdatedAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }));
    } catch (e) {
      if ((e as Error).name === 'AbortError' || seq !== overviewSeqRef.current) return;
      setOverviewError((e as Error).message || '总览数据刷新失败');
    } finally {
      if (seq === overviewSeqRef.current) {
        setOverviewLoading(false);
      }
    }
  }, [chartRange]);

  const fetchRaceStateOnly = useCallback(async () => {
    const seq = ++raceSeqRef.current;
    setRaceLoading(true);
    try {
      const rs = await apiFetch<{ running: boolean; unacknowledged_wins?: RaceTaskItem[] }>('/api/race/state');
      if (seq !== raceSeqRef.current) return;
      setRaceRunning(rs.running);
      setRaceError(null);
      setRaceUpdatedAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }));
      const firstUnacked = (rs.unacknowledged_wins || []).find((w) => !ackedTaskIdsRef.current.has(w.id));
      if (firstUnacked) {
        applyIncomingWinAlert({
          taskId: firstUnacked.id,
          gpu: firstUnacked.winner_gpu,
          vramGb: firstUnacked.winner_vram_gb,
          accountAlias: firstUnacked.winner_account_alias,
          regionCode: firstUnacked.winner_region_code,
          regionName: firstUnacked.winner_region_name,
          runtimeId: firstUnacked.winner_runtime_id,
        });
      }
    } catch (e) {
      if (seq !== raceSeqRef.current) return;
      setRaceError((e as Error).message || '抢卡状态刷新失败');
    } finally {
      if (seq === raceSeqRef.current) {
        setRaceLoading(false);
      }
    }
  }, [applyIncomingWinAlert]);

  const fetchOverview = useCallback(async () => {
    await Promise.allSettled([fetchOverviewOnly(), fetchRaceStateOnly()]);
  }, [fetchOverviewOnly, fetchRaceStateOnly]);

  const fetchOverviewOnlyRef = useRef(fetchOverviewOnly);
  const fetchRaceStateOnlyRef = useRef(fetchRaceStateOnly);
  const applyIncomingWinAlertRef = useRef(applyIncomingWinAlert);

  useEffect(() => {
    fetchOverviewOnlyRef.current = fetchOverviewOnly;
  }, [fetchOverviewOnly]);

  useEffect(() => {
    fetchRaceStateOnlyRef.current = fetchRaceStateOnly;
  }, [fetchRaceStateOnly]);

  useEffect(() => {
    applyIncomingWinAlertRef.current = applyIncomingWinAlert;
  }, [applyIncomingWinAlert]);

  useEffect(() => {
    void fetchOverviewOnly();
    return () => {
      overviewAbortRef.current?.abort();
    };
  }, [fetchOverviewOnly]);

  useEffect(() => {
    void fetchRaceStateOnly();
  }, [fetchRaceStateOnly]);

  // Global SSE listener mounted once; uses refs so switching chartRange never re-subscribes.
  useEffect(() => {
    const es = new EventSource('/api/race/stream');
    es.onopen = () => {
      if (sseWasDownRef.current) {
        sseWasDownRef.current = false;
        setSseDisconnected(false);
        void fetchRaceStateOnlyRef.current();
      } else {
        setSseDisconnected(false);
      }
    };
    es.onerror = () => {
      sseWasDownRef.current = true;
      setSseDisconnected(true);
    };
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.kind === 'status') {
          setRaceRunning(msg.status === 'running');
          if (msg.status === 'won') {
            applyIncomingWinAlertRef.current({
              taskId: msg.task_id || 'won',
              gpu: msg.winner_gpu || 'GPU',
              vramGb: Number(msg.winner_vram_gb || 0),
              accountAlias: msg.winner_account_alias || '',
              regionCode: msg.winner_region_code || '',
              regionName: msg.winner_region_name || '',
              runtimeId: msg.winner_runtime_id || '',
            });
            void fetchOverviewOnlyRef.current();
          }
        }
      } catch {
        // ignore
      }
    };
    return () => {
      es.close();
    };
  }, []);

  // Global Ctrl+K shortcut
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setSearchOpen((prev) => !prev);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const handleNavigate = useCallback(
    (
      target: PageKey,
      extra?: { runtimeId?: string; accountId?: string; gpuTier?: string; gatewayTab?: 'chat' | 'video' | 'arena' | 'benchmark'; modelName?: string }
    ) => {
      if (extra?.runtimeId) setSelectedRuntimeId(extra.runtimeId);
      if (extra?.accountId) setSelectedAccountId(extra.accountId);
      if (extra?.gpuTier) setSelectedGpuTier(extra.gpuTier);
      if (extra?.gatewayTab) setGatewayTab(extra.gatewayTab);
      if (extra?.modelName) setGatewayModel(extra.modelName);
      // If user explicitly navigates to inspect or use the won runtime card, auto-silence the win alarm!
      if (winAlert && extra?.runtimeId && extra.runtimeId === winAlert.runtimeId) {
        acknowledgeWinAlert(false);
      }
      setPage(target);
    },
    [acknowledgeWinAlert, winAlert]
  );

  const handleTriggerPreviewAlarm = useCallback(() => {
    unlockAlarmAudio();
    setWinAlert({
      taskId: 'preview-demo',
      gpu: 'G4-Blackwell-96GB',
      vramGb: 96.0,
      accountAlias: overview?.kpis.account_count ? 'A1' : '演示账号',
      regionCode: 'SE',
      regionName: '瑞典',
      runtimeId: overview?.online_runtimes?.[0]?.id || '',
      isPreview: true,
    });
  }, [overview]);

  return (
    <div className="min-h-screen flex bg-[var(--bg-page)] text-[var(--text-primary)]">
      <Sidebar
        activePage={page}
        onNavigate={(p) => handleNavigate(p)}
        collapsed={collapsed}
        onToggleCollapse={() => setCollapsed((c) => !c)}
        proxyCount={overview?.kpis.proxy_count ?? 0}
        notebookCount={overview?.kpis.notebook_count ?? 0}
        onlineModelCount={overview?.kpis.online_model_count ?? 0}
        raceRunning={raceRunning}
      />

      <div className="flex-1 min-w-0 flex flex-col">
        <Topbar
          activePage={page}
          totalCu={overview?.kpis.total_cu ?? 0}
          onlineGpuCount={overview?.kpis.online_gpu_count ?? 0}
          securityScore={overview?.security.score ?? 100}
          unackAlerts={overview?.security.unack_failed_logins ?? 0}
          onOpenSearch={() => setSearchOpen(true)}
          onOpenSecurity={() => {
            setPage('overview');
            setSecurityModalOpen(true);
          }}
          onRefresh={fetchOverview}
          refreshing={refreshing}
        />

        {/* Global Persistent Win Alarm Banner — stays visible & ringing until user views the won GPU */}
        {winAlert && (
          <div
            role="alert"
            className="sticky top-14 z-30 px-6 py-3 bg-gradient-to-r from-emerald-600 via-teal-600 to-blue-600 text-white shadow-lg flex flex-wrap items-center justify-between gap-3"
          >
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-9 h-9 rounded-xl bg-white/20 flex items-center justify-center shrink-0 animate-bounce">
                <BellRing className="w-5 h-5" />
              </div>
              <div className="min-w-0">
                <div className="text-sm font-bold flex items-center gap-2 flex-wrap">
                  <span>
                    🎉 {winAlert.isPreview ? '【演练提醒】' : ''}抢卡成功！账号「{winAlert.accountAlias}」已锁定 {winAlert.gpu} (
                    {winAlert.vramGb} GB · {winAlert.regionCode} {winAlert.regionName})
                  </span>
                  <span className="text-[11px] px-2 py-0.5 rounded-full bg-white/20 font-semibold inline-flex items-center gap-1">
                    <CheckCircle2 className="w-3 h-3" /> 已永久保活
                  </span>
                </div>
                <div className="text-xs text-white/90 mt-0.5">
                  声音持续提示中（每 3.2 秒提醒一次）—— 点击右侧按钮查看已抢算力卡后即刻停止提示音
                </div>
              </div>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => acknowledgeWinAlert(true)}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-white text-emerald-700 font-bold text-xs hover:bg-emerald-50 shadow-sm cursor-pointer whitespace-nowrap"
              >
                <Eye className="w-4 h-4" /> 立即查看已抢算力卡（停止提示音）
              </button>
              <button
                type="button"
                onClick={() => acknowledgeWinAlert(false)}
                className="inline-flex items-center gap-1 px-3 py-2 rounded-xl bg-white/15 hover:bg-white/25 text-white font-semibold text-xs cursor-pointer whitespace-nowrap"
              >
                <VolumeX className="w-4 h-4" /> 我已看到，静音
              </button>
            </div>
          </div>
        )}

        {(sseDisconnected || overviewError || raceError) && (
          <div
            role="status"
            aria-live="polite"
            className="px-6 py-2 bg-amber-500/12 border-b border-amber-500/30 text-amber-800 dark:text-amber-200 text-xs flex flex-wrap items-center gap-3"
          >
            {sseDisconnected && (
              <span className="inline-flex items-center gap-1.5 font-medium">
                <WifiOff className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400" />
                实时通知连接中断，正在自动重连…（恢复后自动补拉未确认通知）
              </span>
            )}
            {overviewError && (
              <span className="inline-flex items-center gap-1.5">
                总览数据刷新失败：{overviewError}
                {overviewUpdatedAt ? `（保留 ${overviewUpdatedAt} 数据）` : ''}
                <button
                  type="button"
                  onClick={() => void fetchOverviewOnly()}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-amber-500/40 bg-white/70 dark:bg-black/20 hover:bg-white cursor-pointer font-semibold"
                >
                  <RefreshCw className="w-3 h-3" /> 重试总览
                </button>
              </span>
            )}
            {raceError && (
              <span className="inline-flex items-center gap-1.5">
                抢卡状态刷新失败：{raceError}
                {raceUpdatedAt ? `（保留 ${raceUpdatedAt} 状态）` : ''}
                <button
                  type="button"
                  onClick={() => void fetchRaceStateOnly()}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-amber-500/40 bg-white/70 dark:bg-black/20 hover:bg-white cursor-pointer font-semibold"
                >
                  <RefreshCw className="w-3 h-3" /> 重试抢卡状态
                </button>
              </span>
            )}
          </div>
        )}

        <main className="flex-1 p-6 max-w-[1600px] w-full mx-auto">
          {page === 'overview' && (
            <OverviewPage
              data={overview}
              chartRange={chartRange}
              onChangeRange={setChartRange}
              onRefresh={fetchOverview}
              onNavigate={handleNavigate}
              onToast={showToast}
              securityModalOpen={securityModalOpen}
              onSetSecurityModalOpen={setSecurityModalOpen}
            />
          )}
          {page === 'accounts' && <AccountsPage onRefreshGlobal={fetchOverview} onToast={showToast} />}
          {page === 'race' && (
            <RacePage
              onNavigate={handleNavigate}
              onRefreshGlobal={fetchOverview}
              onToast={showToast}
              soundEnabled={soundEnabled}
              onToggleSound={toggleSoundEnabled}
              onPreviewWinAlarm={handleTriggerPreviewAlarm}
            />
          )}
          {page === 'proxies' && <ProxiesPage onRefreshGlobal={fetchOverview} onToast={showToast} />}
          {page === 'workbench' && (
            <WorkbenchPage initialRuntimeId={selectedRuntimeId} onRefreshGlobal={fetchOverview} onToast={showToast} />
          )}
          {page === 'recipes' && (
            <RecipesPage
              initialRuntimeId={selectedRuntimeId}
              onNavigate={handleNavigate}
              onRefreshGlobal={fetchOverview}
              onToast={showToast}
            />
          )}
          {page === 'notebooks' && (
            <NotebooksPage
              initialRuntimeId={selectedRuntimeId}
              initialAccountId={selectedAccountId}
              initialGpuTier={selectedGpuTier}
              onNavigate={handleNavigate}
              onRefreshGlobal={fetchOverview}
              onToast={showToast}
            />
          )}
          {page === 'drive' && <DrivePage onToast={showToast} />}
          {page === 'models' && <ModelsPage onNavigate={handleNavigate} onRefreshGlobal={fetchOverview} onToast={showToast} />}
          {page === 'gateway' && <GatewayPage initialTab={gatewayTab} initialModelName={gatewayModel} onToast={showToast} />}
          {page === 'ledger' && <LedgerPage onToast={showToast} />}
          {page === 'settings' && <SettingsPage onRefreshGlobal={fetchOverview} onToast={showToast} />}
        </main>
      </div>

      <CommandPalette open={searchOpen} onClose={() => setSearchOpen(false)} onNavigate={(p) => handleNavigate(p)} />

      {toast && (
        <div
          role="status"
          aria-live="polite"
          className={`fixed bottom-5 right-5 z-50 px-4 py-2.5 rounded-xl text-xs font-semibold shadow-lg border ${
            toast.tone === 'err'
              ? 'bg-rose-600 text-white border-rose-500'
              : 'bg-slate-900 text-white border-slate-700'
          }`}
        >
          {toast.msg}
        </div>
      )}
    </div>
  );
};
