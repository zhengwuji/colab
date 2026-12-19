import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  BookOpen,
  CheckCircle2,
  CloudUpload,
  Code2,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  FileUp,
  FolderOpen,
  Loader2,
  Play,
  Save,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  XCircle,
} from 'lucide-react';
import { apiFetch, formatTimeShort } from '../api';
import type { AccountItem, PageKey, RuntimeItem } from '../types';
import NotebookPresetsQueuePanel, {
  type CurrentNotebookParam,
} from '../components/notebooks/NotebookPresetsQueuePanel';

interface NotebookParam {
  name: string;
  type: 'select' | 'boolean' | 'integer' | 'number' | 'string' | 'raw';
  value: string | number | boolean;
  options: Array<string | number>;
  is_secret: boolean;
  cell_index: number;
  line_index: number;
}

interface NotebookCell {
  index: number;
  cell_type: 'markdown' | 'code';
  title: string;
  char_count: number;
  line_count: number;
  preview: string;
  params: NotebookParam[];
  tags: string[];
}

interface NotebookSummary {
  id: string;
  name: string;
  filename: string;
  source_path: string;
  size_bytes: number;
  cell_count: number;
  code_cell_count: number;
  param_count: number;
  detected_port: number;
  has_drive_mount: number;
  description: string;
  drive_file_id: string;
  drive_account_alias: string;
  colab_url: string;
  updated_at: string;
}

interface NotebookDetail extends NotebookSummary {
  cells: NotebookCell[];
}

interface CellLiveState {
  status: 'idle' | 'queued' | 'running' | 'completed' | 'error' | 'stopped';
  output: string;
  images?: string[];
  elapsed_sec: number;
  error?: string;
}

interface RunLog {
  ts: string;
  level: string;
  cell_index: number;
  message: string;
}

interface NotebooksPageProps {
  initialRuntimeId?: string;
  initialAccountId?: string;
  initialGpuTier?: string;
  onNavigate: (p: PageKey) => void;
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

const TAG_LABELS: Record<string, { text: string; cls: string }> = {
  drive_mount: { text: '挂载 Google Drive', cls: 'bg-amber-500/15 text-amber-700 dark:text-amber-300' },
  service_launch: { text: '启动服务', cls: 'bg-blue-500/15 text-blue-700 dark:text-blue-300' },
  model_download: { text: '高速模型下载', cls: 'bg-violet-500/15 text-violet-700 dark:text-violet-300' },
  embedded_bundle: { text: '含内嵌数据包', cls: 'bg-slate-500/15 text-slate-600 dark:text-slate-300' },
};

export const NotebooksPage: React.FC<NotebooksPageProps> = ({
  initialRuntimeId,
  initialAccountId,
  initialGpuTier,
  onNavigate,
  onRefreshGlobal,
  onToast,
}) => {
  const [list, setList] = useState<NotebookSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string>('');
  const [detail, setDetail] = useState<NotebookDetail | null>(null);
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [runtimes, setRuntimes] = useState<RuntimeItem[]>([]);

  // Import state
  const [localPath, setLocalPath] = useState('');
  const [importing, setImporting] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Param editing state
  const [paramDraft, setParamDraft] = useState<Record<string, string | number | boolean>>({});
  const [showSecrets, setShowSecrets] = useState<Record<string, boolean>>({});
  const [savingParams, setSavingParams] = useState(false);

  // Drive upload & Real-time Streaming Execution state
  const [boundRuntimeId, setBoundRuntimeId] = useState(initialRuntimeId || '');
  const [driveAccId, setDriveAccId] = useState(initialAccountId || '');
  const [uploadingDrive, setUploadingDrive] = useState(false);
  const [selectedCells, setSelectedCells] = useState<number[]>([]);
  const [execMode, setExecMode] = useState<'colab_kernel' | 'local_python' | 'dry_run'>(
    initialRuntimeId || initialGpuTier ? 'colab_kernel' : 'dry_run'
  );
  const [accelerator, setAccelerator] = useState(() => {
    if (!initialGpuTier) return 'T4';
    if (initialGpuTier.startsWith('G4')) return 'G4';
    if (initialGpuTier.startsWith('H100')) return 'H100';
    if (initialGpuTier.startsWith('A100')) return 'A100';
    if (initialGpuTier.startsWith('L4')) return 'L4';
    if (initialGpuTier.startsWith('CPU')) return 'CPU';
    return 'T4';
  });
  const [highRam, setHighRam] = useState(true);
  const [autoStopRuntime, setAutoStopRuntime] = useState(false);
  const [running, setRunning] = useState(false);
  const [cellLive, setCellLive] = useState<Record<number, CellLiveState>>({});
  const [runLogs, setRunLogs] = useState<RunLog[]>([]);

  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;

  const loadBase = useCallback(async () => {
    try {
      const [nbRes, accRes, rtRes] = await Promise.all([
        apiFetch<{ notebooks: NotebookSummary[]; running: boolean }>('/api/notebooks'),
        apiFetch<{ accounts: AccountItem[] }>('/api/accounts'),
        apiFetch<{ runtimes: RuntimeItem[] }>('/api/runtimes'),
      ]);
      setList(nbRes.notebooks);
      setRunning(nbRes.running);
      setAccounts(accRes.accounts);
      setRuntimes(rtRes.runtimes || []);

      if (!driveAccId && accRes.accounts.length > 0) {
        const oauthAcc = accRes.accounts.find((a) => a.has_token) || accRes.accounts[0];
        setDriveAccId(oauthAcc.id);
      }
      if (!selectedId && nbRes.notebooks.length > 0) {
        setSelectedId(nbRes.notebooks[0].id);
      }
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [driveAccId, onToast, selectedId]);

  useEffect(() => {
    if (initialRuntimeId) {
      setBoundRuntimeId(initialRuntimeId);
      setExecMode('colab_kernel');
    }
  }, [initialRuntimeId]);

  useEffect(() => {
    loadBase();
  }, [loadBase]);

  const loadDetail = useCallback(
    async (id: string) => {
      if (!id) {
        setDetail(null);
        return;
      }
      try {
        const [detRes, liveRes] = await Promise.all([
          apiFetch<{ notebook: NotebookDetail }>(`/api/notebooks/${id}`),
          apiFetch<{ running: boolean; cells: Record<string, CellLiveState>; logs: RunLog[] }>(`/api/notebooks/${id}/run-state`),
        ]);
        setDetail(detRes.notebook);
        const draft: Record<string, string | number | boolean> = {};
        const codeIds: number[] = [];
        for (const c of detRes.notebook.cells) {
          if (c.cell_type === 'code') {
            codeIds.push(c.index);
            for (const p of c.params) {
              draft[`${c.index}::${p.name}`] = p.value;
            }
          }
        }
        setParamDraft(draft);
        setSelectedCells(codeIds);
        setRunning(liveRes.running);
        const mapped: Record<number, CellLiveState> = {};
        for (const [k, v] of Object.entries(liveRes.cells || {})) {
          mapped[Number(k)] = v;
        }
        setCellLive(mapped);
        setRunLogs(liveRes.logs || []);
      } catch (e) {
        onToast((e as Error).message, 'err');
      }
    },
    [onToast]
  );

  useEffect(() => {
    if (selectedId) loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  // Real-time SSE stream for per-cell status, per-cell stdout/stderr output chunks, and full timeline logs
  useEffect(() => {
    const es = new EventSource('/api/notebooks/run/stream');
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.kind === 'connected') {
          setRunning(Boolean(msg.running));
          return;
        }
        if (msg.notebook_id && msg.notebook_id !== selectedIdRef.current) return;

        if (msg.kind === 'log') {
          setRunLogs((prev) => [...prev, msg]);
        } else if (msg.kind === 'cell_status') {
          setCellLive((prev) => {
            const cur = prev[msg.cell_index] || { status: 'idle', output: '', elapsed_sec: 0 };
            return {
              ...prev,
              [msg.cell_index]: {
                ...cur,
                status: msg.status,
                elapsed_sec: msg.elapsed_sec ?? cur.elapsed_sec,
                error: msg.error || cur.error,
              },
            };
          });
        } else if (msg.kind === 'cell_output') {
          setCellLive((prev) => {
            const cur = prev[msg.cell_index] || { status: 'running', output: '', images: [], elapsed_sec: 0 };
            return {
              ...prev,
              [msg.cell_index]: {
                ...cur,
                output: msg.full_output !== null && msg.full_output !== undefined ? msg.full_output : cur.output + (msg.text || ''),
              },
            };
          });
        } else if (msg.kind === 'cell_image') {
          setCellLive((prev) => {
            const cur = prev[msg.cell_index] || { status: 'running', output: '', images: [], elapsed_sec: 0 };
            return {
              ...prev,
              [msg.cell_index]: {
                ...cur,
                images: msg.images || cur.images || [],
              },
            };
          });
        } else if (msg.kind === 'status') {
          setRunning(msg.status === 'running');
        }
      } catch {
        // ignore
      }
    };
    return () => es.close();
  }, []);

  const handleUploadFile = async (file: File) => {
    if (!file.name.toLowerCase().endsWith('.ipynb')) {
      return onToast('请选择 .ipynb 格式的 Notebook 文件', 'err');
    }
    setImporting(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await fetch('/api/notebooks/import-upload', { method: 'POST', body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || '导入失败');
      onToast(`成功导入「${data.notebook.name}」（解析出 ${data.notebook.param_count} 个可调参数）`);
      setSelectedId(data.notebook.id);
      await loadBase();
      await loadDetail(data.notebook.id);
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setImporting(false);
    }
  };

  const handleImportPath = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!localPath.trim()) return;
    setImporting(true);
    try {
      const res = await apiFetch<{ notebook: NotebookDetail }>('/api/notebooks/import-path', {
        method: 'POST',
        body: JSON.stringify({ file_path: localPath.trim() }),
      });
      onToast(`成功导入本地剧本「${res.notebook.name}」（${res.notebook.code_cell_count} 个代码单元 / ${res.notebook.param_count} 个参数）`);
      setLocalPath('');
      setSelectedId(res.notebook.id);
      await loadBase();
      await loadDetail(res.notebook.id);
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setImporting(false);
    }
  };

  const handleSaveParams = async () => {
    if (!detail) return;
    setSavingParams(true);
    try {
      const updates = Object.entries(paramDraft).map(([k, v]) => {
        const [cidx, name] = k.split('::');
        return { cell_index: Number(cidx), name, value: v };
      });
      const res = await apiFetch<{ notebook: NotebookDetail; changed_count: number }>(`/api/notebooks/${detail.id}/params`, {
        method: 'PATCH',
        body: JSON.stringify({ updates }),
      });
      setDetail(res.notebook);
      onToast(`已将 ${res.changed_count} 项 #@param 表单参数写回 .ipynb 副本`);
      await loadBase();
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setSavingParams(false);
    }
  };

  const handleUploadDrive = async () => {
    if (!detail) return;
    if (!driveAccId) return onToast('请先在「账号与算力池」授权至少一个 Google 账号', 'err');
    setUploadingDrive(true);
    try {
      const res = await apiFetch<{ colab_url: string; account_alias: string }>(`/api/notebooks/${detail.id}/upload-drive`, {
        method: 'POST',
        body: JSON.stringify({ account_id: driveAccId }),
      });
      onToast(`已上传至账号 ${res.account_alias} 的 Google Drive，正在打开官方 Colab...`);
      await loadBase();
      await loadDetail(detail.id);
      window.open(res.colab_url, '_blank', 'noopener,noreferrer');
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setUploadingDrive(false);
    }
  };

  const handleExportRecipe = async () => {
    if (!detail) return;
    try {
      await apiFetch(`/api/notebooks/${detail.id}/to-recipe`, { method: 'POST' });
      onToast('已转存为「模型配方广场」配方');
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleDelete = async (id: string, name: string) => {
    if (!window.confirm(`确认删除导入的 Notebook「${name}」？（不会影响你本地磁盘原始文件）`)) return;
    try {
      await apiFetch(`/api/notebooks/${id}`, { method: 'DELETE' });
      onToast(`已删除 ${name}`);
      if (selectedId === id) {
        setSelectedId('');
        setDetail(null);
      }
      await loadBase();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleRunCells = async (overrideCells?: number[]) => {
    if (!detail) return;
    const cells = overrideCells || selectedCells;
    if (cells.length === 0) return onToast('请至少勾选一个代码单元格', 'err');
    if (execMode === 'colab_kernel' && !driveAccId) {
      return onToast('使用 Google Colab 云端实时内核前，请先选择一个已授权账号', 'err');
    }
    setRunLogs([]);
    const initCells: Record<number, CellLiveState> = {};
    for (const c of cells) {
      initCells[c] = { status: 'queued', output: '', elapsed_sec: 0 };
    }
    setCellLive(initCells);
    try {
      await apiFetch(`/api/notebooks/${detail.id}/run`, {
        method: 'POST',
        body: JSON.stringify({
          cell_indices: cells,
          exec_mode: execMode,
          account_id: driveAccId,
          runtime_id: boundRuntimeId,
          accelerator,
          high_ram: highRam,
          auto_stop_runtime: autoStopRuntime,
        }),
      });
      setRunning(true);
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleStopRun = async () => {
    await apiFetch('/api/notebooks/run/stop', { method: 'POST' });
    setRunning(false);
  };

  const toggleCell = (idx: number) => {
    setSelectedCells((prev) => (prev.includes(idx) ? prev.filter((x) => x !== idx) : [...prev, idx].sort((a, b) => a - b)));
  };

  const trackedEntries = Object.values(cellLive);
  const doneCount = trackedEntries.filter((s) => s.status === 'completed').length;
  const totalTracked = trackedEntries.length;
  const progressPct = totalTracked > 0 ? Math.round((doneCount / totalTracked) * 100) : 0;

  const currentNotebookParams: CurrentNotebookParam[] = detail
    ? detail.cells
        .filter((c) => c.cell_type === 'code')
        .flatMap((c) =>
          c.params.map((p) => ({
            cell_index: c.index,
            name: p.name,
            value: paramDraft[`${c.index}::${p.name}`] ?? p.value,
          }))
        )
    : [];

  return (
    <div className="space-y-5">
      {/* Top Import Strip */}
      <div className="card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <BookOpen className="w-4 h-4 text-blue-600" />
            <div>
              <div className="text-sm font-semibold">Colab Notebook (.ipynb) 导入与实时流式运行中心</div>
              <div className="text-xs text-[var(--text-muted)]">
                支持 ComfyUI / Stable Diffusion / LLM 等任意 Colab `.ipynb` 单文件工作站 · 自动解析 #@param 表单 · 实时逐格查看 stdout/stderr 运行全过程
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <input
              ref={fileInputRef}
              type="file"
              accept=".ipynb"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) handleUploadFile(f);
                e.target.value = '';
              }}
            />
            <button
              type="button"
              disabled={importing}
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer disabled:opacity-50"
            >
              <FileUp className="w-4 h-4" /> 选择 / 上传 .ipynb 文件
            </button>
          </div>
        </div>

        <form onSubmit={handleImportPath} className="flex flex-wrap gap-2 text-xs">
          <div className="relative flex-1 min-w-[280px]">
            <FolderOpen className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-muted)]" />
            <input
              value={localPath}
              onChange={(e) => setLocalPath(e.target.value)}
              placeholder="或粘贴本机 .ipynb 完整路径，例如：C:\path\to\ComfyUI_Colab.ipynb"
              className="w-full pl-9 pr-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm font-mono"
            />
          </div>
          <button
            type="submit"
            disabled={importing || !localPath.trim()}
            className="px-4 py-2 rounded-xl border border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300 font-semibold hover:bg-blue-500/20 cursor-pointer disabled:opacity-40"
          >
            {importing ? '解析导入中...' : '从本地路径导入'}
          </button>
        </form>
      </div>

      {/* 当前剧本 #@param 预设 + 跨剧本串行队列（全程保活不自动停卡） */}
      <NotebookPresetsQueuePanel
        notebookId={detail?.id || ''}
        currentParams={currentNotebookParams}
        notebooks={list}
        runtimes={runtimes}
        initialRuntimeId={boundRuntimeId}
        onToast={onToast}
        onApplied={async () => {
          if (selectedId) await loadDetail(selectedId);
        }}
        refreshKey={`${selectedId}-${boundRuntimeId}`}
      />

      {/* Main Split: Library + Inspector */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
        {/* Left: Notebook Library */}
        <div className="card p-4 xl:col-span-3 space-y-2.5">
          <div className="text-xs font-semibold text-[var(--text-secondary)]">已导入剧本库 ({list.length})</div>
          {list.length === 0 ? (
            <div className="card-muted p-6 text-center text-xs text-[var(--text-muted)] leading-relaxed">
              尚未导入任何 `.ipynb` 文件。
              <br />
              可点击上方按钮上传或直接粘贴本机路径导入。
            </div>
          ) : (
            <div className="space-y-2">
              {list.map((nb) => (
                <div
                  key={nb.id}
                  onClick={() => setSelectedId(nb.id)}
                  className={`p-3 rounded-xl border cursor-pointer transition-colors space-y-1.5 ${
                    selectedId === nb.id
                      ? 'border-blue-500 bg-blue-500/8'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)]'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="text-xs font-bold leading-snug line-clamp-2">{nb.name}</div>
                    <button
                      type="button"
                      title={`删除 ${nb.filename}`}
                      aria-label={`删除 ${nb.filename}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleDelete(nb.id, nb.filename);
                      }}
                      className="p-1 rounded hover:text-rose-600 text-[var(--text-muted)] shrink-0 cursor-pointer"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <div className="text-[11px] font-mono text-[var(--text-muted)] truncate">{nb.filename}</div>
                  <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                    <span className="px-1.5 py-0.5 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)]">
                      {(nb.size_bytes / 1024).toFixed(0)} KB
                    </span>
                    <span className="px-1.5 py-0.5 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)]">
                      {nb.code_cell_count} 格 · {nb.param_count} 参
                    </span>
                    {nb.colab_url && (
                      <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-semibold">
                        已同步 {nb.drive_account_alias}
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Right: Notebook Inspector & Live Runner */}
        <div className="xl:col-span-9 space-y-5">
          {!detail ? (
            <div className="card p-10 text-center text-sm text-[var(--text-muted)]">
              请在左侧选择一个已导入的 `.ipynb` 剧本，或在上方直接导入本地 `.ipynb` 文件。
            </div>
          ) : (
            <>
              {/* Notebook Header & Real-Time Execution Control Bar */}
              <div className="card p-5 space-y-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-1 min-w-0 flex-1">
                    <div className="text-base font-bold">{detail.name}</div>
                    <div className="text-xs text-[var(--text-muted)]">
                      文件：<code className="font-mono">{detail.filename}</code> · {(detail.size_bytes / 1024).toFixed(1)} KB · 共{' '}
                      {detail.cell_count} 格（{detail.code_cell_count} 代码格 / {detail.param_count} 个 #@param 表单参数）· 端口 :{detail.detected_port} · 更新于 {formatTimeShort(detail.updated_at)}
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <button
                      type="button"
                      onClick={handleExportRecipe}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)] cursor-pointer"
                    >
                      <Sparkles className="w-3.5 h-3.5 text-amber-500" /> 转存为配方
                    </button>
                    <a
                      href={`/api/notebooks/${detail.id}/download`}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)] no-underline text-[var(--text-primary)]"
                    >
                      <Download className="w-3.5 h-3.5" /> 下载 .ipynb
                    </a>
                  </div>
                </div>

                {/* Live Execution Engine Selector + Google Drive Upload */}
                <div className="card-muted p-4 space-y-3 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-[var(--text-primary)]">执行模式：</span>
                      <select
                        value={execMode}
                        onChange={(e) => setExecMode(e.target.value as 'colab_kernel' | 'local_python' | 'dry_run')}
                        className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] font-medium"
                      >
                        <option value="colab_kernel">真实 Google Colab 云端内核（逐格实时回显输出）</option>
                        <option value="local_python">本机 Python 实时子进程流式执行</option>
                        <option value="dry_run">快速流程预演（检查参数与步骤 · 零 CU 消耗）</option>
                      </select>

                      {accounts.length > 0 ? (
                        <select
                          value={driveAccId}
                          onChange={(e) => setDriveAccId(e.target.value)}
                          className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)]"
                        >
                          {accounts.map((a) => (
                            <option key={a.id} value={a.id}>
                              账号 {a.alias} ({a.cu_balance} CU)
                            </option>
                          ))}
                        </select>
                      ) : (
                        <button
                          type="button"
                          onClick={() => onNavigate('accounts')}
                          className="text-blue-600 dark:text-blue-400 font-semibold hover:underline cursor-pointer"
                        >
                          去授权 Google 账号 →
                        </button>
                      )}

                      {execMode === 'colab_kernel' && (
                        <select
                          value={accelerator}
                          onChange={(e) => setAccelerator(e.target.value)}
                          className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] font-mono"
                        >
                          {['CPU', 'T4', 'L4', 'A100', 'H100', 'G4'].map((g) => (
                            <option key={g} value={g}>
                              硬件：{g}
                            </option>
                          ))}
                        </select>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {running ? (
                        <button
                          type="button"
                          onClick={handleStopRun}
                          className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl bg-rose-600 text-white font-semibold hover:bg-rose-700 cursor-pointer"
                        >
                          <Square className="w-3.5 h-3.5 fill-current" /> 停止运行
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => handleRunCells()}
                          className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer shadow-xs"
                        >
                          <Play className="w-3.5 h-3.5 fill-current" /> 实时运行已勾选 ({selectedCells.length} 格)
                        </button>
                      )}

                      {detail.colab_url && (
                        <a
                          href={detail.colab_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-emerald-600 text-white font-semibold hover:bg-emerald-700 no-underline"
                        >
                          <ExternalLink className="w-3.5 h-3.5" /> 打开 Colab ({detail.drive_account_alias})
                        </a>
                      )}
                      <button
                        type="button"
                        disabled={uploadingDrive || accounts.length === 0}
                        onClick={handleUploadDrive}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300 font-semibold hover:bg-blue-500/20 cursor-pointer disabled:opacity-50"
                      >
                        <CloudUpload className="w-3.5 h-3.5" />
                        {uploadingDrive ? '上传中...' : detail.colab_url ? '同步到 Colab' : '上传至 Drive 打开'}
                      </button>
                    </div>
                  </div>

                  {execMode === 'colab_kernel' && (
                    <div className="flex flex-wrap items-center gap-4 text-[var(--text-secondary)]">
                      {boundRuntimeId && (
                        <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-xl bg-emerald-500/15 border border-emerald-500/35 text-emerald-700 dark:text-emerald-300 font-semibold">
                          <span>已绑定已抢算力卡（复用原内核，绝不重新申请/丢卡）</span>
                          <button
                            type="button"
                            onClick={() => setBoundRuntimeId('')}
                            className="underline text-[11px] hover:opacity-80 cursor-pointer"
                          >
                            解除绑定
                          </button>
                        </div>
                      )}
                      <label className="inline-flex items-center gap-2 cursor-pointer font-semibold text-indigo-700 dark:text-indigo-300">
                        <input
                          type="checkbox"
                          checked={highRam}
                          onChange={(e) => setHighRam(e.target.checked)}
                          className="accent-indigo-600"
                        />
                        <span>高内存规格 High-RAM（默认开启）</span>
                      </label>
                      <label className="inline-flex items-center gap-2 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={autoStopRuntime}
                          onChange={(e) => setAutoStopRuntime(e.target.checked)}
                          className="accent-blue-600"
                        />
                        <span>运行完成后自动释放云端实例（默认关闭：抢到的算力卡将持续保活，除非你手动停止）</span>
                      </label>
                    </div>
                  )}

                  {/* Overall Real-Time Progress Bar */}
                  {totalTracked > 0 && (
                    <div className="pt-2 border-t border-[var(--border-subtle)] space-y-1.5">
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="font-semibold flex items-center gap-1.5">
                          {running ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin text-blue-600" />
                          ) : (
                            <Activity className="w-3.5 h-3.5 text-emerald-500" />
                          )}
                          实时运行进度：已完成 {doneCount} / {totalTracked} 格（{progressPct}%）
                        </span>
                        <span className="text-[var(--text-muted)]">每个单元格下方均可实时展开查看逐行输出</span>
                      </div>
                      <div className="h-1.5 rounded-full bg-[var(--bg-surface)] overflow-hidden">
                        <div className="h-full rounded-full bg-blue-600 transition-all duration-300" style={{ width: `${progressPct}%` }} />
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {/* Cells, Visual #@param Form Editor & Per-Cell Real-Time Output Stream */}
              <div className="card p-5 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="text-sm font-semibold">单元格、Colab `#@param` 参数与逐格实时输出</div>
                    <div className="text-xs text-[var(--text-muted)]">点击任意单元格的「运行此格」或顶部「实时运行已勾选」，每个单元格下方将实时滚动显示运行过程与日志</div>
                  </div>
                  {detail.param_count > 0 && (
                    <button
                      type="button"
                      disabled={savingParams}
                      onClick={handleSaveParams}
                      className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl bg-emerald-600 text-white text-xs font-semibold hover:bg-emerald-700 cursor-pointer disabled:opacity-50"
                    >
                      <Save className="w-3.5 h-3.5" /> {savingParams ? '正在写回...' : '保存全部 #@param 参数'}
                    </button>
                  )}
                </div>

                <div className="space-y-3">
                  {detail.cells
                    .filter((c) => c.cell_type === 'code')
                    .map((cell) => {
                      const checked = selectedCells.includes(cell.index);
                      const live = cellLive[cell.index];
                      return (
                        <div
                          key={cell.index}
                          className={`card-muted p-4 space-y-3 border transition-colors ${
                            live?.status === 'running'
                              ? 'border-blue-500 ring-1 ring-blue-500/30'
                              : live?.status === 'error'
                                ? 'border-rose-500/60'
                                : ''
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <label className="flex items-center gap-2 cursor-pointer min-w-0 flex-1">
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => toggleCell(cell.index)}
                                className="accent-blue-600 shrink-0"
                              />
                              <span className="font-mono text-xs px-1.5 py-0.5 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] shrink-0">
                                Cell #{cell.index}
                              </span>
                              <span className="text-sm font-semibold truncate">{cell.title}</span>
                            </label>
                            <div className="flex flex-wrap items-center gap-1.5">
                              {live && <CellStatusBadge live={live} />}
                              {cell.tags.map((t) => {
                                const info = TAG_LABELS[t];
                                return info ? (
                                  <span key={t} className={`text-[10px] px-2 py-0.5 rounded-full font-semibold ${info.cls}`}>
                                    {info.text}
                                  </span>
                                ) : null;
                              })}
                              <span className="text-[11px] text-[var(--text-muted)] font-mono">
                                {(cell.char_count / 1024).toFixed(1)} KB
                              </span>
                              <button
                                type="button"
                                disabled={running}
                                onClick={() => handleRunCells([cell.index])}
                                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer disabled:opacity-50"
                              >
                                <Play className="w-3 h-3 fill-current" /> 运行此格
                              </button>
                            </div>
                          </div>

                          {/* Colab #@param Form Grid */}
                          {cell.params.length > 0 && (
                            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 p-3 rounded-xl bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-xs">
                              {cell.params.map((p) => {
                                const key = `${cell.index}::${p.name}`;
                                const curVal = paramDraft[key] ?? p.value;
                                return (
                                  <div key={key} className="space-y-1">
                                    <div className="flex items-center justify-between">
                                      <span className="font-mono font-semibold text-[var(--text-secondary)]">{p.name}</span>
                                      {p.is_secret && (
                                        <button
                                          type="button"
                                          onClick={() => setShowSecrets((s) => ({ ...s, [key]: !s[key] }))}
                                          className="text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                                          title="显示/隐藏密钥"
                                        >
                                          {showSecrets[key] ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                                        </button>
                                      )}
                                    </div>
                                    {p.type === 'select' ? (
                                      <select
                                        value={String(curVal)}
                                        onChange={(e) => setParamDraft((d) => ({ ...d, [key]: e.target.value }))}
                                        className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs"
                                      >
                                        {p.options.map((opt) => (
                                          <option key={String(opt)} value={String(opt)}>
                                            {String(opt)}
                                          </option>
                                        ))}
                                      </select>
                                    ) : p.type === 'boolean' ? (
                                      <label className="inline-flex items-center gap-2 py-1 cursor-pointer">
                                        <input
                                          type="checkbox"
                                          checked={Boolean(curVal)}
                                          onChange={(e) => setParamDraft((d) => ({ ...d, [key]: e.target.checked }))}
                                          className="accent-blue-600"
                                        />
                                        <span>{Boolean(curVal) ? '已开启 (True)' : '已关闭 (False)'}</span>
                                      </label>
                                    ) : p.type === 'integer' || p.type === 'number' ? (
                                      <input
                                        type="number"
                                        value={Number(curVal)}
                                        onChange={(e) => setParamDraft((d) => ({ ...d, [key]: Number(e.target.value) }))}
                                        className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs font-mono"
                                      />
                                    ) : (
                                      <input
                                        type={p.is_secret && !showSecrets[key] ? 'password' : 'text'}
                                        value={String(curVal)}
                                        onChange={(e) => setParamDraft((d) => ({ ...d, [key]: e.target.value }))}
                                        className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs font-mono"
                                      />
                                    )}
                                  </div>
                                );
                              })}
                            </div>
                          )}

                          {/* Per-Cell Real-Time Streaming Output Box (Text + Inline Rich Images) */}
                          {live && (live.output || (live.images && live.images.length > 0) || live.status === 'running' || live.status === 'error') && (
                            <div className="rounded-xl overflow-hidden border border-slate-700/70 bg-[#0b1220] text-slate-100">
                              <div className="px-3 py-1.5 bg-slate-900/90 border-b border-slate-800 flex items-center justify-between text-[11px] text-slate-400">
                                <span className="inline-flex items-center gap-1.5 font-mono">
                                  <Terminal className="w-3 h-3 text-emerald-400" />
                                  Cell #{cell.index} 实时输出流
                                </span>
                                <span>{live.elapsed_sec > 0 ? `${live.elapsed_sec}s` : live.status === 'running' ? '输出中...' : ''}</span>
                              </div>
                              <pre className="m-0 p-3 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap max-h-[240px] overflow-y-auto term-scroll text-slate-200">
                                {live.output || (live.status === 'running' ? '正在等待内核输出...' : '')}
                              </pre>
                              {live.images && live.images.length > 0 && (
                                <div className="px-3 pb-3 pt-1 border-t border-slate-800/80 grid grid-cols-2 sm:grid-cols-3 gap-2">
                                  {live.images.map((src, iidx) => (
                                    <a key={iidx} href={src} target="_blank" rel="noreferrer" className="block rounded-lg overflow-hidden border border-slate-700 bg-black/40">
                                      <img src={src} alt={`Cell ${cell.index} 输出图 ${iidx + 1}`} className="w-full h-32 object-contain" />
                                    </a>
                                  ))}
                                </div>
                              )}
                            </div>
                          )}

                          {/* Collapsible Code Preview */}
                          <details className="text-xs">
                            <summary className="cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] inline-flex items-center gap-1 select-none">
                              <Code2 className="w-3.5 h-3.5" /> 查看源码预览（{cell.line_count} 行）
                            </summary>
                            <pre className="mt-2 p-3 rounded-xl bg-slate-950 text-slate-200 font-mono text-[11px] overflow-auto max-h-[240px]">
                              {cell.preview}
                            </pre>
                          </details>
                        </div>
                      );
                    })}
                </div>
              </div>

              {/* Unified Chronological SSE Timeline Log */}
              <div className="rounded-2xl overflow-hidden border border-slate-700/60 bg-[#0f172a] text-slate-100">
                <div className="px-4 py-2.5 bg-[#1e293b]/80 border-b border-slate-700 flex items-center justify-between text-xs">
                  <span className="font-semibold">全局实时运行时间线（SSE 同步）</span>
                  <span className="text-[11px] text-slate-400">{runLogs.length} 条事件</span>
                </div>
                <div className="p-4 h-[180px] overflow-y-auto font-mono text-xs space-y-1.5 term-scroll">
                  {runLogs.length === 0 ? (
                    <div className="text-slate-500 py-6 text-center">
                      选择顶部执行模式并点击「实时运行已勾选」，即可逐格实时查看运行进度与完整终端输出。
                    </div>
                  ) : (
                    runLogs.map((l, idx) => (
                      <div key={idx} className="flex items-start gap-2">
                        <span className="text-slate-500 shrink-0">[{l.ts}]</span>
                        <span
                          className={
                            l.level === 'success'
                              ? 'text-emerald-300'
                              : l.level === 'error'
                                ? 'text-rose-300'
                                : l.level === 'warn'
                                  ? 'text-amber-300'
                                  : 'text-slate-200'
                          }
                        >
                          {l.message}
                        </span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};

const CellStatusBadge: React.FC<{ live: CellLiveState }> = ({ live }) => {
  if (live.status === 'running') {
    return (
      <span className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full bg-blue-500/20 text-blue-600 dark:text-blue-300 font-semibold">
        <Loader2 className="w-3 h-3 animate-spin" /> 运行中
      </span>
    );
  }
  if (live.status === 'completed') {
    return (
      <span className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-semibold">
        <CheckCircle2 className="w-3 h-3" /> 完成 {live.elapsed_sec}s
      </span>
    );
  }
  if (live.status === 'error') {
    return (
      <span className="inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-600 dark:text-rose-300 font-semibold">
        <XCircle className="w-3 h-3" /> 失败
      </span>
    );
  }
  if (live.status === 'queued') {
    return (
      <span className="text-[10px] px-2 py-0.5 rounded-full bg-slate-500/15 text-slate-600 dark:text-slate-300 font-medium">
        排队中
      </span>
    );
  }
  return null;
};
