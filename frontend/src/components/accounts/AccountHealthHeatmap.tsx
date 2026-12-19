import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  HeartPulse,
  Lightbulb,
  RefreshCw,
  TrendingUp,
} from 'lucide-react';
import { apiFetch, formatTimeShort } from '../../api';
import type {
  AccountHealthHeatmapData,
  AccountHealthRow,
  AccountHeatmapCell,
} from '../../types';

type ToastTone = 'ok' | 'err';

interface AccountHealthHeatmapProps {
  onToast?: (message: string, tone?: ToastTone) => void;
  refreshKey?: string | number;
}

interface HeatmapView {
  regions: string[];
  regionNames: Record<string, string>;
  hours: number[];
  rates: number[][];
  attempts: Array<Array<number | undefined>>;
  hits: Array<Array<number | undefined>>;
  totalAttempts?: number;
  totalHits?: number;
  overallRate?: number;
}

interface TopSlot {
  hourUtc?: number;
  regionCode: string;
  regionName?: string;
  gpuTier?: string;
  hits?: number;
  attempts?: number;
  rate?: number;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function toNumber(value: unknown): number | undefined {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    if (Number.isFinite(n)) return n;
  }
  return undefined;
}

function firstNumber(obj: Record<string, unknown> | null, keys: string[]): number | undefined {
  if (!obj) return undefined;
  for (const key of keys) {
    const n = toNumber(obj[key]);
    if (n !== undefined) return n;
  }
  return undefined;
}

function firstString(obj: Record<string, unknown> | null, keys: string[]): string | undefined {
  if (!obj) return undefined;
  for (const key of keys) {
    const value = obj[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return undefined;
}

function firstStringArray(obj: Record<string, unknown> | null, keys: string[]): string[] {
  if (!obj) return [];
  for (const key of keys) {
    const value = obj[key];
    if (Array.isArray(value)) {
      return value
        .map((item) => (typeof item === 'string' ? item : firstString(asRecord(item), ['text', 'message', 'suggestion'])))
        .filter((item): item is string => Boolean(item && item.trim()));
    }
    if (typeof value === 'string' && value.trim()) return [value.trim()];
  }
  return [];
}

function clampRate(value: number): number {
  if (value > 1) return Math.max(0, Math.min(1, value / 100));
  return Math.max(0, Math.min(1, value));
}

function normalizeRisk(raw: unknown): 'healthy' | 'warn' | 'critical' | 'unknown' {
  const value = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  if (['healthy', 'ok', 'good', 'green', 'low'].includes(value)) return 'healthy';
  if (['warn', 'warning', 'medium', 'pending', 'yellow'].includes(value)) return 'warn';
  if (['critical', 'danger', 'high', 'bad', 'red', 'error'].includes(value)) return 'critical';
  return 'unknown';
}

const RISK_META: Record<string, { label: string; badge: string; bar: string; dot: string }> = {
  healthy: {
    label: '健康',
    badge: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30',
    bar: 'bg-emerald-500',
    dot: 'bg-emerald-500',
  },
  warn: {
    label: '关注',
    badge: 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30',
    bar: 'bg-amber-500',
    dot: 'bg-amber-500',
  },
  critical: {
    label: '严重',
    badge: 'bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30',
    bar: 'bg-rose-500',
    dot: 'bg-rose-500',
  },
  unknown: {
    label: '未知',
    badge: 'bg-slate-500/15 text-slate-600 dark:text-slate-300 border-slate-500/30',
    bar: 'bg-slate-400',
    dot: 'bg-slate-400',
  },
};

function formatDuration(seconds?: number): string {
  if (seconds === undefined) return '—';
  if (seconds <= 0) return '无冷却';
  const s = Math.floor(seconds);
  if (s < 60) return `${s} 秒`;
  if (s < 3600) return `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时 ${Math.floor((s % 3600) / 60)} 分`;
  return `${Math.floor(s / 86400)} 天 ${Math.floor((s % 86400) / 3600)} 小时`;
}

function formatOauthDays(days?: number | null): string {
  if (days === undefined || days === null) return '未知';
  if (days <= 0) return '已过期 / 无有效期';
  return `${Math.round(days)} 天`;
}

function formatNumber(value: number | undefined, digits = 1): string {
  if (value === undefined || !Number.isFinite(value)) return '—';
  return value.toFixed(digits).replace(/\.0+$/, '');
}

function normalizeAccounts(input: unknown): AccountHealthRow[] {
  if (Array.isArray(input)) {
    return input
      .map((item) => asRecord(item))
      .filter((item): item is Record<string, unknown> => Boolean(item)) as unknown as AccountHealthRow[];
  }
  const obj = asRecord(input);
  if (!obj) return [];
  return Object.entries(obj)
    .map(([key, value]) => {
      const row = asRecord(value);
      if (!row) return null;
      return {
        ...row,
        account_id: row.account_id ?? row.id ?? key,
        alias: row.alias ?? row.name ?? key,
      } as unknown as AccountHealthRow;
    })
    .filter((item): item is AccountHealthRow => Boolean(item));
}

function isMatrix(value: unknown): value is number[][] {
  if (!Array.isArray(value) || value.length === 0) return false;
  return value.every((row) => Array.isArray(row)) && value.some((row) => row.length > 0);
}

function matrixCell(matrix: number[][] | undefined, row: number, col: number): number | undefined {
  if (!matrix) return undefined;
  const value = matrix[row]?.[col];
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function cellHour(cell: AccountHeatmapCell): number | undefined {
  return firstNumber(cell as unknown as Record<string, unknown>, ['hour_utc', 'hour', 'hourUtc']);
}

function cellRegion(cell: AccountHeatmapCell): string | undefined {
  return firstString(cell as unknown as Record<string, unknown>, ['region_code', 'region', 'regionCode']);
}

function cellRate(cell: AccountHeatmapCell): number | undefined {
  const rec = cell as unknown as Record<string, unknown>;
  const rate = firstNumber(rec, ['hit_rate', 'hitRate', 'rate']);
  if (rate !== undefined) return clampRate(rate);
  const pct = firstNumber(rec, ['hit_rate_pct', 'hitRatePct', 'rate_pct']);
  if (pct !== undefined) return clampRate(pct);
  const hits = firstNumber(rec, ['hits', 'success', 'successes']);
  const attempts = firstNumber(rec, ['attempts', 'total', 'samples']);
  if (hits !== undefined && attempts !== undefined && attempts > 0) {
    return clampRate(hits / attempts);
  }
  return undefined;
}

function parseHeatmap(raw: Record<string, unknown> | null): HeatmapView | null {
  if (!raw) return null;
  const regionNames: Record<string, string> = {};
  const rawNames = asRecord(raw.region_names) || asRecord(raw.regionNames);
  if (rawNames) {
    for (const [code, name] of Object.entries(rawNames)) {
      if (typeof name === 'string' && name.trim()) regionNames[code] = name.trim();
    }
  }

  const regions: string[] = [];
  const addRegion = (code: string | undefined) => {
    if (code && !regions.includes(code)) regions.push(code);
  };
  const rawRegions = Array.isArray(raw.regions)
    ? raw.regions
    : Array.isArray(raw.region_codes)
      ? raw.region_codes
      : [];
  const regionDisplayNames: Record<string, string> = {};
  for (const item of rawRegions) {
    if (typeof item === 'string') {
      addRegion(item);
    } else {
      const itemRec = asRecord(item);
      if (!itemRec) continue;
      const code = firstString(itemRec, ['code', 'region', 'region_code', 'id']);
      const name = firstString(itemRec, ['name', 'region_name', 'label']);
      addRegion(code);
      if (code && name && !regionNames[code]) regionDisplayNames[code] = name;
    }
  }
  Object.assign(regionNames, { ...regionDisplayNames, ...regionNames });

  const cellList: AccountHeatmapCell[] = Array.isArray(raw.cells)
    ? (raw.cells
        .map((item) => asRecord(item))
        .filter((item): item is Record<string, unknown> => Boolean(item)) as unknown as AccountHeatmapCell[])
    : [];
  const cellMap = new Map<string, AccountHeatmapCell>();
  for (const cell of cellList) {
    const hour = cellHour(cell);
    const code = cellRegion(cell);
    if (hour === undefined || !code) continue;
    cellMap.set(`${code}|${hour}`, cell);
    addRegion(code);
    const name = firstString(cell as unknown as Record<string, unknown>, ['region_name', 'regionName']);
    if (name && !regionNames[code]) regionNames[code] = name;
  }

  let rates: number[][] | undefined;
  for (const candidate of [raw.hit_rate_matrix, raw.matrix, raw.heatmap]) {
    if (isMatrix(candidate)) {
      rates = candidate;
      break;
    }
  }
  let attemptsRows: number[][] | undefined;
  for (const candidate of [raw.attempts_matrix, raw.sample_matrix, raw.samples]) {
    if (isMatrix(candidate)) {
      attemptsRows = candidate;
      break;
    }
  }
  const hitsRows = isMatrix(raw.hits_matrix) ? raw.hits_matrix : undefined;

  const hoursRaw = Array.isArray(raw.hours_utc)
    ? raw.hours_utc
    : Array.isArray(raw.hours)
      ? raw.hours
      : [];

  let hours: number[] = [];
  if (rates && rates.length > 0) {
    hours = rates.map((_, index) => toNumber(hoursRaw[index]) ?? index);
    const maxCols = Math.max(
      regions.length,
      ...rates.map((row) => (Array.isArray(row) ? row.length : 0)),
      ...(attemptsRows || []).map((row) => (Array.isArray(row) ? row.length : 0)),
    );
    while (regions.length < maxCols) addRegion(`区域 ${regions.length + 1}`);
  } else if (cellMap.size > 0) {
    const hourSet = new Set<number>();
    for (const cell of cellMap.values()) {
      const hour = cellHour(cell);
      if (hour !== undefined) hourSet.add(hour);
    }
    hours = Array.from(hourSet).sort((a, b) => a - b);
    if (regions.length === 0) {
      return null;
    }
    rates = hours.map((hour) =>
      regions.map((code) => {
        const cell = cellMap.get(`${code}|${hour}`);
        return cell ? cellRate(cell) ?? 0 : 0;
      }),
    );
  } else {
    if (regions.length === 0) return null;
    hours = Array.from({ length: 24 }, (_, index) => toNumber(hoursRaw[index]) ?? index);
    rates = hours.map(() => regions.map(() => 0));
  }

  if (regions.length === 0) return null;

  const attempts: Array<Array<number | undefined>> = hours.map((hour, rowIndex) =>
    regions.map((code, colIndex) => {
      const fromMatrix = matrixCell(attemptsRows, rowIndex, colIndex);
      if (fromMatrix !== undefined) return fromMatrix;
      const cell = cellMap.get(`${code}|${hour}`);
      return cell ? firstNumber(cell as unknown as Record<string, unknown>, ['attempts', 'total', 'samples']) : undefined;
    }),
  );

  const hits: Array<Array<number | undefined>> = hours.map((hour, rowIndex) =>
    regions.map((code, colIndex) => {
      const fromMatrix = matrixCell(hitsRows, rowIndex, colIndex);
      if (fromMatrix !== undefined) return fromMatrix;
      const cell = cellMap.get(`${code}|${hour}`);
      const cellHits = cell
        ? firstNumber(cell as unknown as Record<string, unknown>, ['hits', 'success', 'successes'])
        : undefined;
      if (cellHits !== undefined) return cellHits;
      const attemptCount = attempts[rowIndex][colIndex];
      const rate = clampRate(rates?.[rowIndex]?.[colIndex] ?? 0);
      if (attemptCount !== undefined) return Math.round(rate * attemptCount);
      return undefined;
    }),
  );

  const normalizedRates = rates.map((row) => row.map((value) => clampRate(toNumber(value) ?? 0)));
  const totalAttempts = firstNumber(raw, ['total_attempts', 'total_samples']);
  const totalHits = firstNumber(raw, ['total_hits', 'total_successes']);
  const rawOverall = firstNumber(raw, ['overall_hit_rate', 'overall_rate', 'hit_rate']);

  return {
    regions,
    regionNames,
    hours,
    rates: normalizedRates,
    attempts,
    hits,
    totalAttempts,
    totalHits,
    overallRate: rawOverall !== undefined ? clampRate(rawOverall) : undefined,
  };
}

function parseTopSlot(raw: unknown): TopSlot | null {
  const rec = asRecord(raw);
  if (!rec) return null;
  const hour = firstNumber(rec, ['hour_utc', 'hour', 'hourUtc']);
  const regionCode = firstString(rec, ['region_code', 'region', 'regionCode']) || '';
  if (hour === undefined && !regionCode) return null;
  const cell = rec as unknown as AccountHeatmapCell;
  return {
    hourUtc: hour,
    regionCode: regionCode || '未知区域',
    regionName: firstString(rec, ['region_name', 'regionName']),
    gpuTier: firstString(rec, ['gpu_tier', 'gpuTier', 'gpu', 'tier']),
    hits: firstNumber(rec, ['hits', 'success', 'successes']),
    attempts: firstNumber(rec, ['attempts', 'total', 'samples']),
    rate: cellRate(cell),
  };
}

function deriveTopSlots(view: HeatmapView | null): TopSlot[] {
  if (!view) return [];
  const rows: TopSlot[] = [];
  view.hours.forEach((hour, rowIndex) => {
    view.regions.forEach((code, colIndex) => {
      const attempts = view.attempts[rowIndex]?.[colIndex];
      const rate = view.rates[rowIndex]?.[colIndex] ?? 0;
      if (!attempts || attempts <= 0) return;
      rows.push({
        hourUtc: hour,
        regionCode: code,
        regionName: view.regionNames[code],
        attempts,
        hits: view.hits[rowIndex]?.[colIndex] ?? Math.round(rate * attempts),
        rate,
      });
    });
  });
  return rows.sort((a, b) => (b.rate ?? 0) - (a.rate ?? 0) || (b.attempts ?? 0) - (a.attempts ?? 0)).slice(0, 5);
}

function heatCellClass(rate: number, attempts?: number): string {
  if (attempts === 0 || (attempts === undefined && rate <= 0)) {
    return 'bg-[var(--bg-surface-2)] text-[var(--text-muted)]';
  }
  if (rate <= 0.001) return 'bg-slate-500/10 text-slate-500 dark:text-slate-400';
  if (rate < 0.1) return 'bg-rose-500/20 text-rose-700 dark:text-rose-300';
  if (rate < 0.25) return 'bg-orange-500/25 text-orange-700 dark:text-orange-300';
  if (rate < 0.45) return 'bg-amber-500/30 text-amber-800 dark:text-amber-200';
  if (rate < 0.65) return 'bg-emerald-500/35 text-emerald-800 dark:text-emerald-200';
  if (rate < 0.8) return 'bg-emerald-500/55 text-emerald-900 dark:text-emerald-50';
  return 'bg-emerald-600/80 text-white';
}

function localHour(utcHour?: number): string {
  if (utcHour === undefined || !Number.isFinite(utcHour)) return '—';
  const date = new Date(Date.UTC(2020, 0, 1, utcHour, 0, 0));
  const hour = date.getHours();
  const minutes = date.getMinutes();
  return `${String(hour).padStart(2, '0')}:${String(minutes).padStart(2, '0')}`;
}

export function AccountHealthHeatmap({ onToast, refreshKey }: AccountHealthHeatmapProps) {
  const [data, setData] = useState<AccountHealthHeatmapData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [nonce, setNonce] = useState(0);
  const toastRef = useRef(onToast);
  toastRef.current = onToast;

  const load = useCallback(async (manual = false) => {
    setLoading(true);
    try {
      const raw = await apiFetch<unknown>('/api/accounts/health-matrix');
      const outer = asRecord(raw) || {};
      const payload = (asRecord(outer.data) || outer) as AccountHealthHeatmapData;
      if (!payload || typeof payload !== 'object') {
        throw new Error('健康度接口返回格式异常');
      }
      setData(payload);
      setError('');
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      setError(message);
      if (manual) toastRef.current?.(`加载账号健康度失败：${message}`, 'err');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(false);
  }, [load, refreshKey, nonce]);

  const accounts = useMemo(() => (data ? normalizeAccounts(data.accounts) : []), [data]);

  const summary = useMemo(() => {
    const rec = asRecord(data?.summary) || asRecord(data?.global) || {};
    const riskSource = asRecord(rec.risk_counts) || asRecord(data?.risk_counts) || {};
    let healthy = 0;
    let warn = 0;
    let critical = 0;
    for (const account of accounts) {
      const risk = normalizeRisk(firstString(account as unknown as Record<string, unknown>, ['risk_level', 'risk']));
      if (risk === 'healthy') healthy += 1;
      else if (risk === 'warn') warn += 1;
      else if (risk === 'critical') critical += 1;
    }
    const scoreSum = accounts.reduce(
      (sum, account) => sum + (firstNumber(account as unknown as Record<string, unknown>, ['health_score', 'score']) ?? 0),
      0,
    );
    const cuSum = accounts.reduce(
      (sum, account) => sum + (firstNumber(account as unknown as Record<string, unknown>, ['cu_balance', 'cu']) ?? 0),
      0,
    );
    const activeSum = accounts.reduce(
      (sum, account) => sum + (firstNumber(account as unknown as Record<string, unknown>, ['active_runtime_count', 'active_runtimes']) ?? 0),
      0,
    );
    const cooldownCount = accounts.filter(
      (account) => (firstNumber(account as unknown as Record<string, unknown>, ['cooldown_remaining_sec', 'cooldown_seconds']) ?? 0) > 0,
    ).length;
    const oauthSoonCount = accounts.filter((account) => {
      const days = firstNumber(account as unknown as Record<string, unknown>, ['oauth_days_remaining', 'oauth_days_left']);
      return days !== undefined && days > 0 && days <= 7;
    }).length;
    const batchSoonCount = accounts.filter((account) => {
      const days = firstNumber(account as unknown as Record<string, unknown>, ['earliest_batch_expiry_days']);
      return days !== undefined && days >= 0 && days <= 7;
    }).length;

    return {
      totalAccounts: accounts.length || (firstNumber(rec, ['total_accounts']) ?? 0),
      healthy: firstNumber(rec, ['healthy_accounts']) ?? firstNumber(riskSource, ['healthy']) ?? healthy,
      warn: firstNumber(rec, ['warn_accounts']) ?? firstNumber(riskSource, ['warn', 'warning']) ?? warn,
      critical: firstNumber(rec, ['critical_accounts']) ?? firstNumber(riskSource, ['critical']) ?? critical,
      averageScore:
        firstNumber(rec, ['average_health_score', 'avg_score']) ?? (accounts.length > 0 ? scoreSum / accounts.length : undefined),
      totalCu: firstNumber(rec, ['total_cu_balance', 'total_cu']) ?? cuSum,
      activeRuntimes: firstNumber(rec, ['active_runtime_count', 'active_runtimes']) ?? activeSum,
      cooldownAccounts: firstNumber(rec, ['cooldown_accounts']) ?? cooldownCount,
      oauthExpiring: firstNumber(rec, ['oauth_expiring_7d', 'oauth_expiring_7_days']) ?? oauthSoonCount,
      expiringBatches: firstNumber(rec, ['expiring_batches_7d', 'expiring_batches_7_days']) ?? batchSoonCount,
      suggestions: firstStringArray(rec, ['suggestions', 'advice', 'tips']),
    };
  }, [accounts, data]);

  const heatmap = useMemo(() => {
    const raw = asRecord(data?.heatmap);
    return parseHeatmap(raw);
  }, [data]);

  const topSlots = useMemo(() => {
    const rawList = data?.top_slots ?? asRecord(data?.heatmap)?.top5 ?? asRecord(data?.heatmap)?.recommendations;
    const parsed = Array.isArray(rawList)
      ? rawList.map(parseTopSlot).filter((item): item is TopSlot => Boolean(item))
      : [];
    return parsed.length > 0 ? parsed.slice(0, 5) : deriveTopSlots(heatmap);
  }, [data, heatmap]);

  const highlighted = useMemo(() => {
    const keys = new Set<string>();
    for (const slot of topSlots) {
      if (slot.hourUtc !== undefined && slot.regionCode) keys.add(`${slot.regionCode}|${slot.hourUtc}`);
    }
    return keys;
  }, [topSlots]);

  const generatedAt = data?.generated_at || firstString(asRecord(data?.summary), ['generated_at', 'updated_at']);

  if (loading && !data) {
    return (
      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-8 text-center">
        <RefreshCw className="mx-auto mb-3 h-6 w-6 animate-spin text-sky-500" />
        <p className="text-sm text-[var(--text-secondary)]">正在加载账号健康度与出卡热力图…</p>
      </div>
    );
  }

  if (!data && error) {
    return (
      <div className="rounded-xl border border-rose-500/30 bg-rose-500/5 p-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-sm text-rose-600 dark:text-rose-300">
            <AlertTriangle className="h-4 w-4" />
            加载账号健康度失败：{error}
          </div>
          <button
            type="button"
            onClick={() => setNonce((value) => value + 1)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/30 px-3 py-1.5 text-xs font-medium text-rose-600 transition hover:bg-rose-500/10 dark:text-rose-300"
          >
            <RefreshCw className="h-3.5 w-3.5" /> 重试
          </button>
        </div>
      </div>
    );
  }

  const scoreMeta = (score: number | undefined) =>
    score === undefined ? RISK_META.unknown : score >= 80 ? RISK_META.healthy : score >= 55 ? RISK_META.warn : RISK_META.critical;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <HeartPulse className="h-5 w-5 text-rose-500" />
            <h3 className="text-base font-semibold text-[var(--text-primary)]">账号健康度与出卡热力图</h3>
          </div>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            综合 24h 限流/失败、冷却、OAuth 有效期与 CU 余额评分；热力图统计各 UTC 时段 × 区域的出卡命中率。
            {generatedAt ? ` 更新于 ${formatTimeShort(generatedAt)}。` : ''}
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            void load(true);
          }}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition hover:border-sky-500/40 hover:text-sky-600 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} /> 刷新
        </button>
      </div>

      {error && data ? (
        <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
          <span>刷新失败：{error}</span>
          <button type="button" onClick={() => setNonce((value) => value + 1)} className="font-medium underline underline-offset-2">
            重试
          </button>
        </div>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span>平均健康分</span>
            <Activity className="h-3.5 w-3.5 text-sky-500" />
          </div>
          <div className="mt-1.5 flex items-baseline gap-1">
            <span className="text-2xl font-semibold tabular-nums text-[var(--text-primary)]">
              {formatNumber(summary.averageScore)}
            </span>
            <span className="text-xs text-[var(--text-muted)]">/ 100</span>
          </div>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--bg-surface-2)]">
            <div
              className={`h-full rounded-full ${scoreMeta(summary.averageScore).bar}`}
              style={{ width: `${Math.max(0, Math.min(100, summary.averageScore ?? 0))}%` }}
            />
          </div>
        </div>

        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span>账号风险分布</span>
            <span>{summary.totalAccounts} 个账号</span>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 font-medium text-emerald-700 dark:text-emerald-300">
              <CheckCircle2 className="h-3 w-3" /> 健康 {summary.healthy}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 font-medium text-amber-700 dark:text-amber-300">
              <AlertTriangle className="h-3 w-3" /> 关注 {summary.warn}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 font-medium text-rose-700 dark:text-rose-300">
              <AlertTriangle className="h-3 w-3" /> 严重 {summary.critical}
            </span>
          </div>
        </div>

        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span>账号总 CU 余额</span>
            <TrendingUp className="h-3.5 w-3.5 text-emerald-500" />
          </div>
          <div className="mt-1.5 text-2xl font-semibold tabular-nums text-[var(--text-primary)]">
            {formatNumber(summary.totalCu, 2)}
          </div>
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">活跃算力卡 {summary.activeRuntimes} 张</div>
        </div>

        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span>冷却中的账号</span>
            <Clock className="h-3.5 w-3.5 text-amber-500" />
          </div>
          <div className="mt-1.5 text-2xl font-semibold tabular-nums text-[var(--text-primary)]">
            {summary.cooldownAccounts}
          </div>
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">优先切换到健康账号参与抢卡</div>
        </div>

        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3.5">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">
            <span>7 天内到期</span>
            <AlertTriangle className="h-3.5 w-3.5 text-rose-500" />
          </div>
          <div className="mt-1.5 flex items-baseline gap-2">
            <span className="text-2xl font-semibold tabular-nums text-[var(--text-primary)]">{summary.oauthExpiring}</span>
            <span className="text-xs text-[var(--text-muted)]">OAuth</span>
          </div>
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">CU 批次 {summary.expiringBatches} 个待到期</div>
        </div>
      </div>

      {summary.suggestions.length > 0 ? (
        <div className="rounded-xl border border-sky-500/25 bg-sky-500/5 p-4">
          <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
            <Lightbulb className="h-4 w-4 text-amber-500" /> 优化建议
          </div>
          <ul className="space-y-1.5">
            {summary.suggestions.map((suggestion, index) => (
              <li key={`${index}-${suggestion}`} className="flex items-start gap-2 text-xs leading-relaxed text-[var(--text-secondary)]">
                <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-sky-500" />
                <span>{suggestion}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h4 className="text-sm font-semibold text-[var(--text-primary)]">账号健康度矩阵</h4>
            <p className="mt-0.5 text-[11px] text-[var(--text-muted)]">健康分、风险等级、24h 限流/失败、冷却倒计时、OAuth 剩余天数与逐账号优化建议</p>
          </div>
          <span className="text-[11px] text-[var(--text-muted)]">共 {accounts.length} 个账号</span>
        </div>

        {accounts.length === 0 ? (
          <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-4 py-8 text-center text-xs text-[var(--text-muted)]">
            暂无账号数据。导入 Google 账号后，这里会展示每个账号的健康分与风险建议。
          </div>
        ) : (
          <div className="grid gap-3 md:grid-cols-2">
            {accounts.map((account, index) => {
              const rec = account as unknown as Record<string, unknown>;
              const alias = firstString(rec, ['alias', 'account_alias', 'name', 'email', 'account_id', 'id']) || `账号 ${index + 1}`;
              const email = firstString(rec, ['email']);
              const status = firstString(rec, ['status', 'state']) || 'active';
              const healthScore = firstNumber(rec, ['health_score', 'score']);
              const riskKey = normalizeRisk(firstString(rec, ['risk_level', 'risk']));
              const risk = RISK_META[riskKey];
              const scoreLook = scoreMeta(healthScore);
              const rate429 = firstNumber(rec, ['rate_limit_count_24h', 'rate_limit_24h', 'rate_limit_count', 'bans_24h']) ?? 0;
              const failCount = firstNumber(rec, ['fail_count_24h', 'fail_24h', 'fail_count', 'failures_24h']) ?? 0;
              const cooldown = firstNumber(rec, ['cooldown_remaining_sec', 'cooldown_seconds', 'cooldown_sec']) ?? 0;
              const oauthDays = firstNumber(rec, ['oauth_days_remaining', 'oauth_days_left', 'days_to_expire']);
              const cu = firstNumber(rec, ['cu_balance', 'cu']);
              const activeRuntimes = firstNumber(rec, ['active_runtime_count', 'active_runtimes']) ?? 0;
              const consecutive = firstNumber(rec, ['consecutive_failures']) ?? 0;
              const suggestionsRaw = rec.suggestions ?? rec.advice ?? rec.tips;
              const suggestions = Array.isArray(suggestionsRaw)
                ? suggestionsRaw.filter((s): s is string => typeof s === 'string' && s.trim() !== '')
                : typeof suggestionsRaw === 'string' && suggestionsRaw.trim()
                  ? [suggestionsRaw.trim()]
                  : [];
              const scoreWidth = Math.max(0, Math.min(100, healthScore ?? 0));
              const key = firstString(rec, ['account_id', 'id']) || `${alias}-${index}`;

              return (
                <div key={key} className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3.5">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className={`h-2 w-2 rounded-full ${risk.dot}`} />
                        <span className="truncate text-sm font-semibold text-[var(--text-primary)]" title={alias}>
                          {alias}
                        </span>
                        {status !== 'active' ? (
                          <span className="rounded-full border border-slate-500/30 bg-slate-500/10 px-1.5 py-0.5 text-[10px] font-medium text-slate-600 dark:text-slate-300">
                            {status}
                          </span>
                        ) : null}
                      </div>
                      {email && email !== alias ? (
                        <div className="mt-0.5 truncate text-[11px] text-[var(--text-muted)]" title={email}>
                          {email}
                        </div>
                      ) : null}
                    </div>
                    <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${risk.badge}`}>
                      {risk.label} · {healthScore !== undefined ? `${healthScore} 分` : '未知'}
                    </span>
                  </div>

                  <div className="mt-2.5 h-2 overflow-hidden rounded-full bg-[var(--bg-card)]">
                    <div
                      className={`h-full rounded-full transition-all ${scoreLook.bar}`}
                      style={{ width: `${scoreWidth}%` }}
                    />
                  </div>

                  <div className="mt-3 grid grid-cols-2 gap-2 text-xs">
                    <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-2.5 py-2">
                      <div className="text-[10px] text-[var(--text-muted)]">24h 429 限流</div>
                      <div className={`mt-0.5 font-semibold tabular-nums ${rate429 > 0 ? 'text-rose-600 dark:text-rose-300' : 'text-[var(--text-primary)]'}`}>
                        {rate429} 次
                      </div>
                    </div>
                    <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-2.5 py-2">
                      <div className="text-[10px] text-[var(--text-muted)]">24h 失败</div>
                      <div className={`mt-0.5 font-semibold tabular-nums ${failCount > 0 ? 'text-amber-600 dark:text-amber-300' : 'text-[var(--text-primary)]'}`}>
                        {failCount} 次
                      </div>
                    </div>
                    <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-2.5 py-2">
                      <div className="text-[10px] text-[var(--text-muted)]">限流冷却</div>
                      <div className={`mt-0.5 font-semibold tabular-nums ${cooldown > 0 ? 'text-amber-600 dark:text-amber-300' : 'text-emerald-600 dark:text-emerald-300'}`}>
                        {formatDuration(cooldown)}
                      </div>
                    </div>
                    <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] px-2.5 py-2">
                      <div className="text-[10px] text-[var(--text-muted)]">OAuth 剩余</div>
                      <div
                        className={`mt-0.5 font-semibold tabular-nums ${
                          oauthDays === undefined ? 'text-[var(--text-muted)]' : oauthDays <= 3 ? 'text-rose-600 dark:text-rose-300' : oauthDays <= 7 ? 'text-amber-600 dark:text-amber-300' : 'text-emerald-600 dark:text-emerald-300'
                        }`}
                      >
                        {formatOauthDays(oauthDays)}
                      </div>
                    </div>
                  </div>

                  <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--text-muted)]">
                    <span>CU 余额 <b className="font-semibold text-[var(--text-secondary)]">{formatNumber(cu, 2)}</b></span>
                    <span>活跃卡 <b className="font-semibold text-[var(--text-secondary)]">{activeRuntimes}</b></span>
                    {consecutive > 0 ? <span className="text-rose-600 dark:text-rose-300">连续失败 {consecutive} 次</span> : null}
                  </div>

                  {suggestions.length > 0 ? (
                    <div className="mt-3 rounded-lg border border-amber-500/20 bg-amber-500/5 px-2.5 py-2">
                      <div className="mb-1 flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-300">
                        <Lightbulb className="h-3 w-3" /> 优化建议
                      </div>
                      <ul className="space-y-1">
                        {suggestions.map((suggestion, sIndex) => (
                          <li key={`${sIndex}-${suggestion}`} className="flex items-start gap-1.5 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                            <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-amber-500" />
                            <span>{suggestion}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4">
        <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
          <div>
            <h4 className="flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
              <Clock className="h-4 w-4 text-sky-500" /> 24h × 区域出卡命中率热力图
            </h4>
            <p className="mt-0.5 text-[11px] text-[var(--text-muted)]">
              行为 UTC 时段，列为出卡区域（悬停单元格查看区域名称、命中次数与尝试次数）；带描边的格子来自 Top5 推荐。
            </p>
          </div>
          {heatmap ? (
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-muted)]">
              {heatmap.totalAttempts !== undefined ? <span>总尝试 <b className="text-[var(--text-secondary)]">{heatmap.totalAttempts}</b></span> : null}
              {heatmap.totalHits !== undefined ? <span>总命中 <b className="text-[var(--text-secondary)]">{heatmap.totalHits}</b></span> : null}
              {heatmap.overallRate !== undefined ? <span>整体命中率 <b className="text-[var(--text-secondary)]">{Math.round(heatmap.overallRate * 1000) / 10}%</b></span> : null}
            </div>
          ) : null}
        </div>

        {!heatmap || heatmap.hours.length === 0 ? (
          <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-4 py-8 text-center text-xs text-[var(--text-muted)]">
            暂无出卡历史样本。完成抢卡尝试后，这里会按 UTC 时段与区域展示命中率热力图。
          </div>
        ) : (
          <>
            <div className="overflow-x-auto rounded-lg border border-[var(--border-subtle)]">
              <table className="w-full min-w-max border-separate border-spacing-0 text-[11px]">
                <thead>
                  <tr>
                    <th className="sticky left-0 top-0 z-20 border-b border-r border-[var(--border-subtle)] bg-[var(--bg-card)] px-2 py-2 text-left font-medium text-[var(--text-muted)]">
                      UTC 时段
                    </th>
                    {heatmap.regions.map((code) => (
                      <th
                        key={code}
                        title={heatmap.regionNames[code] ? `${heatmap.regionNames[code]} (${code})` : code}
                        className="sticky top-0 z-10 min-w-[48px] border-b border-[var(--border-subtle)] bg-[var(--bg-card)] px-1 py-2 text-center font-semibold text-[var(--text-secondary)]"
                      >
                        {code}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {heatmap.hours.map((hour, rowIndex) => (
                    <tr key={hour}>
                      <th className="sticky left-0 z-10 border-b border-r border-[var(--border-subtle)] bg-[var(--bg-card)] px-2 py-1.5 text-left font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                        {String(hour).padStart(2, '0')}:00
                      </th>
                      {heatmap.regions.map((code, colIndex) => {
                        const rate = heatmap.rates[rowIndex]?.[colIndex] ?? 0;
                        const attempts = heatmap.attempts[rowIndex]?.[colIndex];
                        const hits = heatmap.hits[rowIndex]?.[colIndex];
                        const hasSample = attempts !== undefined ? attempts > 0 : rate > 0;
                        const isTop = highlighted.has(`${code}|${hour}`);
                        const regionName = heatmap.regionNames[code] || code;
                        const tip = hasSample
                          ? `UTC ${String(hour).padStart(2, '0')}:00 · ${regionName} (${code}) · 命中 ${hits ?? '—'}/${attempts ?? '—'} · 命中率 ${(rate * 100).toFixed(1)}%`
                          : `UTC ${String(hour).padStart(2, '0')}:00 · ${regionName} (${code}) · 暂无样本`;
                        return (
                          <td key={code} className="border-b border-[var(--border-subtle)] p-0.5 text-center">
                            <div
                              title={tip}
                              className={`flex h-7 min-w-[46px] items-center justify-center rounded-[4px] px-1 text-[10px] font-semibold tabular-nums transition ${heatCellClass(rate, attempts)} ${
                                isTop ? 'ring-2 ring-inset ring-sky-500 ring-offset-0' : ''
                              }`}
                            >
                              {hasSample ? `${Math.round(rate * 100)}%` : '–'}
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[10px] text-[var(--text-muted)]">
              <span>命中率：</span>
              <span className="inline-flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-slate-500/15" />无样本 / 0%</span>
              <span className="inline-flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-rose-500/25" />&lt;10%</span>
              <span className="inline-flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-amber-500/40" />10%–45%</span>
              <span className="inline-flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-emerald-500/45" />45%–65%</span>
              <span className="inline-flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-emerald-500/65" />65%–80%</span>
              <span className="inline-flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm bg-emerald-600/80" />≥80%</span>
              <span className="inline-flex items-center gap-1"><i className="h-2.5 w-2.5 rounded-sm ring-2 ring-sky-500" />Top5 推荐</span>
            </div>
          </>
        )}

        <div className="mt-5">
          <div className="mb-2.5 flex items-center justify-between gap-2">
            <h4 className="text-sm font-semibold text-[var(--text-primary)]">Top5 推荐出卡时段</h4>
            <span className="text-[11px] text-[var(--text-muted)]">按历史命中率排序</span>
          </div>
          {topSlots.length === 0 ? (
            <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-4 py-5 text-center text-xs text-[var(--text-muted)]">
              暂无足够的出卡样本生成推荐时段。
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
              {topSlots.map((slot, index) => {
                const ratePct = slot.rate !== undefined ? Math.round(slot.rate * 1000) / 10 : undefined;
                return (
                  <div
                    key={`${slot.regionCode}-${slot.hourUtc ?? index}-${index}`}
                    className={`rounded-xl border p-3 ${
                      index === 0
                        ? 'border-sky-500/50 bg-sky-500/5 shadow-sm'
                        : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={`inline-flex h-5 min-w-[30px] items-center justify-center rounded-full px-1.5 text-[10px] font-bold ${
                          index === 0 ? 'bg-sky-500 text-white' : 'bg-[var(--bg-card)] text-[var(--text-secondary)]'
                        }`}
                      >
                        TOP {index + 1}
                      </span>
                      {slot.gpuTier ? (
                        <span className="truncate rounded-full border border-[var(--border-subtle)] bg-[var(--bg-card)] px-1.5 py-0.5 text-[10px] text-[var(--text-secondary)]" title={slot.gpuTier}>
                          {slot.gpuTier}
                        </span>
                      ) : null}
                    </div>
                    <div className="mt-2.5 flex items-baseline gap-1">
                      <span className="text-2xl font-semibold tabular-nums text-[var(--text-primary)]">
                        {ratePct !== undefined ? `${ratePct}%` : '—'}
                      </span>
                      <span className="text-[10px] text-[var(--text-muted)]">历史命中率</span>
                    </div>
                    <div className="mt-2 space-y-1 text-[11px] text-[var(--text-secondary)]">
                      <div className="font-medium">
                        UTC {slot.hourUtc !== undefined ? `${String(slot.hourUtc).padStart(2, '0')}:00` : '—'}
                        {slot.hourUtc !== undefined ? <span className="ml-1.5 text-[var(--text-muted)]">本地 {localHour(slot.hourUtc)}</span> : null}
                      </div>
                      <div className="truncate" title={slot.regionName ? `${slot.regionName} (${slot.regionCode})` : slot.regionCode}>
                        {slot.regionName || slot.regionCode}
                        {slot.regionName && slot.regionCode !== slot.regionName ? (
                          <span className="ml-1 text-[var(--text-muted)]">({slot.regionCode})</span>
                        ) : null}
                      </div>
                      <div className="text-[10px] text-[var(--text-muted)]">
                        命中 {slot.hits ?? '—'} / 尝试 {slot.attempts ?? '—'}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export default AccountHealthHeatmap;
