import { useCallback, useEffect, useState } from 'react';
import {
  Camera,
  Clock,
  Download,
  HardDrive,
  Layers,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Trash2,
} from 'lucide-react';
import { apiFetch, formatTimeShort } from '../../api';
import type { EnvSnapshotItem, RuntimeItem } from '../../types';

interface Props {
  runtimes: RuntimeItem[];
  onToast?: (message: string, tone?: 'ok' | 'err') => void;
  refreshKey?: string | number;
}

function errText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function pickRuntimeId(rt: RuntimeItem): string {
  return String(rt.id ?? '');
}

function runtimeLabel(rt: RuntimeItem): string {
  const alias = rt.account_alias || rt.account_id || pickRuntimeId(rt);
  const tier = rt.gpu_tier || '';
  const region = rt.region_name || rt.region_code || '';
  const extra = [tier, region].filter(Boolean).join(' / ');
  return extra ? `${alias} · ${extra}` : alias;
}

function isRunning(rt: RuntimeItem): boolean {
  return String(rt.status || '').toLowerCase() === 'running';
}

function formatBytes(bytes?: number | null): string {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

export default function EnvSnapshotsPanel({ runtimes, onToast, refreshKey }: Props) {
  const [snapshots, setSnapshots] = useState<EnvSnapshotItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [name, setName] = useState('');
  const [sourceId, setSourceId] = useState('');
  const [targets, setTargets] = useState<Record<string, string>>({});
  const [creating, setCreating] = useState(false);
  const [restoringId, setRestoringId] = useState('');
  const [deletingId, setDeletingId] = useState('');
  const [notice, setNotice] = useState<{ text: string; type: 'ok' | 'err' } | null>(null);

  const notify = useCallback(
    (text: string, type: 'ok' | 'err' = 'ok') => {
      setNotice({ text, type });
      onToast?.(text, type);
    },
    [onToast],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const res = await apiFetch<{ snapshots?: EnvSnapshotItem[] } | EnvSnapshotItem[]>('/api/env-snapshots');
      const list = Array.isArray(res) ? res : res.snapshots || [];
      setSnapshots(list);
    } catch (e) {
      setError(errText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, refreshKey]);

  useEffect(() => {
    if (!sourceId && runtimes.length > 0) {
      const running = runtimes.find(isRunning) || runtimes[0];
      setSourceId(pickRuntimeId(running));
    }
  }, [runtimes, sourceId]);

  const snapshotSource = (snap: EnvSnapshotItem): string => {
    const rid = String(snap.source_runtime_id ?? snap.runtime_id ?? '');
    const rt = runtimes.find((r) => pickRuntimeId(r) === rid);
    if (rt) return runtimeLabel(rt);
    return snap.source_label || snap.runtime_label || snap.account_alias || rid || '未知来源卡';
  };

  const handleCreate = async () => {
    const trimmed = name.trim();
    if (!trimmed) {
      notify('请先填写快照名称', 'err');
      return;
    }
    if (!sourceId) {
      notify('请选择要保存环境的来源算力卡', 'err');
      return;
    }
    setCreating(true);
    try {
      await apiFetch(`/api/runtimes/${encodeURIComponent(sourceId)}/env-snapshots`, {
        method: 'POST',
        body: JSON.stringify({ name: trimmed }),
      });
      notify(`快照「${trimmed}」已创建`);
      setName('');
      await load();
    } catch (e) {
      notify(`创建快照失败：${errText(e)}`, 'err');
    } finally {
      setCreating(false);
    }
  };

  const handleRestore = async (snap: EnvSnapshotItem) => {
    const snapName = snap.name || snap.id;
    const targetId = targets[snap.id] || '';
    if (!targetId) {
      notify('请先在快照卡片上选择要恢复到的目标卡', 'err');
      return;
    }
    const target = runtimes.find((r) => pickRuntimeId(r) === targetId);
    const targetText = target ? runtimeLabel(target) : targetId;
    if (!window.confirm(`确认将快照「${snapName}」恢复到「${targetText}」？目标卡现有环境会被快照内容覆盖。`)) {
      return;
    }
    setRestoringId(snap.id);
    try {
      const res = await apiFetch<{ message?: string }>(`/api/env-snapshots/${encodeURIComponent(snap.id)}/restore`, {
        method: 'POST',
        body: JSON.stringify({ target_runtime_id: targetId }),
      });
      notify(res.message || `快照「${snapName}」已恢复到「${targetText}」`);
    } catch (e) {
      notify(`恢复快照失败：${errText(e)}`, 'err');
    } finally {
      setRestoringId('');
    }
  };

  const handleDelete = async (snap: EnvSnapshotItem) => {
    const snapName = snap.name || snap.id;
    if (!window.confirm(`确认删除快照「${snapName}」？删除后不可恢复。`)) return;
    setDeletingId(snap.id);
    try {
      await apiFetch(`/api/env-snapshots/${encodeURIComponent(snap.id)}`, { method: 'DELETE' });
      notify(`快照「${snapName}」已删除`);
      await load();
    } catch (e) {
      notify(`删除快照失败：${errText(e)}`, 'err');
    } finally {
      setDeletingId('');
    }
  };

  return (
    <section className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
            <Camera size={15} className="text-indigo-500" />
            环境快照
          </h3>
          <p className="text-[11px] text-[var(--text-muted)] mt-0.5">
            保存已抢卡里的环境和依赖，一键迁移恢复到另一张卡，省去重复安装。
          </p>
        </div>
        <button
          type="button"
          className="btn-secondary !py-1 !px-2.5 text-xs flex items-center gap-1"
          onClick={() => void load()}
          disabled={loading}
        >
          <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
          刷新
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-2.5">
        <input
          className="input flex-1 min-w-[150px] !py-1.5 text-xs"
          placeholder="快照名称，如：ComfyUI + 模型依赖"
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !creating) void handleCreate();
          }}
        />
        <select
          className="input !py-1.5 text-xs max-w-[230px]"
          value={sourceId}
          onChange={(e) => setSourceId(e.target.value)}
          aria-label="快照来源算力卡"
        >
          <option value="">选择来源卡</option>
          {runtimes.map((rt) => (
            <option key={pickRuntimeId(rt)} value={pickRuntimeId(rt)}>
              {runtimeLabel(rt)}
              {isRunning(rt) ? '' : `（${rt.status || '非运行'}）`}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="btn-primary !py-1.5 !px-3 text-xs flex items-center gap-1"
          onClick={() => void handleCreate()}
          disabled={creating || !name.trim() || !sourceId}
        >
          {creating ? <Loader2 size={12} className="animate-spin" /> : <Plus size={13} />}
          创建快照
        </button>
      </div>

      {error && (
        <div className="text-xs text-red-500 bg-red-500/10 border border-red-500/20 rounded-lg px-3 py-2">
          加载环境快照失败：{error}
        </div>
      )}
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

      {loading ? (
        <div className="flex items-center gap-2 text-xs text-[var(--text-muted)] py-2">
          <Loader2 size={13} className="animate-spin" />
          正在读取快照列表…
        </div>
      ) : snapshots.length === 0 ? (
        <div className="rounded-lg border border-dashed border-[var(--border-subtle)] px-3 py-4 text-center text-xs text-[var(--text-muted)]">
          还没有环境快照。选一张已安装好环境的卡，填个名字保存第一份吧。
        </div>
      ) : (
        <div className="grid gap-2">
          {snapshots.map((snap) => {
            const targetId = targets[snap.id] || '';
            const busyRestore = restoringId === snap.id;
            const busyDelete = deletingId === snap.id;
            return (
              <div
                key={snap.id}
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-3 flex flex-col gap-2"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <Camera size={14} className="text-indigo-500 shrink-0" />
                  <span className="text-xs font-semibold text-[var(--text-primary)] break-all">
                    {snap.name || snap.id}
                  </span>
                  {(snap.snapshot_type || snap.kind) && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-indigo-500/10 text-indigo-500 border border-indigo-500/20">
                      {snap.snapshot_type || snap.kind}
                    </span>
                  )}
                  {snap.mode && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-[var(--bg-card)] text-[var(--text-muted)] border border-[var(--border-subtle)]">
                      {snap.mode}
                    </span>
                  )}
                  <span className="ml-auto text-[10px] text-[var(--text-muted)] flex items-center gap-1 whitespace-nowrap">
                    <Clock size={11} />
                    {formatTimeShort(snap.created_at || snap.updated_at || '')}
                  </span>
                </div>

                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--text-secondary)]">
                  <span className="flex items-center gap-1">
                    <Layers size={11} className="text-[var(--text-muted)]" />
                    来源卡：{snapshotSource(snap)}
                  </span>
                  <span className="flex items-center gap-1">
                    <HardDrive size={11} className="text-[var(--text-muted)]" />
                    {formatBytes(snap.size_bytes)}
                  </span>
                  {typeof snap.file_count === 'number' && (
                    <span className="text-[var(--text-muted)]">{snap.file_count} 个文件</span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-[var(--border-subtle)]">
                  <a
                    href={`/api/env-snapshots/${encodeURIComponent(snap.id)}/download`}
                    className="btn-secondary !py-1 !px-2.5 text-xs flex items-center gap-1"
                    download
                  >
                    <Download size={12} />
                    下载 ZIP
                  </a>
                  <select
                    className="input !py-1 !px-2 text-xs max-w-[200px]"
                    value={targetId}
                    onChange={(e) => setTargets((prev) => ({ ...prev, [snap.id]: e.target.value }))}
                    aria-label={`快照 ${snap.name || snap.id} 的恢复目标卡`}
                  >
                    <option value="">选择恢复目标卡</option>
                    {runtimes.map((rt) => (
                      <option key={pickRuntimeId(rt)} value={pickRuntimeId(rt)}>
                        {runtimeLabel(rt)}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="btn-primary !py-1 !px-2.5 text-xs flex items-center gap-1"
                    onClick={() => void handleRestore(snap)}
                    disabled={!targetId || busyRestore || busyDelete}
                  >
                    {busyRestore ? <Loader2 size={12} className="animate-spin" /> : <RotateCcw size={12} />}
                    一键恢复
                  </button>
                  <button
                    type="button"
                    className="ml-auto text-xs text-red-500 hover:bg-red-500/10 rounded-md px-2 py-1 flex items-center gap-1 disabled:opacity-50"
                    onClick={() => void handleDelete(snap)}
                    disabled={busyDelete || busyRestore}
                  >
                    {busyDelete ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
                    删除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
