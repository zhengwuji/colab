import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  Copy,
  Download,
  Eye,
  FileWarning,
  Layers,
  ListChecks,
  Loader2,
  Package,
  Play,
  Plus,
  RefreshCw,
  Save,
  ShieldCheck,
  Square,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { apiFetch, formatTimeShort } from '../../api';
import type {
  NotebookPresetItem,
  NotebookQueueDraftItem,
  NotebookQueueJob,
  NotebookQueueStepResult,
  RuntimeItem,
} from '../../types';

export interface CurrentNotebookParam {
  cell_index: number;
  name: string;
  value: string | number | boolean;
}

interface NotebookOption {
  id: string;
  name?: string;
  filename?: string;
}

interface Props {
  notebookId: string;
  currentParams: CurrentNotebookParam[];
  notebooks: NotebookOption[];
  runtimes: RuntimeItem[];
  initialRuntimeId?: string;
  onToast?: (message: string, tone?: 'ok' | 'err') => void;
  onApplied?: () => void | Promise<void>;
  refreshKey?: string | number;
}

interface QueueState {
  running: boolean;
  worker_alive: boolean;
  active_job_id: string | null;
  active_job: NotebookQueueJob | null;
  jobs: NotebookQueueJob[];
  counts: Record<string, number>;
  total: number;
  updated_at?: string;
}

interface DraftRow {
  key: string;
  notebookId: string;
  presetId: string;
}

interface PresetListResponse {
  presets?: NotebookPresetItem[];
}

interface PresetPreviewChange {
  cell_index: number;
  name: string;
  type: string;
  value_hidden: boolean;
  old_value?: unknown;
  new_value?: unknown;
}

interface PresetPreviewResult {
  notebook_id: string;
  preset_id: string;
  preset_name: string;
  revision: string;
  can_apply: boolean;
  changes: PresetPreviewChange[];
  changed_count: number;
  unchanged_count: number;
  missing: Array<{ name: string; cell_index?: number | null; code: string }>;
  ambiguous: Array<{ name: string; cell_indices: number[]; code: string }>;
  invalid: Array<{ name: string; cell_index?: number | null; code: string; message?: string }>;
  missing_count: number;
  ambiguous_count: number;
  invalid_count: number;
}

interface QueuePreflightIssue {
  index?: number | null;
  code: string;
  field?: string;
  cell_indices?: number[];
  severity: 'error' | 'warning';
  message: string;
}

interface QueuePreflightResult {
  ok: boolean;
  plan_revision: string;
  runtime_id: string;
  mode: string;
  issues: QueuePreflightIssue[];
  errors: QueuePreflightIssue[];
  warnings: QueuePreflightIssue[];
  steps: Array<{
    index: number;
    notebook_id: string;
    preset_id?: string | null;
    changed_count: number;
    ok: boolean;
    errors: QueuePreflightIssue[];
    warnings: QueuePreflightIssue[];
  }>;
}

interface QueueJobReport {
  app_version: string;
  job_status: string;
  mode: string;
  total_steps: number;
  elapsed_sec: number;
  error_code?: string | null;
  error_suggestion?: string | null;
  steps: Array<{
    step: number;
    notebook_alias: string;
    status: string;
    elapsed_sec: number;
    mode: string;
    error_code?: string | null;
    suggestion?: string | null;
  }>;
  markdown: string;
}

const EMPTY_QUEUE: QueueState = {
  running: false,
  worker_alive: false,
  active_job_id: null,
  active_job: null,
  jobs: [],
  counts: {},
  total: 0,
};

const STATUS_LABEL: Record<string, string> = {
  queued: '排队中',
  running: '执行中',
  completed: '已完成',
  partial: '部分完成',
  failed: '失败',
  stopped: '已停止',
  skipped: '已跳过',
  pending: '等待中',
  idle: '空闲',
};

const STATUS_STYLE: Record<string, string> = {
  queued: 'border-slate-500/25 bg-slate-500/10 text-slate-500 dark:text-slate-300',
  running: 'border-sky-500/30 bg-sky-500/10 text-sky-600 dark:text-sky-400',
  completed: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400',
  partial: 'border-amber-500/30 bg-amber-500/10 text-amber-600 dark:text-amber-400',
  failed: 'border-red-500/30 bg-red-500/10 text-red-500',
  stopped: 'border-slate-500/25 bg-slate-500/10 text-slate-500 dark:text-slate-300',
  skipped: 'border-slate-500/25 bg-slate-500/10 text-slate-500 dark:text-slate-300',
};

const DONE_STEP_STATUSES = new Set(['completed', 'partial', 'failed', 'stopped', 'skipped']);

let draftSeq = 0;
function newDraftRow(notebookId = ''): DraftRow {
  draftSeq += 1;
  return { key: `draft-${Date.now()}-${draftSeq}`, notebookId, presetId: '' };
}

function errText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function runtimeLabel(rt: RuntimeItem | undefined, fallbackId: string): string {
  if (!rt) return fallbackId;
  const alias = rt.account_alias || rt.account_id || rt.id;
  const extra = [rt.gpu_tier, rt.region_name || rt.region_code].filter(Boolean).join(' / ');
  return extra ? `${alias} · ${extra}` : alias;
}

function statusLabel(status?: string): string {
  if (!status) return '未知';
  return STATUS_LABEL[status] || status;
}

function statusStyle(status?: string): string {
  return STATUS_STYLE[status || ''] || 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-[var(--text-muted)]';
}

function formatBytes(bytes?: number | null): string {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return '0 B';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function formatValue(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (value === null || value === undefined) return 'null';
  if (typeof value === 'number') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function flattenPresetParams(params: unknown): Array<{ name: string; value: unknown }> {
  let source = params;
  if (typeof source === 'string') {
    try {
      source = JSON.parse(source);
    } catch {
      return [];
    }
  }
  if (Array.isArray(source)) {
    return source.map((raw, index) => {
      const item = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
      return {
        name: String(item.name ?? item.param ?? item.key ?? `param_${index + 1}`),
        value: item.value,
      };
    });
  }
  if (source && typeof source === 'object') {
    return Object.entries(source as Record<string, unknown>).map(([name, value]) => ({ name, value }));
  }
  return [];
}

function normalizeQueueResponse(res: unknown): QueueState {
  if (Array.isArray(res)) {
    const jobs = (res as NotebookQueueJob[]).slice();
    return { ...EMPTY_QUEUE, jobs, total: jobs.length };
  }
  const outer = (res && typeof res === 'object' ? res : {}) as Record<string, unknown>;
  const root =
    outer.queue && typeof outer.queue === 'object'
      ? (outer.queue as Record<string, unknown>)
      : outer;
  const jobs = Array.isArray(root.jobs) ? (root.jobs as NotebookQueueJob[]).slice() : [];
  const activeJob =
    root.active_job && typeof root.active_job === 'object' ? (root.active_job as NotebookQueueJob) : null;
  if (activeJob && activeJob.id && !jobs.some((j) => j.id === activeJob.id)) {
    jobs.unshift(activeJob);
  }
  const activeJobId =
    typeof root.active_job_id === 'string' && root.active_job_id
      ? root.active_job_id
      : activeJob?.id || null;
  const counts =
    root.counts && typeof root.counts === 'object' ? (root.counts as Record<string, number>) : {};
  return {
    running: Boolean(root.running) || jobs.some((j) => j.status === 'running'),
    worker_alive: Boolean(root.worker_alive),
    active_job_id: activeJobId,
    active_job: activeJob,
    jobs,
    counts,
    total: typeof root.total === 'number' ? root.total : jobs.length,
    updated_at: typeof root.updated_at === 'string' ? root.updated_at : undefined,
  };
}

export default function NotebookPresetsQueuePanel({
  notebookId,
  currentParams,
  notebooks,
  runtimes,
  initialRuntimeId,
  onToast,
  onApplied,
  refreshKey,
}: Props) {
  const [presets, setPresets] = useState<NotebookPresetItem[]>([]);
  const [presetsLoading, setPresetsLoading] = useState(false);
  const [presetsError, setPresetsError] = useState('');
  const [presetName, setPresetName] = useState('');
  const [presetDesc, setPresetDesc] = useState('');
  const [savingPreset, setSavingPreset] = useState(false);
  const [applyingId, setApplyingId] = useState('');
  const [deletingPresetId, setDeletingPresetId] = useState('');
  const [previewLoadingId, setPreviewLoadingId] = useState('');
  const [previewData, setPreviewData] = useState<PresetPreviewResult | null>(null);
  const [previewError, setPreviewError] = useState('');
  const [previewConflict, setPreviewConflict] = useState(false);

  const [presetCache, setPresetCache] = useState<Record<string, NotebookPresetItem[]>>({});
  const [cacheLoading, setCacheLoading] = useState<Record<string, boolean>>({});
  const loadingPresetRef = useRef<Set<string>>(new Set());

  const [queue, setQueue] = useState<QueueState>(EMPTY_QUEUE);
  const [queueLoading, setQueueLoading] = useState(true);
  const [queueError, setQueueError] = useState('');
  const [queueRefreshing, setQueueRefreshing] = useState(false);
  const [targetRuntimeId, setTargetRuntimeId] = useState(initialRuntimeId || '');
  const [draft, setDraft] = useState<DraftRow[]>(() => [newDraftRow(notebookId || '')]);
  const [autoZip, setAutoZip] = useState(true);
  const [notifyStep, setNotifyStep] = useState(true);
  const [preflightLoading, setPreflightLoading] = useState(false);
  const [preflight, setPreflight] = useState<QueuePreflightResult | null>(null);
  const [startingQueue, setStartingQueue] = useState(false);
  const [stoppingQueue, setStoppingQueue] = useState(false);
  const [deletingJobId, setDeletingJobId] = useState('');
  const [reportLoadingId, setReportLoadingId] = useState('');
  const [reportData, setReportData] = useState<{ jobId: string; report: QueueJobReport } | null>(null);
  const [notice, setNotice] = useState<{ text: string; tone: 'ok' | 'err' } | null>(null);

  const notify = useCallback(
    (message: string, tone: 'ok' | 'err' = 'ok') => {
      setNotice({ text: message, tone });
      onToast?.(message, tone);
    },
    [onToast],
  );

  const runningRuntimes = useMemo(
    () => runtimes.filter((rt) => String(rt.status || '').toLowerCase() === 'running'),
    [runtimes],
  );

  useEffect(() => {
    if (targetRuntimeId && runningRuntimes.some((rt) => rt.id === targetRuntimeId)) return;
    const preferred =
      initialRuntimeId && runningRuntimes.some((rt) => rt.id === initialRuntimeId)
        ? initialRuntimeId
        : runningRuntimes[0]?.id || '';
    if (preferred !== targetRuntimeId) setTargetRuntimeId(preferred);
  }, [runningRuntimes, initialRuntimeId, targetRuntimeId]);

  useEffect(() => {
    setDraft((rows) => {
      if (rows.length === 1 && !rows[0].notebookId && notebookId) {
        return [{ ...rows[0], notebookId }];
      }
      return rows;
    });
  }, [notebookId]);

  const fetchPresetsFor = useCallback(async (nbId: string): Promise<NotebookPresetItem[]> => {
    const res = await apiFetch<PresetListResponse | NotebookPresetItem[]>(
      `/api/notebooks/${encodeURIComponent(nbId)}/presets`,
    );
    if (Array.isArray(res)) return res;
    return res.presets || [];
  }, []);

  const loadPresets = useCallback(async () => {
    if (!notebookId) {
      setPresets([]);
      return;
    }
    setPresetsLoading(true);
    setPresetsError('');
    try {
      const list = await fetchPresetsFor(notebookId);
      setPresets(list);
      setPresetCache((prev) => ({ ...prev, [notebookId]: list }));
    } catch (e) {
      setPresetsError(errText(e));
    } finally {
      setPresetsLoading(false);
    }
  }, [notebookId, fetchPresetsFor]);

  useEffect(() => {
    setPresets([]);
    setPresetName('');
    setPresetDesc('');
    setPresetsError('');
    void loadPresets();
  }, [loadPresets, refreshKey]);

  const ensurePresets = useCallback(
    async (nbId: string) => {
      if (!nbId || nbId in presetCache || loadingPresetRef.current.has(nbId)) return;
      loadingPresetRef.current.add(nbId);
      setCacheLoading((prev) => ({ ...prev, [nbId]: true }));
      try {
        const list = await fetchPresetsFor(nbId);
        setPresetCache((prev) => ({ ...prev, [nbId]: list }));
      } catch (e) {
        setPresetCache((prev) => ({ ...prev, [nbId]: [] }));
        notify(`读取该剧本的预设失败：${errText(e)}`, 'err');
      } finally {
        loadingPresetRef.current.delete(nbId);
        setCacheLoading((prev) => ({ ...prev, [nbId]: false }));
      }
    },
    [presetCache, fetchPresetsFor, notify],
  );

  useEffect(() => {
    if (!notebookId) return;
    if (!(notebookId in presetCache)) void ensurePresets(notebookId);
  }, [notebookId, presetCache, ensurePresets]);

  const loadQueue = useCallback(async (showSpinner: boolean) => {
    if (showSpinner) setQueueRefreshing(true);
    try {
      const res = await apiFetch<unknown>('/api/notebooks/queue');
      setQueue(normalizeQueueResponse(res));
      setQueueError('');
    } catch (e) {
      if (showSpinner) setQueueError(errText(e));
    } finally {
      if (showSpinner) setQueueRefreshing(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const run = async (first: boolean) => {
      if (first) setQueueLoading(true);
      try {
        const res = await apiFetch<unknown>('/api/notebooks/queue');
        if (cancelled) return;
        setQueue(normalizeQueueResponse(res));
        setQueueError('');
      } catch (e) {
        if (cancelled) return;
        if (first) setQueueError(errText(e));
      } finally {
        if (!cancelled && first) setQueueLoading(false);
      }
    };
    void run(true);
    const timer = window.setInterval(() => {
      void run(false);
    }, 4000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [refreshKey]);

  const notebookMap = useMemo(() => {
    const map: Record<string, NotebookOption> = {};
    for (const nb of notebooks) map[nb.id] = nb;
    return map;
  }, [notebooks]);

  const runtimeMap = useMemo(() => {
    const map: Record<string, RuntimeItem> = {};
    for (const rt of runtimes) map[rt.id] = rt;
    return map;
  }, [runtimes]);

  const handleSavePreset = async () => {
    const name = presetName.trim();
    if (!name) {
      notify('请输入预设名称', 'err');
      return;
    }
    if (currentParams.length === 0) {
      notify('当前剧本没有可保存的 #@param 参数', 'err');
      return;
    }
    setSavingPreset(true);
    try {
      const body: Record<string, unknown> = {
        name,
        params: currentParams.map((p) => ({ cell_index: p.cell_index, name: p.name, value: p.value })),
      };
      if (presetDesc.trim()) body.description = presetDesc.trim();
      const res = await apiFetch<{ message?: string; preset?: NotebookPresetItem }>(
        `/api/notebooks/${encodeURIComponent(notebookId)}/presets`,
        { method: 'POST', body: JSON.stringify(body) },
      );
      notify(res.message || `已保存预设「${name}」（${currentParams.length} 个参数）`);
      setPresetName('');
      setPresetDesc('');
      await loadPresets();
    } catch (e) {
      notify(`保存预设失败：${errText(e)}`, 'err');
    } finally {
      setSavingPreset(false);
    }
  };

  const handlePreviewPreset = async (preset: NotebookPresetItem) => {
    setPreviewLoadingId(preset.id);
    setPreviewError('');
    setPreviewConflict(false);
    try {
      const res = await apiFetch<PresetPreviewResult>(
        `/api/notebooks/${encodeURIComponent(notebookId)}/presets/${encodeURIComponent(preset.id)}/preview`,
        { method: 'POST', body: JSON.stringify({}) },
      );
      setPreviewData(res);
    } catch (e) {
      notify(`预览预设差异失败：${errText(e)}`, 'err');
    } finally {
      setPreviewLoadingId('');
    }
  };

  const handleConfirmApplyPreview = async () => {
    if (!previewData || !previewData.can_apply) return;
    setApplyingId(previewData.preset_id);
    setPreviewError('');
    setPreviewConflict(false);
    try {
      const res = await apiFetch<{
        message?: string;
        changed_count?: number;
        applied?: number;
        preset_name?: string;
      }>(
        `/api/notebooks/${encodeURIComponent(notebookId)}/presets/${encodeURIComponent(previewData.preset_id)}/apply`,
        {
          method: 'POST',
          body: JSON.stringify({ expected_revision: previewData.revision }),
        },
      );
      const changed = res.changed_count ?? res.applied ?? previewData.changed_count;
      notify(res.message || `已应用预设「${previewData.preset_name}」，更新 ${changed} 项参数`);
      setPreviewData(null);
      await onApplied?.();
    } catch (e) {
      const status = (e as { status?: number }).status;
      if (status === 409) {
        setPreviewConflict(true);
        setPreviewError(errText(e) || '预设或剧本已发生变化，请重新预览后再确认');
      } else {
        setPreviewError(`应用预设失败：${errText(e)}`);
      }
      notify(`应用预设失败：${errText(e)}`, 'err');
    } finally {
      setApplyingId('');
    }
  };

  const handleApplyPreset = async (preset: NotebookPresetItem) => {
    await handlePreviewPreset(preset);
  };

  const handleDeletePreset = async (preset: NotebookPresetItem) => {
    if (!window.confirm(`确认删除预设「${preset.name}」？`)) return;
    setDeletingPresetId(preset.id);
    try {
      await apiFetch(`/api/notebooks/presets/${encodeURIComponent(preset.id)}`, { method: 'DELETE' });
      notify(`已删除预设「${preset.name}」`);
      setDraft((rows) =>
        rows.map((row) => (row.presetId === preset.id ? { ...row, presetId: '' } : row)),
      );
      setPreflight(null);
      if (previewData?.preset_id === preset.id) setPreviewData(null);
      await loadPresets();
    } catch (e) {
      notify(`删除预设失败：${errText(e)}`, 'err');
    } finally {
      setDeletingPresetId('');
    }
  };

  const addDraftRow = () => {
    setDraft((rows) => [...rows, newDraftRow()]);
    setPreflight(null);
  };

  const updateDraftRow = (key: string, patch: Partial<DraftRow>) => {
    setDraft((rows) => rows.map((row) => (row.key === key ? { ...row, ...patch } : row)));
    setPreflight(null);
  };

  const removeDraftRow = (key: string) => {
    setDraft((rows) => rows.filter((row) => row.key !== key));
    setPreflight(null);
  };

  const buildDraftPayload = () => {
    const rows = draft.filter((row) => row.notebookId.trim());
    const items: NotebookQueueDraftItem[] = rows.map((row) => ({
      notebook_id: row.notebookId,
      ...(row.presetId ? { preset_id: row.presetId } : {}),
    }));
    return items;
  };

  const handlePreflightQueue = async () => {
    const items = buildDraftPayload();
    if (!targetRuntimeId) {
      notify('请先选择一张运行中的算力卡', 'err');
      return;
    }
    if (items.length === 0) {
      notify('请至少添加一个剧本到队列', 'err');
      return;
    }
    setPreflightLoading(true);
    try {
      const res = await apiFetch<QueuePreflightResult>('/api/notebooks/queue/preflight', {
        method: 'POST',
        body: JSON.stringify({
          runtime_id: targetRuntimeId,
          items,
          auto_zip_outputs: autoZip,
          notify_on_step: notifyStep,
        }),
      });
      setPreflight(res);
      if (res.ok) {
        notify(`队列检查通过（共 ${res.steps.length} 步，${res.warnings.length} 条提示），可点击启动`);
      } else {
        const first = res.errors[0];
        notify(
          `队列检查发现 ${res.errors.length} 个阻断项：${first?.message || first?.code || '请核对步骤配置'}`,
          'err',
        );
      }
    } catch (e) {
      notify(`队列检查失败：${errText(e)}`, 'err');
    } finally {
      setPreflightLoading(false);
    }
  };

  const handleStartQueue = async () => {
    if (!targetRuntimeId) {
      notify('请选择一张运行中的算力卡', 'err');
      return;
    }
    const items = buildDraftPayload();
    if (items.length === 0) {
      notify('请至少添加一个剧本到队列', 'err');
      return;
    }
    if (preflight && !preflight.ok) {
      notify('队列检查存在阻断项，请先修复并重新检查队列', 'err');
      return;
    }
    setStartingQueue(true);
    try {
      const payload: Record<string, unknown> = {
        runtime_id: targetRuntimeId,
        items,
        auto_zip_outputs: autoZip,
        notify_on_step: notifyStep,
      };
      if (preflight?.plan_revision) {
        payload.plan_revision = preflight.plan_revision;
      }
      const res = await apiFetch<{ message?: string; job?: NotebookQueueJob }>('/api/notebooks/queue', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      notify(res.message || `已启动串行队列：${items.length} 个剧本依次执行，全程保活不自动停卡`);
      setDraft([newDraftRow(notebookId || '')]);
      setPreflight(null);
      await loadQueue(false);
    } catch (e) {
      const status = (e as { status?: number }).status;
      if (status === 409) {
        setPreflight(null);
      }
      notify(`启动队列失败：${errText(e)}`, 'err');
    } finally {
      setStartingQueue(false);
    }
  };

  const handleOpenReport = async (jobId: string) => {
    setReportLoadingId(jobId);
    try {
      const report = await apiFetch<QueueJobReport>(
        `/api/notebooks/queue/${encodeURIComponent(jobId)}/report`,
      );
      setReportData({ jobId, report });
    } catch (e) {
      notify(`生成排障报告失败：${errText(e)}`, 'err');
    } finally {
      setReportLoadingId('');
    }
  };

  const handleCopyReportMarkdown = async () => {
    if (!reportData) return;
    try {
      await navigator.clipboard.writeText(reportData.report.markdown);
      notify('已复制脱敏排障报告（Markdown）');
    } catch {
      notify('复制失败，请手动全选复制', 'err');
    }
  };

  const handleDownloadReportJson = () => {
    if (!reportData) return;
    const { markdown: _md, ...jsonData } = reportData.report;
    const blob = new Blob([JSON.stringify(jsonData, null, 2)], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `devil_colab_queue_report_${reportData.jobId.slice(0, 8)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleStopQueue = async () => {
    if (
      !window.confirm(
        '确认停止当前串行队列？正在运行的剧本会被中止，后续剧本不再执行；但已抢到的 GPU 算力卡继续保活，不会被停止或释放。',
      )
    ) {
      return;
    }
    setStoppingQueue(true);
    try {
      const res = await apiFetch<{ message?: string; status?: string; stopped?: boolean }>(
        '/api/notebooks/queue/stop',
        { method: 'POST', body: JSON.stringify({}) },
      );
      notify(res.message || '已发送停止信号；算力卡保持保活', res.stopped === false ? 'err' : 'ok');
      await loadQueue(false);
    } catch (e) {
      notify(`停止队列失败：${errText(e)}`, 'err');
    } finally {
      setStoppingQueue(false);
    }
  };

  const handleDeleteJob = async (job: NotebookQueueJob) => {
    if (!window.confirm('确认删除这条队列任务记录？不会影响已抢到的算力卡。')) return;
    setDeletingJobId(job.id);
    try {
      const res = await apiFetch<{ deleted?: boolean; message?: string }>(
        `/api/notebooks/queue/${encodeURIComponent(job.id)}`,
        { method: 'DELETE' },
      );
      notify(res.message || '已删除队列任务记录', res.deleted === false ? 'err' : 'ok');
      await loadQueue(false);
    } catch (e) {
      notify(`删除队列任务失败：${errText(e)}`, 'err');
    } finally {
      setDeletingJobId('');
    }
  };

  const queueActive = queue.running || queue.jobs.some((j) => j.status === 'running');

  const counts = useMemo(() => {
    const base = queue.counts || {};
    return {
      queued: base.queued || 0,
      running: base.running || 0,
      completed: base.completed || 0,
      partial: base.partial || 0,
      failed: base.failed || 0,
      stopped: base.stopped || 0,
    };
  }, [queue.counts]);

  return (
    <section className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
            <Layers size={15} className="text-violet-500" />
            Notebook 参数预设与串行队列
          </h3>
          <p className="text-[11px] text-[var(--text-muted)] mt-0.5">
            把常用参数组合保存成预设；多个剧本可套用不同预设排进串行队列，依次在已抢到的卡上执行。
          </p>
        </div>
      </div>

      <div className="flex items-start gap-2.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5">
        <ShieldCheck size={18} className="text-emerald-500 shrink-0 mt-0.5" />
        <div>
          <div className="text-xs font-semibold text-emerald-700 dark:text-emerald-300">
            全程保活不自动停卡
          </div>
          <div className="text-[11px] text-emerald-700/80 dark:text-emerald-300/80 mt-0.5">
            串行队列只负责依次运行剧本；不会释放、停止或断开已抢到的 GPU 算力卡。停止队列只会中止后续剧本，算力卡继续保活。
          </div>
        </div>
      </div>

      {notice && !onToast && (
        <div
          className={`text-xs rounded-lg px-3 py-2 border ${
            notice.tone === 'err'
              ? 'text-red-500 bg-red-500/10 border-red-500/20'
              : 'text-emerald-600 dark:text-emerald-400 bg-emerald-500/10 border-emerald-500/20'
          }`}
        >
          {notice.text}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        {/* 参数预设 */}
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-[var(--text-primary)] flex items-center gap-1.5">
              <Save size={13} className="text-violet-500" />
              当前剧本参数预设
              <span className="text-[10px] font-normal text-[var(--text-muted)]">
                已读取 {currentParams.length} 个 #@param
              </span>
            </span>
            <button
              type="button"
              className="btn-secondary !py-1 !px-2 text-[11px] flex items-center gap-1"
              onClick={() => void loadPresets()}
              disabled={presetsLoading}
            >
              <RefreshCw size={11} className={presetsLoading ? 'animate-spin' : ''} />
              刷新
            </button>
          </div>

          <div className="grid gap-2">
            <div className="flex flex-wrap gap-2">
              <input
                className="input flex-1 min-w-[140px] !py-1.5 text-xs"
                placeholder="预设名称，如：高分辨率 1024×1024"
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !savingPreset) void handleSavePreset();
                }}
              />
              <button
                type="button"
                className="btn-primary !py-1.5 !px-3 text-xs flex items-center gap-1"
                onClick={() => void handleSavePreset()}
                disabled={savingPreset || !presetName.trim() || currentParams.length === 0}
              >
                {savingPreset ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />}
                保存当前参数为预设
              </button>
            </div>
            <input
              className="input !py-1.5 text-xs"
              placeholder="备注（可选），如：适合 16G 显存 / 批量出图参数"
              value={presetDesc}
              onChange={(e) => setPresetDesc(e.target.value)}
            />
            {currentParams.length === 0 && (
              <div className="text-[11px] text-amber-600 dark:text-amber-400">
                当前剧本没有可保存的 #@param 参数，无法创建预设。
              </div>
            )}
          </div>

          {presetsError && (
            <div className="text-xs text-red-500 bg-red-500/10 border border-red-500/20 rounded-lg px-3 py-2">
              读取预设失败：{presetsError}
            </div>
          )}

          {presetsLoading ? (
            <div className="flex items-center gap-2 text-xs text-[var(--text-muted)] py-1">
              <Loader2 size={13} className="animate-spin" />
              正在读取预设…
            </div>
          ) : presets.length === 0 ? (
            <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-3 py-3 text-center text-xs text-[var(--text-muted)]">
              此剧本还没有预设。调好参数后填个名称保存一份吧。
            </div>
          ) : (
            <div className="space-y-2 max-h-[320px] overflow-y-auto pr-0.5">
              {presets.map((preset) => {
                const flat = flattenPresetParams(preset.params);
                const applying = applyingId === preset.id;
                const deleting = deletingPresetId === preset.id;
                return (
                  <div
                    key={preset.id}
                    className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-card)] p-2.5 space-y-1.5"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-semibold text-[var(--text-primary)] break-all">
                        {preset.name}
                      </span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-violet-500/10 text-violet-500 border border-violet-500/20">
                        {flat.length} 个参数
                      </span>
                      {preset.updated_at || preset.created_at ? (
                        <span className="ml-auto text-[10px] text-[var(--text-muted)]">
                          {formatTimeShort(preset.updated_at || preset.created_at || '')}
                        </span>
                      ) : null}
                    </div>
                    {preset.description && (
                      <div className="text-[11px] text-[var(--text-secondary)] break-words">
                        {preset.description}
                      </div>
                    )}
                    {flat.length > 0 && (
                      <div className="flex flex-wrap gap-1">
                        {flat.slice(0, 4).map((item, index) => {
                          const upperName = (item.name || '').toUpperCase();
                          const isSecret = ['KEY', 'TOKEN', 'SECRET', 'PASSWORD', 'COOKIE', 'AUTH', 'CRED', 'PASS'].some(
                            (hint) => upperName.includes(hint),
                          );
                          const shownVal = isSecret ? '已隐藏' : formatValue(item.value);
                          return (
                            <span
                              key={`${item.name}-${index}`}
                              className="max-w-full truncate text-[10px] font-mono px-1.5 py-0.5 rounded bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] text-[var(--text-muted)]"
                              title={`${item.name} = ${shownVal}`}
                            >
                              {item.name}={shownVal}
                            </span>
                          );
                        })}
                        {flat.length > 4 && (
                          <span className="text-[10px] text-[var(--text-muted)] px-1 py-0.5">
                            +{flat.length - 4}
                          </span>
                        )}
                      </div>
                    )}
                    <div className="flex items-center gap-2 pt-1">
                      <button
                        type="button"
                        className="btn-primary !py-1 !px-2.5 text-[11px] flex items-center gap-1"
                        onClick={() => void handleApplyPreset(preset)}
                        disabled={applying || deleting || previewLoadingId === preset.id}
                      >
                        {previewLoadingId === preset.id || applying ? (
                          <Loader2 size={11} className="animate-spin" />
                        ) : (
                          <Eye size={11} />
                        )}
                        预览差异 / 应用
                      </button>
                      <button
                        type="button"
                        className="ml-auto text-[11px] text-red-500 hover:bg-red-500/10 rounded px-2 py-1 flex items-center gap-1 disabled:opacity-50"
                        onClick={() => void handleDeletePreset(preset)}
                        disabled={deleting || applying}
                      >
                        {deleting ? <Loader2 size={11} className="animate-spin" /> : <Trash2 size={11} />}
                        删除
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* 队列新建 */}
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-medium text-[var(--text-primary)] flex items-center gap-1.5">
              <ListChecks size={13} className="text-sky-500" />
              串行队列 · 新建任务
            </span>
            <span className="text-[10px] text-[var(--text-muted)]">按顺序逐个执行，同一张卡</span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="text-[11px] text-[var(--text-muted)]">目标算力卡</label>
            <select
              className="input !py-1.5 text-xs flex-1 min-w-[190px]"
              value={targetRuntimeId}
              onChange={(e) => {
                setTargetRuntimeId(e.target.value);
                setPreflight(null);
              }}
              aria-label="串行队列目标算力卡"
              disabled={queueActive}
            >
              {runningRuntimes.length === 0 && <option value="">暂无运行中的算力卡</option>}
              {runningRuntimes.map((rt) => (
                <option key={rt.id} value={rt.id}>
                  {runtimeLabel(rt, rt.id)}
                </option>
              ))}
            </select>
          </div>
          {runningRuntimes.length === 0 && (
            <div className="text-[11px] text-amber-600 dark:text-amber-400">
              当前没有运行中的算力卡。请先抢卡或恢复实例（队列不会自动停卡），再回来启动。
            </div>
          )}

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[11px] text-[var(--text-muted)]">剧本与预设（按顺序执行）</span>
              <button
                type="button"
                className="btn-secondary !py-1 !px-2.5 text-[11px] flex items-center gap-1"
                onClick={addDraftRow}
                disabled={queueActive}
              >
                <Plus size={11} />
                添加剧本
              </button>
            </div>
            {draft.length === 0 && (
              <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-3 py-3 text-center text-[11px] text-[var(--text-muted)]">
                队列还是空的，点「添加剧本」加入一个。
              </div>
            )}
            {draft.map((row, index) => {
              const rowPresets = row.notebookId ? presetCache[row.notebookId] || [] : [];
              const rowLoading = row.notebookId ? Boolean(cacheLoading[row.notebookId]) : false;
              const stepCheck = preflight?.steps.find((s) => s.index === index);
              const hasStepErr = Boolean(stepCheck && !stepCheck.ok);
              return (
                <div
                  key={row.key}
                  className={`flex flex-wrap items-center gap-2 rounded-md border p-2 ${
                    hasStepErr
                      ? 'border-red-500/60 bg-red-500/5'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-card)]'
                  }`}
                >
                  <span className="text-[10px] w-5 h-5 shrink-0 rounded-full bg-sky-500/10 text-sky-500 border border-sky-500/20 flex items-center justify-center font-semibold">
                    {index + 1}
                  </span>
                  <select
                    className="input !py-1 !px-2 text-xs flex-1 min-w-[150px]"
                    value={row.notebookId}
                    onChange={(e) => {
                      const id = e.target.value;
                      updateDraftRow(row.key, { notebookId: id, presetId: '' });
                      if (id) void ensurePresets(id);
                    }}
                    aria-label={`第 ${index + 1} 个队列剧本`}
                    disabled={queueActive}
                  >
                    <option value="">选择剧本</option>
                    {notebooks.map((nb) => (
                      <option key={nb.id} value={nb.id}>
                        {nb.name || nb.filename || nb.id}
                      </option>
                    ))}
                    {row.notebookId && !notebookMap[row.notebookId] && (
                      <option value={row.notebookId}>{row.notebookId}</option>
                    )}
                  </select>
                  <select
                    className="input !py-1 !px-2 text-xs flex-1 min-w-[150px]"
                    value={row.presetId}
                    onChange={(e) => updateDraftRow(row.key, { presetId: e.target.value })}
                    onClick={() => {
                      if (row.notebookId) void ensurePresets(row.notebookId);
                    }}
                    aria-label={`第 ${index + 1} 个队列预设`}
                    disabled={!row.notebookId || rowLoading || queueActive}
                  >
                    <option value="">
                      {rowLoading
                        ? '加载预设中…'
                        : rowPresets.length === 0
                          ? '不套用预设（使用剧本默认参数）'
                          : '不套用预设（使用剧本当前参数）'}
                    </option>
                    {rowPresets.map((p) => (
                      <option key={p.id} value={p.id}>
                        预设：{p.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="text-[var(--text-muted)] hover:text-red-500 rounded p-1 disabled:opacity-40"
                    onClick={() => removeDraftRow(row.key)}
                    disabled={queueActive}
                    title="移除这个剧本"
                    aria-label={`移除第 ${index + 1} 个剧本`}
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-[var(--border-subtle)] pt-2.5">
            <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--text-secondary)] cursor-pointer">
              <input
                type="checkbox"
                className="accent-sky-500"
                checked={autoZip}
                onChange={(e) => {
                  setAutoZip(e.target.checked);
                  setPreflight(null);
                }}
                disabled={queueActive}
              />
              <Package size={12} className="text-sky-500" />
              每步完成后自动打包产出 ZIP
            </label>
            <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--text-secondary)] cursor-pointer">
              <input
                type="checkbox"
                className="accent-sky-500"
                checked={notifyStep}
                onChange={(e) => {
                  setNotifyStep(e.target.checked);
                  setPreflight(null);
                }}
                disabled={queueActive}
              />
              <Bell size={12} className="text-sky-500" />
              每步完成后发送桌面通知
            </label>
          </div>

          {preflight && (
            <div
              className={`rounded-lg border px-3 py-2 text-[11px] space-y-1.5 ${
                preflight.ok
                  ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                  : 'border-red-500/35 bg-red-500/10 text-red-600 dark:text-red-300'
              }`}
              role="status"
            >
              <div className="font-semibold flex items-center gap-1.5">
                {preflight.ok ? <CheckCircle2 size={13} /> : <AlertTriangle size={13} />}
                {preflight.ok
                  ? `检查通过：共 ${preflight.steps.length} 步，可安全入队（未修改任何副本或实例）`
                  : `检查发现 ${preflight.errors.length} 个阻断项，请先修复再入队`}
              </div>
              {preflight.errors.map((err, i) => (
                <div key={`pe-${i}`} className="pl-5">
                  {typeof err.index === 'number' ? `第 ${err.index + 1} 项 · ` : ''}
                  <span className="font-mono">{err.code}</span>
                  {err.field ? ` (${err.field})` : ''}：{err.message}
                </div>
              ))}
              {preflight.warnings.map((w, i) => (
                <div key={`pw-${i}`} className="pl-5 text-amber-700 dark:text-amber-300">
                  提示 <span className="font-mono">{w.code}</span>：{w.message}
                </div>
              ))}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn-secondary !py-1.5 !px-3 text-xs flex items-center gap-1"
              onClick={() => void handlePreflightQueue()}
              disabled={preflightLoading || queueActive || !targetRuntimeId || draft.every((row) => !row.notebookId)}
            >
              {preflightLoading ? <Loader2 size={12} className="animate-spin" /> : <ShieldCheck size={12} />}
              检查队列
            </button>
            <button
              type="button"
              className="btn-primary !py-1.5 !px-3 text-xs flex items-center gap-1"
              onClick={() => void handleStartQueue()}
              disabled={
                startingQueue ||
                queueActive ||
                !targetRuntimeId ||
                draft.every((row) => !row.notebookId) ||
                Boolean(preflight && !preflight.ok)
              }
            >
              {startingQueue ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />}
              启动串行队列
            </button>
            <button
              type="button"
              className="btn-secondary !py-1.5 !px-3 text-xs flex items-center gap-1 text-red-500 hover:bg-red-500/10 disabled:opacity-50"
              onClick={() => void handleStopQueue()}
              disabled={stoppingQueue || !queueActive}
              title="只中止队列，不停止算力卡"
            >
              {stoppingQueue ? <Loader2 size={12} className="animate-spin" /> : <Square size={11} />}
              停止当前队列
            </button>
            {queueActive && (
              <span className="text-[11px] text-amber-600 dark:text-amber-400">
                队列运行中：等一下当前任务结束，或点停止当前队列。
              </span>
            )}
          </div>
        </div>
      </div>

      {/* 队列任务列表 */}
      <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-medium text-[var(--text-primary)] flex items-center gap-1.5">
            <ListChecks size={13} className="text-sky-500" />
            队列任务
            <span
              className={`text-[10px] px-1.5 py-0.5 rounded-full border inline-flex items-center gap-1 ${
                queueActive
                  ? 'border-sky-500/30 bg-sky-500/10 text-sky-600 dark:text-sky-400'
                  : 'border-[var(--border-subtle)] bg-[var(--bg-card)] text-[var(--text-muted)]'
              }`}
            >
              {queueActive ? (
                <Loader2 size={10} className="animate-spin" />
              ) : (
                <CheckCircle2 size={10} />
              )}
              {queueActive ? '队列运行中' : '队列空闲'}
            </span>
          </span>
          <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
            <span className="px-1.5 py-0.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-card)] text-[var(--text-muted)]">
              排队 {counts.queued}
            </span>
            <span className="px-1.5 py-0.5 rounded-full border border-sky-500/25 bg-sky-500/10 text-sky-600 dark:text-sky-400">
              执行中 {counts.running}
            </span>
            <span className="px-1.5 py-0.5 rounded-full border border-emerald-500/25 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400">
              完成 {counts.completed}
            </span>
            {counts.failed > 0 && (
              <span className="px-1.5 py-0.5 rounded-full border border-red-500/25 bg-red-500/10 text-red-500">
                失败 {counts.failed}
              </span>
            )}
            <button
              type="button"
              className="btn-secondary !py-1 !px-2 text-[11px] flex items-center gap-1"
              onClick={() => void loadQueue(true)}
              disabled={queueRefreshing}
            >
              <RefreshCw size={11} className={queueRefreshing ? 'animate-spin' : ''} />
              刷新
            </button>
          </div>
        </div>

        {queueError && (
          <div className="text-xs text-red-500 bg-red-500/10 border border-red-500/20 rounded-lg px-3 py-2">
            读取队列失败：{queueError}
          </div>
        )}

        {queueLoading ? (
          <div className="flex items-center gap-2 text-xs text-[var(--text-muted)] py-1">
            <Loader2 size={13} className="animate-spin" />
            正在读取队列…
          </div>
        ) : queue.jobs.length === 0 ? (
          <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-3 py-3 text-center text-xs text-[var(--text-muted)]">
            还没有队列任务。上面选好算力卡和剧本后，点「启动串行队列」。
          </div>
        ) : (
          <div className="space-y-2.5">
            {queue.jobs.map((job) => {
              const isActive = queue.active_job_id === job.id || job.status === 'running';
              const total = job.items?.length || 0;
              const results = job.results || [];
              const doneCount = results.filter((r) => DONE_STEP_STATUSES.has(String(r.status || ''))).length;
              const progressPct =
                job.status === 'completed'
                  ? 100
                  : total > 0
                    ? Math.min(100, Math.round((doneCount / total) * 100))
                    : 0;
              const currentIndex = typeof job.current_index === 'number' ? job.current_index : -1;
              const deleting = deletingJobId === job.id;
              const stepCount = Math.max(total, results.length);
              const rt = job.runtime_id ? runtimeMap[job.runtime_id] : undefined;
              return (
                <div
                  key={job.id}
                  className={`rounded-lg border p-3 space-y-2.5 ${
                    isActive
                      ? 'border-sky-500/35 bg-sky-500/5'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-card)]'
                  }`}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={`text-[10px] px-1.5 py-0.5 rounded-full border font-medium ${statusStyle(
                        job.status,
                      )}`}
                    >
                      {statusLabel(job.status)}
                    </span>
                    <span className="text-xs font-semibold text-[var(--text-primary)]">
                      队列任务 {job.id.slice(0, 8)}
                    </span>
                    <span className="text-[11px] text-[var(--text-secondary)] break-all">
                      {job.runtime_id
                        ? runtimeLabel(rt, job.runtime_id)
                        : '未记录目标卡'}
                    </span>
                    <span className="ml-auto text-[10px] text-[var(--text-muted)]">
                      {formatTimeShort(job.created_at || job.started_at || '')}
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 text-[10px] text-[var(--text-muted)]">
                    <span>进度 {doneCount}/{total || stepCount}</span>
                    {job.auto_zip_outputs != null && (
                      <span className="px-1.5 py-0.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]">
                        {job.auto_zip_outputs ? '完成后自动打包 ZIP' : '不自动打包 ZIP'}
                      </span>
                    )}
                    {job.notify_on_step != null && (
                      <span className="px-1.5 py-0.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]">
                        {job.notify_on_step ? '步骤桌面通知' : '不发送步骤通知'}
                      </span>
                    )}
                    {job.started_at && <span>开始 {formatTimeShort(job.started_at)}</span>}
                    {job.finished_at && <span>结束 {formatTimeShort(job.finished_at)}</span>}
                    <button
                      type="button"
                      className="ml-auto text-[11px] text-sky-600 dark:text-sky-400 hover:bg-sky-500/10 rounded px-2 py-1 flex items-center gap-1 disabled:opacity-40"
                      onClick={() => void handleOpenReport(job.id)}
                      disabled={reportLoadingId === job.id}
                      title="生成不含路径/密钥/原始日志的脱敏排障报告"
                    >
                      {reportLoadingId === job.id ? (
                        <Loader2 size={11} className="animate-spin" />
                      ) : (
                        <FileWarning size={11} />
                      )}
                      生成排障报告
                    </button>
                    <button
                      type="button"
                      className="text-[11px] text-red-500 hover:bg-red-500/10 rounded px-2 py-1 flex items-center gap-1 disabled:opacity-40"
                      onClick={() => void handleDeleteJob(job)}
                      disabled={deleting || isActive}
                      title={isActive ? '运行中的队列请先停止，再删除' : '删除这条任务记录'}
                    >
                      {deleting ? <Loader2 size={11} className="animate-spin" /> : <Trash2 size={11} />}
                      删除记录
                    </button>
                  </div>

                  <div className="h-1.5 rounded-full bg-[var(--border-subtle)] overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all ${
                        job.status === 'failed'
                          ? 'bg-red-500'
                          : job.status === 'stopped'
                            ? 'bg-slate-400'
                            : 'bg-sky-500'
                      }`}
                      style={{ width: `${progressPct}%` }}
                    />
                  </div>

                  {job.error && (
                    <div className="text-[11px] text-red-500 bg-red-500/10 border border-red-500/20 rounded px-2 py-1.5 break-words">
                      队列错误：{job.error}
                    </div>
                  )}

                  {stepCount > 0 && (
                    <div className="space-y-1.5">
                      {Array.from({ length: stepCount }).map((_, index) => {
                        const item = job.items?.[index] as
                          | (NotebookQueueDraftItem & { notebook_id?: string; name?: string })
                          | undefined;
                        let result: NotebookQueueStepResult | undefined = results[index];
                        // 部分后端实现按 index 乱序追加，优先按 result.index 匹配
                        if (!result) {
                          result = results.find((r) => r.index === index);
                        }
                        const itemNotebookId = item?.notebook_id || result?.notebook_id || '';
                        const nb = itemNotebookId ? notebookMap[itemNotebookId] : undefined;
                        const title =
                          result?.name ||
                          item?.name ||
                          nb?.name ||
                          nb?.filename ||
                          itemNotebookId ||
                          `第 ${index + 1} 步`;
                        let stepStatus = result?.status;
                        if (!stepStatus) {
                          if (job.status === 'running' && index === currentIndex) stepStatus = 'running';
                          else if (job.status === 'queued') stepStatus = 'queued';
                          else if (job.status === 'stopped' || job.status === 'failed') stepStatus = 'skipped';
                          else if (index < currentIndex) stepStatus = 'skipped';
                          else stepStatus = 'queued';
                        }
                        const zip = result?.output_zip;
                        const zipHref =
                          zip?.download_url ||
                          (zip?.filename ? `/api/runtimes/downloads/${encodeURIComponent(zip.filename)}` : '');
                        const presetName =
                          result?.preset_id || item?.preset_id
                            ? (presetCache[itemNotebookId] || presets).find(
                                (p) => p.id === (result?.preset_id || item?.preset_id),
                              )?.name ||
                              result?.preset_id ||
                              item?.preset_id
                            : '';
                        const isCurrentRunning = stepStatus === 'running';
                        return (
                          <div
                            key={`${job.id}-${index}`}
                            className={`rounded-md border px-2.5 py-2 text-[11px] ${
                              isCurrentRunning
                                ? 'border-sky-500/30 bg-sky-500/5'
                                : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)]'
                            }`}
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[10px] w-4 h-4 shrink-0 rounded-full bg-[var(--bg-card)] border border-[var(--border-subtle)] text-[var(--text-muted)] flex items-center justify-center">
                                {index + 1}
                              </span>
                              {stepStatus === 'completed' ? (
                                <CheckCircle2 size={12} className="text-emerald-500 shrink-0" />
                              ) : stepStatus === 'failed' ? (
                                <XCircle size={12} className="text-red-500 shrink-0" />
                              ) : stepStatus === 'running' ? (
                                <Loader2 size={12} className="text-sky-500 animate-spin shrink-0" />
                              ) : stepStatus === 'partial' ? (
                                <AlertTriangle size={12} className="text-amber-500 shrink-0" />
                              ) : (
                                <Square size={10} className="text-[var(--text-muted)] shrink-0" />
                              )}
                              <span className="font-medium text-[var(--text-primary)] break-all">
                                {title}
                              </span>
                              {presetName && (
                                <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-violet-500/10 text-violet-500 border border-violet-500/20 max-w-full truncate">
                                  预设：{presetName}
                                </span>
                              )}
                              <span
                                className={`ml-auto text-[10px] px-1.5 py-0.5 rounded-full border ${statusStyle(
                                  stepStatus,
                                )}`}
                              >
                                {statusLabel(stepStatus)}
                              </span>
                            </div>
                            {result?.error && (
                              <div className="mt-1 text-red-500 break-words pl-6">
                                {result.error}
                              </div>
                            )}
                            {typeof result?.preset_changed_count === 'number' &&
                              result.preset_changed_count > 0 && (
                                <div className="mt-1 text-[var(--text-muted)] pl-6">
                                  已套用 {result.preset_changed_count} 项参数
                                </div>
                              )}
                            {result?.missing_params && result.missing_params.length > 0 && (
                              <div className="mt-1 text-amber-600 dark:text-amber-400 pl-6 break-words">
                                未匹配参数：{result.missing_params.join('、')}
                              </div>
                            )}
                            {zip?.packed && zipHref && (
                              <div className="mt-1.5 pl-6 flex flex-wrap items-center gap-2">
                                <a
                                  href={zipHref}
                                  download
                                  className="inline-flex items-center gap-1 text-sky-500 hover:underline"
                                >
                                  <Download size={11} />
                                  下载产出 ZIP
                                  {zip.filename ? `：${zip.filename}` : ''}
                                </a>
                                <span className="text-[var(--text-muted)]">
                                  {typeof zip.file_count === 'number' ? `${zip.file_count} 个文件` : ''}
                                  {typeof zip.size_bytes === 'number'
                                    ? ` · ${formatBytes(zip.size_bytes)}`
                                    : ''}
                                </span>
                              </div>
                            )}
                            {result?.output_zip_error && (
                              <div className="mt-1 text-amber-600 dark:text-amber-400 pl-6 break-words">
                                自动打包失败：{result.output_zip_error}
                              </div>
                            )}
                            {result?.notification_error && (
                              <div className="mt-1 text-amber-600 dark:text-amber-400 pl-6 break-words">
                                步骤通知发送失败：{result.notification_error}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
      {/* T04: 预设应用差异预览弹窗 */}
      {previewData && (
        <div
          className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-label="预设差异预览"
        >
          <div className="bg-[var(--bg-card)] border border-[var(--border-subtle)] rounded-xl shadow-2xl max-w-lg w-full p-4 space-y-3 max-h-[85vh] overflow-y-auto">
            <div className="flex items-center justify-between gap-2">
              <div className="text-sm font-semibold text-[var(--text-primary)]">
                预览预设差异 · {previewData.preset_name}
              </div>
              <button
                type="button"
                className="p-1 rounded hover:bg-[var(--bg-surface-2)] text-[var(--text-muted)]"
                onClick={() => setPreviewData(null)}
                aria-label="关闭预览"
              >
                <X size={15} />
              </button>
            </div>

            <div className="flex flex-wrap gap-2 text-[11px]">
              <span className="px-2 py-0.5 rounded-full bg-sky-500/10 text-sky-600 dark:text-sky-400 border border-sky-500/20">
                变化 {previewData.changed_count}
              </span>
              <span className="px-2 py-0.5 rounded-full bg-[var(--bg-surface-2)] text-[var(--text-muted)] border border-[var(--border-subtle)]">
                未变化 {previewData.unchanged_count}
              </span>
              <span className="px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-600 dark:text-amber-400 border border-amber-500/20">
                未匹配 {previewData.missing_count}
              </span>
              {previewData.ambiguous_count > 0 && (
                <span className="px-2 py-0.5 rounded-full bg-red-500/10 text-red-500 border border-red-500/20">
                  歧义 {previewData.ambiguous_count}
                </span>
              )}
              {previewData.invalid_count > 0 && (
                <span className="px-2 py-0.5 rounded-full bg-red-500/10 text-red-500 border border-red-500/20">
                  类型无效 {previewData.invalid_count}
                </span>
              )}
            </div>

            {previewError && (
              <div className="text-xs text-red-500 bg-red-500/10 border border-red-500/25 rounded-lg px-3 py-2 flex flex-wrap items-center justify-between gap-2">
                <span>{previewError}</span>
                {previewConflict && (
                  <button
                    type="button"
                    className="btn-secondary !py-1 !px-2 text-[11px]"
                    onClick={() =>
                      void handlePreviewPreset({
                        id: previewData.preset_id,
                        name: previewData.preset_name,
                        notebook_id: previewData.notebook_id,
                        params: {},
                      } as NotebookPresetItem)
                    }
                  >
                    重新预览
                  </button>
                )}
              </div>
            )}

            {previewData.changes.length === 0 ? (
              <div className="text-xs text-[var(--text-muted)] py-3 text-center rounded-lg border border-dashed border-[var(--border-subtle)]">
                无参数变化（0 项变化）
              </div>
            ) : (
              <div className="space-y-1.5">
                {previewData.changes.map((ch) => (
                  <div
                    key={`${ch.cell_index}-${ch.name}`}
                    className="text-xs font-mono px-2.5 py-1.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
                  >
                    第 {ch.cell_index} 格 · {ch.name} ·{' '}
                    {ch.value_hidden ? (
                      <span className="text-[var(--text-muted)] font-sans">已隐藏（非白名单/敏感参数）</span>
                    ) : (
                      <span>
                        {formatValue(ch.old_value)} → {formatValue(ch.new_value)}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}

            {previewData.missing.length > 0 && (
              <div className="text-[11px] text-amber-600 dark:text-amber-400 space-y-0.5">
                <div className="font-semibold">未匹配参数（阻断应用）：</div>
                {previewData.missing.map((m, i) => (
                  <div key={`mm-${i}`} className="font-mono">
                    · {m.name}
                    {typeof m.cell_index === 'number' ? `（第 ${m.cell_index} 格）` : ''}
                  </div>
                ))}
              </div>
            )}

            {previewData.ambiguous.length > 0 && (
              <div className="text-[11px] text-red-500 space-y-0.5">
                <div className="font-semibold">存在同名多格歧义（阻断应用）：</div>
                {previewData.ambiguous.map((a, i) => (
                  <div key={`am-${i}`} className="font-mono">
                    · {a.name}（出现在第 {a.cell_indices.join('、')} 格）
                  </div>
                ))}
              </div>
            )}

            {previewData.invalid.length > 0 && (
              <div className="text-[11px] text-red-500 space-y-0.5">
                <div className="font-semibold">参数类型错误（阻断应用）：</div>
                {previewData.invalid.map((inv, i) => (
                  <div key={`iv-${i}`}>· {inv.message || `${inv.name} 类型不符`}</div>
                ))}
              </div>
            )}

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-[var(--border-subtle)]">
              <button
                type="button"
                className="btn-secondary !py-1.5 !px-3 text-xs"
                onClick={() => setPreviewData(null)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn-primary !py-1.5 !px-3 text-xs flex items-center gap-1"
                disabled={!previewData.can_apply || applyingId === previewData.preset_id}
                onClick={() => void handleConfirmApplyPreview()}
              >
                {applyingId === previewData.preset_id ? (
                  <Loader2 size={12} className="animate-spin" />
                ) : (
                  <CheckCircle2 size={12} />
                )}
                确认应用
              </button>
            </div>
          </div>
        </div>
      )}

      {/* T07: 脱敏 AI 排障报告弹窗 */}
      {reportData && (
        <div
          className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-label="脱敏排障报告"
        >
          <div className="bg-[var(--bg-card)] border border-[var(--border-subtle)] rounded-xl shadow-2xl max-w-lg w-full p-4 space-y-3 max-h-[85vh] overflow-y-auto">
            <div className="flex items-center justify-between gap-2">
              <div className="text-sm font-semibold text-[var(--text-primary)]">
                脱敏排障报告（不含路径、密钥与原始日志）
              </div>
              <button
                type="button"
                className="p-1 rounded hover:bg-[var(--bg-surface-2)] text-[var(--text-muted)]"
                onClick={() => setReportData(null)}
                aria-label="关闭报告"
              >
                <X size={15} />
              </button>
            </div>
            <pre className="text-xs font-mono whitespace-pre-wrap rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3 text-[var(--text-primary)]">
              {reportData.report.markdown}
            </pre>
            <div className="flex items-center justify-end gap-2 pt-2 border-t border-[var(--border-subtle)]">
              <button
                type="button"
                className="btn-secondary !py-1.5 !px-3 text-xs flex items-center gap-1"
                onClick={() => void handleCopyReportMarkdown()}
              >
                <Copy size={12} /> 复制 Markdown
              </button>
              <button
                type="button"
                className="btn-primary !py-1.5 !px-3 text-xs flex items-center gap-1"
                onClick={handleDownloadReportJson}
              >
                <Download size={12} /> 下载 JSON
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
