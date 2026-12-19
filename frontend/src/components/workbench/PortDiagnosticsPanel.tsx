import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Circle,
  ExternalLink,
  Link2,
  Loader2,
  Network,
  RefreshCw,
  Square,
  Stethoscope,
  Wifi,
  WifiOff,
  XCircle,
} from 'lucide-react';
import { apiFetch } from '../../api';
import type { DiagnoseHopItem, PortForwardItem, PortProbeItem, RuntimeItem } from '../../types';

interface Props {
  runtimes: RuntimeItem[];
  runtimeId?: string;
  onSelectRuntime?: (id: string) => void;
  onToast?: (message: string, tone?: 'ok' | 'err') => void;
  refreshKey?: string | number;
}

interface PortProbeResponse {
  runtime_id?: string;
  mode?: string;
  ports?: PortProbeItem[];
}

interface DiagnoseResponse {
  runtime_id?: string;
  remote_port?: number;
  overall_ok?: boolean;
  hops?: DiagnoseHopItem[];
}

const COMMON_PORTS = [
  { port: 8188, label: 'ComfyUI' },
  { port: 7860, label: 'WebUI' },
  { port: 8000, label: 'vLLM' },
  { port: 11434, label: 'Ollama' },
] as const;

function errText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function runtimeLabel(rt: RuntimeItem | undefined, fallbackId: string): string {
  if (!rt) return fallbackId;
  const alias = rt.account_alias || rt.account_id || rt.id;
  const extra = [rt.gpu_tier, rt.region_name || rt.region_code].filter(Boolean).join(' / ');
  return extra ? `${alias} · ${extra}` : alias;
}

function parsePort(raw: string): number | null {
  const n = Number(raw);
  return Number.isInteger(n) && n >= 1 && n <= 65535 ? n : null;
}

const HOP_LABELS: Record<string, string> = {
  local_mihomo: '本地代理 (mihomo)',
  google_api: 'Google Colab API',
  colab_proxy_url: 'Colab 代理 URL',
  remote_port: '远端服务端口',
};

function hopName(hop: DiagnoseHopItem, index: number): string {
  const raw = hop.name || hop.hop || hop.step || '';
  return HOP_LABELS[raw] || raw || `第 ${index + 1} 跳`;
}

/** 后端不同版本可能返回 ok 或 reachable；返回 tri-state：true 通过 / false 失败 / null 未知 */
function hopReachable(hop: DiagnoseHopItem): boolean | null {
  if (typeof hop.ok === 'boolean') return hop.ok;
  if (typeof hop.reachable === 'boolean') return hop.reachable;
  return null;
}

/** 返回 tri-state：true 可达 / false 不可达 / null 尚未有探活数据 */
function badgeReachable(probe: PortProbeItem | undefined): boolean | null {
  if (!probe || typeof probe.reachable !== 'boolean') return null;
  return probe.reachable;
}

export default function PortDiagnosticsPanel({
  runtimes,
  runtimeId,
  onSelectRuntime,
  onToast,
  refreshKey,
}: Props) {
  const [localRuntimeId, setLocalRuntimeId] = useState('');
  const [forwards, setForwards] = useState<PortForwardItem[]>([]);
  const [forwardsLoading, setForwardsLoading] = useState(true);
  const [forwardsError, setForwardsError] = useState('');
  const [stoppingKey, setStoppingKey] = useState('');

  const [localPort, setLocalPort] = useState('');
  const [remotePort, setRemotePort] = useState('8188');
  const [forwardBusy, setForwardBusy] = useState(false);

  const [probe, setProbe] = useState<PortProbeResponse | null>(null);
  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState('');
  const [probeNonce, setProbeNonce] = useState(0);

  const [diagnosePort, setDiagnosePort] = useState('8188');
  const [diagnosis, setDiagnosis] = useState<DiagnoseResponse | null>(null);
  const [diagnosing, setDiagnosing] = useState(false);
  const [diagnoseError, setDiagnoseError] = useState('');

  const [notice, setNotice] = useState<{ text: string; type: 'ok' | 'err' } | null>(null);

  const activeId = runtimeId || localRuntimeId || runtimes[0]?.id || '';

  const notify = useCallback(
    (text: string, type: 'ok' | 'err' = 'ok') => {
      setNotice({ text, type });
      onToast?.(text, type);
    },
    [onToast],
  );

  const loadForwards = useCallback(async () => {
    setForwardsLoading(true);
    setForwardsError('');
    try {
      const res = await apiFetch<{ forwards?: PortForwardItem[] } | PortForwardItem[]>('/api/runtimes/forwards');
      setForwards(Array.isArray(res) ? res : res.forwards || []);
    } catch (e) {
      setForwardsError(errText(e));
    } finally {
      setForwardsLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadForwards();
  }, [loadForwards, refreshKey]);

  useEffect(() => {
    if (!activeId) {
      setProbe(null);
      setProbeError('');
      return;
    }
    let cancelled = false;
    setProbing(true);
    setProbeError('');
    setProbe(null);
    apiFetch<PortProbeResponse>(`/api/runtimes/${encodeURIComponent(activeId)}/probe-ports`)
      .then((res) => {
        if (cancelled) return;
        setProbe(res);
      })
      .catch((e) => {
        if (cancelled) return;
        setProbeError(errText(e));
      })
      .finally(() => {
        if (!cancelled) setProbing(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeId, probeNonce, refreshKey]);

  useEffect(() => {
    setDiagnosis(null);
    setDiagnoseError('');
  }, [activeId]);

  const probeByPort = useMemo(() => {
    const map: Record<number, PortProbeItem> = {};
    for (const p of probe?.ports || []) {
      if (typeof p.port === 'number') map[p.port] = p;
    }
    return map;
  }, [probe]);

  const runtimeById = useMemo(() => {
    const map: Record<string, RuntimeItem> = {};
    for (const rt of runtimes) map[String(rt.id)] = rt;
    return map;
  }, [runtimes]);

  /** 按卡分组，当前选中的卡排在最前 */
  const forwardGroups = useMemo(() => {
    const groups = new Map<string, PortForwardItem[]>();
    for (const f of forwards) {
      const key = String(f.runtime_id || '');
      const list = groups.get(key) || [];
      list.push(f);
      groups.set(key, list);
    }
    return Array.from(groups.entries())
      .map(([id, items]) => ({ id, items: items.slice().sort((a, b) => Number(a.remote_port) - Number(b.remote_port)) }))
      .sort((a, b) => {
        if (a.id === activeId) return -1;
        if (b.id === activeId) return 1;
        return a.id.localeCompare(b.id);
      });
  }, [forwards, activeId]);

  const activeForwardCount = forwards.filter((f) => String(f.runtime_id) === activeId).length;

  const fillDirect = (port: number) => {
    setRemotePort(String(port));
    setLocalPort(String(port));
  };

  const handleRuntimeChange = (id: string) => {
    if (runtimeId === undefined) setLocalRuntimeId(id);
    onSelectRuntime?.(id);
  };

  const handleStartForward = async () => {
    const lp = parsePort(localPort);
    const rp = parsePort(remotePort);
    if (!lp || !rp) {
      notify('本地端口和远程端口都要填 1 ~ 65535 的整数', 'err');
      return;
    }
    if (!activeId) {
      notify('请先选择算力卡', 'err');
      return;
    }
    setForwardBusy(true);
    try {
      const res = await apiFetch<{ message?: string }>(
        `/api/runtimes/${encodeURIComponent(activeId)}/forward`,
        { method: 'POST', body: JSON.stringify({ local_port: lp, remote_port: rp }) },
      );
      notify(res.message || `已添加端口转发：本地 ${lp} → 远程 ${rp}`);
      await loadForwards();
    } catch (e) {
      notify(`添加端口转发失败：${errText(e)}`, 'err');
    } finally {
      setForwardBusy(false);
    }
  };

  const handleStopForward = async (forward: PortForwardItem) => {
    const key = `${forward.runtime_id}:${forward.remote_port}`;
    setStoppingKey(key);
    try {
      await apiFetch(
        `/api/runtimes/${encodeURIComponent(String(forward.runtime_id))}/forward?remote_port=${encodeURIComponent(
          String(forward.remote_port),
        )}`,
        { method: 'DELETE' },
      );
      notify(`已停止转发：本地 ${forward.local_port} → 远程 ${forward.remote_port}`);
      await loadForwards();
    } catch (e) {
      notify(`停止端口转发失败：${errText(e)}`, 'err');
    } finally {
      setStoppingKey('');
    }
  };

  const handleDiagnose = async () => {
    const rp = parsePort(diagnosePort);
    if (!rp) {
      notify('请填写要体检的远程端口（1 ~ 65535）', 'err');
      return;
    }
    if (!activeId) {
      notify('请先选择算力卡', 'err');
      return;
    }
    setDiagnosing(true);
    setDiagnoseError('');
    setDiagnosis(null);
    try {
      const res = await apiFetch<DiagnoseResponse>(
        `/api/runtimes/${encodeURIComponent(activeId)}/diagnose?remote_port=${rp}`,
      );
      setDiagnosis(res);
    } catch (e) {
      setDiagnoseError(errText(e));
    } finally {
      setDiagnosing(false);
    }
  };

  const refreshAll = () => {
    void loadForwards();
    setProbeNonce((n) => n + 1);
    setDiagnosis(null);
    setDiagnoseError('');
  };

  const hops = diagnosis?.hops || [];
  const diagnosedOk =
    typeof diagnosis?.overall_ok === 'boolean'
      ? diagnosis.overall_ok
      : hops.length > 0 && hops.every((h) => hopReachable(h) !== false);

  return (
    <section className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
            <Network size={15} className="text-sky-500" />
            多端口转发与链路体检
          </h3>
          <p className="text-[11px] text-[var(--text-muted)] mt-0.5">
            同一张卡可同时转发多个服务端口；点常用端口徽章一键填入直连，再点“开始转发”即可。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            className="input !py-1.5 text-xs max-w-[240px]"
            value={activeId}
            onChange={(e) => handleRuntimeChange(e.target.value)}
            aria-label="选择要诊断的算力卡"
          >
            <option value="">选择算力卡</option>
            {runtimes.map((rt) => (
              <option key={rt.id} value={rt.id}>
                {runtimeLabel(rt, rt.id)}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn-secondary !py-1.5 !px-2.5 text-xs flex items-center gap-1"
            onClick={refreshAll}
            disabled={forwardsLoading || probing}
          >
            <RefreshCw size={12} className={forwardsLoading || probing ? 'animate-spin' : ''} />
            刷新
          </button>
        </div>
      </div>

      {notice && !onToast && (
        <div
          className={`text-xs rounded-lg px-3 py-2 border ${
            notice.type === 'err'
              ? 'text-red-500 bg-red-500/10 border-red-500/20'
              : 'text-emerald-600 dark:text-emerald-400 bg-emerald-500/10 border-emerald-500/20'
          }`}
        >
          {notice.text}
        </div>
      )}

      {/* 常用端口探活 */}
      <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-medium text-[var(--text-primary)] flex items-center gap-1.5">
            <Activity size={13} className="text-emerald-500" />
            常用端口自动探活
            {probe?.mode && (
              <span className="text-[10px] font-normal px-1.5 py-0.5 rounded-full bg-[var(--bg-card)] border border-[var(--border-subtle)] text-[var(--text-muted)]">
                模式 {probe.mode}
              </span>
            )}
          </span>
          <button
            type="button"
            className="btn-secondary !py-1 !px-2.5 text-[11px] flex items-center gap-1"
            onClick={() => setProbeNonce((n) => n + 1)}
            disabled={probing || !activeId}
          >
            <RefreshCw size={11} className={probing ? 'animate-spin' : ''} />
            重新探活
          </button>
        </div>
        <div className="flex flex-wrap gap-2">
          {COMMON_PORTS.map(({ port, label }) => {
            const item = probeByPort[port];
            const reachable = badgeReachable(item);
            const service = item?.service || label;
            const tooltip = [
              `${port} ${service}`,
              reachable === null
                ? probing || !activeId
                  ? '探活中…'
                  : '暂无探活结果'
                : reachable
                  ? `可达${item?.status_code ? ` · HTTP ${item.status_code}` : ''}${item?.latency_ms != null ? ` · ${item.latency_ms}ms` : ''}`
                  : `不可达${item?.detail ? ` · ${item.detail}` : ''}`,
              '点击一键填入直连端口',
            ].join('\n');
            return (
              <button
                key={port}
                type="button"
                title={tooltip}
                onClick={() => fillDirect(port)}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] transition-colors cursor-pointer ${
                  reachable === true
                    ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/20'
                    : reachable === false
                      ? 'border-red-500/25 bg-red-500/5 text-red-500 hover:bg-red-500/10'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-card)] text-[var(--text-secondary)] hover:border-sky-500/40'
                }`}
              >
                {probing && reachable === null ? (
                  <Loader2 size={11} className="animate-spin" />
                ) : reachable === true ? (
                  <Wifi size={11} />
                ) : reachable === false ? (
                  <WifiOff size={11} />
                ) : (
                  <Circle size={9} />
                )}
                <span className="font-medium">{port}</span>
                <span>{service}</span>
                {item?.latency_ms != null && reachable === true && (
                  <span className="opacity-70">{item.latency_ms}ms</span>
                )}
              </button>
            );
          })}
        </div>
        {probeError && (
          <div className="text-[11px] text-red-500">探活失败：{probeError}</div>
        )}
        {!activeId && (
          <div className="text-[11px] text-[var(--text-muted)]">先选择一张算力卡，再查看常用端口探活状态。</div>
        )}
      </div>

      {/* 新增转发 */}
      <div className="flex flex-wrap items-end gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3">
        <label className="flex flex-col gap-1 text-[11px] text-[var(--text-muted)]">
          本地端口
          <input
            className="input !py-1.5 text-xs w-28"
            value={localPort}
            onChange={(e) => setLocalPort(e.target.value.replace(/[^\d]/g, ''))}
            placeholder="如 8188"
            inputMode="numeric"
          />
        </label>
        <span className="pb-2 text-[var(--text-muted)]">→</span>
        <label className="flex flex-col gap-1 text-[11px] text-[var(--text-muted)]">
          远程端口（卡内服务）
          <input
            className="input !py-1.5 text-xs w-32"
            value={remotePort}
            onChange={(e) => setRemotePort(e.target.value.replace(/[^\d]/g, ''))}
            placeholder="如 8188"
            inputMode="numeric"
          />
        </label>
        <button
          type="button"
          className="btn-primary !py-1.5 !px-3 text-xs flex items-center gap-1"
          onClick={() => void handleStartForward()}
          disabled={forwardBusy || !localPort || !remotePort || !activeId}
        >
          {forwardBusy ? <Loader2 size={12} className="animate-spin" /> : <Link2 size={13} />}
          开始转发
        </button>
        <span className="text-[11px] text-[var(--text-muted)] pb-1.5">
          当前卡已转发 <span className="font-semibold text-[var(--text-primary)]">{activeForwardCount}</span> 个端口
        </span>
      </div>

      {/* 转发列表（按卡分组） */}
      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-[var(--text-primary)]">转发中的端口</span>
          <span className="text-[11px] text-[var(--text-muted)]">共 {forwards.length} 条</span>
        </div>
        {forwardsError && (
          <div className="text-xs text-red-500 bg-red-500/10 border border-red-500/20 rounded-lg px-3 py-2">
            加载转发列表失败：{forwardsError}
          </div>
        )}
        {forwardsLoading ? (
          <div className="flex items-center gap-2 text-xs text-[var(--text-muted)] py-1">
            <Loader2 size={13} className="animate-spin" />
            正在读取端口转发…
          </div>
        ) : forwardGroups.length === 0 ? (
          <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-3 py-3 text-center text-xs text-[var(--text-muted)]">
            暂无端口转发。先探活确认服务可达，再添加一条转发。
          </div>
        ) : (
          <div className="space-y-2">
            {forwardGroups.map((group) => (
              <div
                key={group.id}
                className={`rounded-lg border p-2.5 space-y-2 ${
                  group.id === activeId
                    ? 'border-sky-500/30 bg-sky-500/5'
                    : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)]'
                }`}
              >
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <span className="font-medium text-[var(--text-primary)]">
                    {runtimeLabel(runtimeById[group.id], group.id)}
                  </span>
                  {group.id === activeId && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-sky-500/10 text-sky-500 border border-sky-500/20">
                      当前卡
                    </span>
                  )}
                  <span className="ml-auto text-[var(--text-muted)]">{group.items.length} 个转发端口</span>
                </div>
                <div className="space-y-1.5">
                  {group.items.map((f) => {
                    const key = `${f.runtime_id}:${f.remote_port}`;
                    const stopping = stoppingKey === key;
                    const wsReady = f.websocket_ready ?? f.ws_ready;
                    const localUrl = f.local_url || `http://127.0.0.1:${f.local_port}`;
                    return (
                      <div
                        key={key}
                        className="flex flex-wrap items-center gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-card)] px-2.5 py-2"
                      >
                        <a
                          href={localUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="text-xs font-mono text-sky-500 hover:underline inline-flex items-center gap-1 break-all"
                          title="打开本地直连地址"
                        >
                          127.0.0.1:{f.local_port}
                          <ExternalLink size={11} />
                        </a>
                        <span className="text-[var(--text-muted)] text-xs">→</span>
                        <span className="text-xs font-mono text-[var(--text-primary)]">远程 {f.remote_port}</span>
                        {f.mode && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-indigo-500/10 text-indigo-500 border border-indigo-500/20">
                            {f.mode}
                          </span>
                        )}
                        <span
                          className={`text-[10px] px-1.5 py-0.5 rounded-full border ${
                            wsReady
                              ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/25'
                              : 'bg-[var(--bg-surface-2)] text-[var(--text-muted)] border-[var(--border-subtle)]'
                          }`}
                        >
                          {wsReady ? 'WebSocket 就绪' : 'HTTP 转发'}
                        </span>
                        <button
                          type="button"
                          className="ml-auto btn-secondary !py-1 !px-2 text-[11px] flex items-center gap-1 text-red-500 hover:bg-red-500/10 disabled:opacity-50"
                          onClick={() => void handleStopForward(f)}
                          disabled={stopping}
                          title={`只停止远程端口 ${f.remote_port} 的转发`}
                        >
                          {stopping ? <Loader2 size={11} className="animate-spin" /> : <Square size={10} />}
                          停止此端口
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 链路体检 */}
      <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3 space-y-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-medium text-[var(--text-primary)] flex items-center gap-1.5">
            <Stethoscope size={13} className="text-violet-500" />
            一键链路体检
          </span>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <select
              className="input !py-1 text-xs w-36"
              value={COMMON_PORTS.some((p) => String(p.port) === diagnosePort) ? diagnosePort : ''}
              onChange={(e) => {
                if (e.target.value) setDiagnosePort(e.target.value);
              }}
              aria-label="常用体检端口"
            >
              <option value="">自定义端口</option>
              {COMMON_PORTS.map((p) => (
                <option key={p.port} value={p.port}>
                  {p.port} {p.label}
                </option>
              ))}
            </select>
            <input
              className="input !py-1 text-xs w-24"
              value={diagnosePort}
              onChange={(e) => setDiagnosePort(e.target.value.replace(/[^\d]/g, ''))}
              placeholder="8188"
              inputMode="numeric"
              aria-label="体检远程端口"
            />
            <button
              type="button"
              className="btn-primary !py-1 !px-2.5 text-xs flex items-center gap-1"
              onClick={() => void handleDiagnose()}
              disabled={diagnosing || !diagnosePort || !activeId}
            >
              {diagnosing ? <Loader2 size={12} className="animate-spin" /> : <Stethoscope size={12} />}
              {diagnosing ? '体检中…' : '开始体检'}
            </button>
          </div>
        </div>
        <p className="text-[11px] text-[var(--text-muted)]">
          依次检查：本地代理 (mihomo) → Google Colab API → Colab 代理 URL → 远端服务端口，逐跳指出卡在哪一环。
        </p>
        {diagnoseError && (
          <div className="text-xs text-red-500 bg-red-500/10 border border-red-500/20 rounded-lg px-3 py-2">
            链路体检失败：{diagnoseError}
          </div>
        )}
        {diagnosis && (
          <div
            className={`rounded-lg border p-3 space-y-2 ${
              diagnosedOk
                ? 'border-emerald-500/30 bg-emerald-500/5'
                : 'border-red-500/30 bg-red-500/5'
            }`}
          >
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {diagnosedOk ? (
                <CheckCircle2 size={14} className="text-emerald-500" />
              ) : (
                <AlertTriangle size={14} className="text-red-500" />
              )}
              <span className="font-medium text-[var(--text-primary)]">
                远程端口 {diagnosis.remote_port ?? diagnosePort} 体检
                {diagnosedOk ? '通过' : '发现异常'}
              </span>
              <span
                className={`ml-auto text-[10px] px-1.5 py-0.5 rounded-full border ${
                  diagnosedOk
                    ? 'border-emerald-500/30 text-emerald-600 dark:text-emerald-400'
                    : 'border-red-500/30 text-red-500'
                }`}
              >
                {diagnosedOk ? '整体正常' : '整体异常'}
              </span>
            </div>
            {hops.length === 0 ? (
              <div className="text-[11px] text-[var(--text-muted)]">接口未返回逐跳明细。</div>
            ) : (
              <ol className="space-y-1.5">
                {hops.map((hop, index) => {
                  const reachable = hopReachable(hop);
                  const ok = reachable === true;
                  const unknown = reachable === null;
                  return (
                    <li
                      key={`${hopName(hop, index)}-${index}`}
                      className="flex items-start gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-card)] px-2.5 py-2"
                    >
                      <span className="mt-0.5 shrink-0">
                        {unknown ? (
                          <AlertTriangle size={13} className="text-amber-500" />
                        ) : ok ? (
                          <CheckCircle2 size={13} className="text-emerald-500" />
                        ) : (
                          <XCircle size={13} className="text-red-500" />
                        )}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <span className="font-medium text-[var(--text-primary)]">
                            {index + 1}. {hopName(hop, index)}
                          </span>
                          {hop.latency_ms != null && (
                            <span className="text-[10px] text-[var(--text-muted)]">{hop.latency_ms} ms</span>
                          )}
                          {unknown && (
                            <span className="text-[10px] text-amber-500">结果未知</span>
                          )}
                        </div>
                        {hop.detail && (
                          <div className="text-[11px] text-[var(--text-secondary)] mt-0.5 break-words">
                            {hop.detail}
                          </div>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ol>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
