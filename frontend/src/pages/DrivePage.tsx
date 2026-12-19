import React, { useCallback, useEffect, useState } from 'react';
import {
  Cloud,
  Download,
  ExternalLink,
  FileCode2,
  FileText,
  Folder,
  FolderOpen,
  HardDrive,
  Image,
  RefreshCw,
  Search,
  Trash2,
} from 'lucide-react';
import { apiFetch, formatTimeShort } from '../api';
import type { AccountItem } from '../types';

interface DriveFileItem {
  id: string;
  name: string;
  mime_type: string;
  kind: 'folder' | 'notebook' | 'media' | 'file';
  size_bytes: number;
  modified_time: string;
  web_view_link: string;
  colab_url: string;
}

interface DrivePayload {
  account_id: string;
  account_alias: string;
  account_email: string;
  drive_api_status?: 'ok' | 'quota_project_required' | 'error';
  drive_api_notice?: string;
  quota_project_id?: string;
  quota: {
    usage_gb: number;
    limit_gb: number;
    usage_pct: number;
  };
  files: DriveFileItem[];
  downloads_dir: string;
  local_downloads: Array<{ name: string; size_bytes: number; path: string }>;
}

interface DrivePageProps {
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '-';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export const DrivePage: React.FC<DrivePageProps> = ({ onToast }) => {
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [accountId, setAccountId] = useState('');
  const [query, setQuery] = useState('');
  const [data, setData] = useState<DrivePayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState('');
  const [quotaProjectDraft, setQuotaProjectDraft] = useState('');
  const [savingProject, setSavingProject] = useState(false);

  const loadAccounts = useCallback(async () => {
    try {
      const res = await apiFetch<{ accounts: AccountItem[] }>('/api/accounts');
      setAccounts(res.accounts);
      setAccountId((prev) => {
        if (prev && res.accounts.some((a) => a.id === prev)) return prev;
        const oauthAcc = res.accounts.find((a) => a.has_token) || res.accounts[0];
        return oauthAcc ? oauthAcc.id : '';
      });
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [onToast]);

  const loadDrive = useCallback(
    async (accId: string, q: string) => {
      if (!accId) {
        setData(null);
        return;
      }
      setLoading(true);
      setErrorMsg('');
      try {
        const qs = new URLSearchParams({ account_id: accId });
        if (q.trim()) qs.set('q', q.trim());
        const res = await apiFetch<DrivePayload>(`/api/drive/files?${qs.toString()}`);
        setData(res);
        setQuotaProjectDraft(res.quota_project_id || '');
      } catch (e) {
        const msg = (e as Error).message;
        setErrorMsg(msg);
        setData(null);
      } finally {
        setLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    loadAccounts();
  }, [loadAccounts]);

  useEffect(() => {
    if (!accountId) return;
    const targetAcc = accounts.find((a) => a.id === accountId);
    if (targetAcc && !targetAcc.has_token) {
      setData(null);
      setErrorMsg('当前账号尚未完成真实 Google OAuth 授权，请先在「账号与算力池」一键授权后再浏览云端网盘。');
      return;
    }
    loadDrive(accountId, '');
  }, [accountId, accounts, loadDrive]);

  const handleSearch = (e: React.FormEvent) => {
    e.preventDefault();
    if (accountId) loadDrive(accountId, query);
  };

  const handleSaveQuotaProject = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingProject(true);
    try {
      await apiFetch('/api/settings', {
        method: 'PATCH',
        body: JSON.stringify({ updates: { drive_quota_project: quotaProjectDraft.trim() } }),
      });
      onToast(quotaProjectDraft.trim() ? `已保存 GCP 配额项目 ID：${quotaProjectDraft.trim()}` : '已清空自定义 GCP 配额项目 ID');
      if (accountId) await loadDrive(accountId, query);
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setSavingProject(false);
    }
  };

  const handleDownload = async (file: DriveFileItem) => {
    if (!accountId) return;
    setBusyId(file.id);
    try {
      const res = await apiFetch<{ filename: string; saved_path: string; size_bytes: number }>('/api/drive/download', {
        method: 'POST',
        body: JSON.stringify({ account_id: accountId, file_id: file.id, filename: file.name }),
      });
      onToast(`已下载「${res.filename}」(${formatBytes(res.size_bytes)}) 到 ${res.saved_path}`);
      await loadDrive(accountId, query);
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (file: DriveFileItem) => {
    if (!accountId) return;
    if (!window.confirm(`确认从 Google Drive 永久删除「${file.name}」？此操作不可撤销。`)) return;
    setBusyId(file.id);
    try {
      await apiFetch(`/api/drive/files/${encodeURIComponent(file.id)}?account_id=${encodeURIComponent(accountId)}`, {
        method: 'DELETE',
      });
      onToast(`已从 Google Drive 删除「${file.name}」`);
      await loadDrive(accountId, query);
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setBusyId(null);
    }
  };

  const renderKindBadge = (kind: DriveFileItem['kind']) => {
    if (kind === 'folder') {
      return (
        <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 font-semibold">
          <Folder className="w-3 h-3" /> 文件夹
        </span>
      );
    }
    if (kind === 'notebook') {
      return (
        <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-blue-500/15 text-blue-700 dark:text-blue-300 font-semibold">
          <FileCode2 className="w-3 h-3" /> Colab 剧本
        </span>
      );
    }
    if (kind === 'media') {
      return (
        <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-violet-500/15 text-violet-700 dark:text-violet-300 font-semibold">
          <Image className="w-3 h-3" /> 图片/视频
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 text-[11px] px-2 py-0.5 rounded-full bg-slate-500/15 text-slate-600 dark:text-slate-300 font-semibold">
        <FileText className="w-3 h-3" /> 文件
      </span>
    );
  };

  return (
    <div className="space-y-5">
      {/* Header + Account Selector + Search */}
      <div className="card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-blue-500/15 text-blue-600 dark:text-blue-400 flex items-center justify-center shrink-0">
              <Cloud className="w-5 h-5" />
            </div>
            <div>
              <div className="text-sm font-bold">Google Drive 网盘与产出管理</div>
              <div className="text-xs text-[var(--text-muted)]">
                复用已授权账号 OAuth 凭据直连 Google Drive API：浏览云端剧本、ComfyUI 产出与模型缓存，一键回传本地目录
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="选择 Google 账号"
              value={accountId}
              onChange={(e) => setAccountId(e.target.value)}
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs font-semibold"
            >
              {accounts.length === 0 && <option value="">暂无已添加账号</option>}
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.alias} ({a.email}) {a.has_token ? '· 已授权' : '· 未授权'}
                </option>
              ))}
            </select>

            <button
              type="button"
              disabled={loading || !accountId}
              onClick={() => loadDrive(accountId, query)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
              {loading ? '同步中...' : '刷新网盘'}
            </button>
            <a
              href="https://drive.google.com/drive/my-drive"
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)] text-xs font-semibold no-underline text-[var(--text-primary)]"
            >
              <ExternalLink className="w-3.5 h-3.5" /> 打开 Google Drive
            </a>
          </div>
        </div>

        {/* Storage Quota Bar */}
        {data && (
          <div className="card-muted p-3.5 flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-2.5 text-xs">
              <HardDrive className="w-4 h-4 text-blue-600 shrink-0" />
              <div>
                <div className="font-semibold">
                  账号 {data.account_alias}（{data.account_email}）网盘空间
                </div>
                <div className="text-[var(--text-muted)]">
                  已使用 {data.quota.usage_gb} GB / {data.quota.limit_gb > 0 ? `${data.quota.limit_gb} GB` : '不限/未知'}（{data.quota.usage_pct}%）
                </div>
              </div>
            </div>

            <div className="flex-1 min-w-[200px] max-w-md">
              <div className="h-2.5 rounded-full bg-[var(--bg-surface)] border border-[var(--border-subtle)] overflow-hidden">
                <div
                  className={`h-full rounded-full transition-all ${
                    data.quota.usage_pct > 85 ? 'bg-rose-500' : data.quota.usage_pct > 65 ? 'bg-amber-500' : 'bg-blue-600'
                  }`}
                  style={{ width: `${Math.min(100, Math.max(0, data.quota.usage_pct))}%` }}
                />
              </div>
            </div>

            <form onSubmit={handleSearch} className="flex items-center gap-2">
              <div className="relative">
                <Search className="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--text-muted)]" />
                <input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="按文件名检索..."
                  className="pl-8 pr-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-xs w-48 outline-none focus:border-blue-500"
                />
              </div>
              <button
                type="submit"
                className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] text-xs font-semibold cursor-pointer"
              >
                检索
              </button>
            </form>
          </div>
        )}

        {data?.drive_api_status && data.drive_api_status !== 'ok' && (
          <div className="p-4 rounded-xl border border-blue-500/35 bg-blue-500/8 space-y-3 text-xs">
            <div className="text-blue-800 dark:text-blue-200 leading-relaxed">{data.drive_api_notice}</div>
            <form onSubmit={handleSaveQuotaProject} className="flex flex-wrap items-center gap-2">
              <input
                value={quotaProjectDraft}
                onChange={(e) => setQuotaProjectDraft(e.target.value)}
                placeholder="选填：输入已开启 Drive API 的免费 GCP 项目 ID（如 my-colab-drive-123）"
                className="flex-1 min-w-[260px] px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-xs font-mono outline-none focus:border-blue-500"
              />
              <button
                type="submit"
                disabled={savingProject}
                className="px-3.5 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer disabled:opacity-50"
              >
                {savingProject ? '保存中...' : '保存并重新连接 Drive API'}
              </button>
            </form>
          </div>
        )}

        {errorMsg && (
          <div className="p-3.5 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs text-amber-800 dark:text-amber-300">
            {errorMsg}
          </div>
        )}
      </div>

      {/* Cloud Files Table */}
      <div className="card p-5 space-y-3">
        <div className="flex items-center justify-between">
          <div className="text-sm font-semibold">
            云端文件列表（{data ? data.files.length : 0} 项）
          </div>
          <div className="text-xs text-[var(--text-muted)]">
            注：Google 官方 OAuth `drive.file` 权限展示本应用创建/上传的云端文件与可访问产出
          </div>
        </div>

        <div className="table-wrapper">
          <table className="w-full text-xs border-collapse">
            <thead>
              <tr className="border-b border-[var(--border-subtle)] text-[var(--text-muted)] text-left">
                <th className="py-2.5 px-3 font-semibold">文件名</th>
                <th className="py-2.5 px-3 font-semibold">类型</th>
                <th className="py-2.5 px-3 font-semibold">大小</th>
                <th className="py-2.5 px-3 font-semibold">最后修改</th>
                <th className="py-2.5 px-3 font-semibold text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {!data || data.files.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-10 text-center text-[var(--text-muted)]">
                    {loading ? '正在拉取 Google Drive 文件...' : '暂无可见云端文件（在「Notebook 剧本」上传到 Drive 后即可在此管理）'}
                  </td>
                </tr>
              ) : (
                data.files.map((f) => (
                  <tr key={f.id} className="hover:bg-[var(--bg-surface-2)]/60">
                    <td className="py-2.5 px-3 font-medium max-w-[340px] truncate" title={f.name}>
                      {f.name}
                    </td>
                    <td className="py-2.5 px-3">{renderKindBadge(f.kind)}</td>
                    <td className="py-2.5 px-3 font-mono text-[var(--text-secondary)]">{formatBytes(f.size_bytes)}</td>
                    <td className="py-2.5 px-3 text-[var(--text-secondary)]">
                      {f.modified_time ? formatTimeShort(f.modified_time) : '-'}
                    </td>
                    <td className="py-2.5 px-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {f.kind !== 'folder' && (
                          <button
                            type="button"
                            disabled={busyId === f.id}
                            onClick={() => handleDownload(f)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer disabled:opacity-50"
                          >
                            <Download className="w-3 h-3" /> 下载到本地
                          </button>
                        )}
                        {f.colab_url && (
                          <a
                            href={f.colab_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold no-underline"
                          >
                            <ExternalLink className="w-3 h-3" /> Colab 打开
                          </a>
                        )}
                        {!f.colab_url && f.web_view_link && (
                          <a
                            href={f.web_view_link}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] font-medium no-underline text-[var(--text-primary)]"
                          >
                            <ExternalLink className="w-3 h-3" /> 查看
                          </a>
                        )}
                        <button
                          type="button"
                          disabled={busyId === f.id}
                          onClick={() => handleDelete(f)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-rose-500/30 bg-rose-500/10 text-rose-600 dark:text-rose-300 hover:bg-rose-500/20 cursor-pointer disabled:opacity-50"
                          title="从 Google Drive 删除"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Local Downloaded Outputs Panel */}
      <div className="card p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-sm font-semibold">
            <FolderOpen className="w-4 h-4 text-emerald-600" />
            <span>本地已回传产物目录</span>
          </div>
          {data?.downloads_dir && (
            <code className="text-xs px-2.5 py-1 rounded-lg bg-[var(--bg-surface-2)] border border-[var(--border-subtle)]">
              {data.downloads_dir}
            </code>
          )}
        </div>

        {!data || data.local_downloads.length === 0 ? (
          <div className="text-xs text-[var(--text-muted)] py-4">
            尚未下载云端产物。点击上方文件的「下载到本地」后将自动保存在本机 <code>data/downloads/</code> 目录中。
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-2.5">
            {data.local_downloads.map((d) => (
              <div
                key={d.path}
                className="card-muted p-3 flex items-center justify-between gap-2 text-xs"
              >
                <div className="min-w-0">
                  <div className="font-semibold truncate" title={d.name}>
                    {d.name}
                  </div>
                  <div className="text-[11px] text-[var(--text-muted)] truncate" title={d.path}>
                    {formatBytes(d.size_bytes)} · {d.path}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
