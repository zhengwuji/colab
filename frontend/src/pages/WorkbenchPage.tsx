import React, { useCallback, useEffect, useState } from 'react';
import { Download, ExternalLink, FileText, Folder, Image as ImageIcon, Link2, Package, Plus, Power, RefreshCw, Repeat, Save, Send, Sparkles, Terminal, Trash2, Unlink } from 'lucide-react';
import { apiFetch } from '../api';
import type { OpsTemplateItem, RuntimeItem } from '../types';
import PortDiagnosticsPanel from '../components/workbench/PortDiagnosticsPanel';
import EnvSnapshotsPanel from '../components/workbench/EnvSnapshotsPanel';

interface OutputMediaItem {
  name: string;
  path: string;
  size_bytes: number;
  ext: string;
  preview_data_uri?: string;
}

interface WorkbenchFile {
  id?: number;
  runtime_id?: string;
  path: string;
  size_bytes: number;
  content: string;
  is_dir: number;
}

interface WorkbenchPageProps {
  initialRuntimeId?: string;
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

export const WorkbenchPage: React.FC<WorkbenchPageProps> = ({ initialRuntimeId, onRefreshGlobal, onToast }) => {
  const [runtimes, setRuntimes] = useState<RuntimeItem[]>([]);
  const [selectedId, setSelectedId] = useState<string>(initialRuntimeId || '');
  const [files, setFiles] = useState<WorkbenchFile[]>([]);
  const [activeFilePath, setActiveFilePath] = useState<string>('');
  const [fileContent, setFileContent] = useState<string>('');
  const [newFileName, setNewFileName] = useState<string>('');

  const [cmdInput, setCmdInput] = useState('');
  const [termLang, setTermLang] = useState<'bash' | 'python'>('bash');
  const [termCwd, setTermCwd] = useState<string>('/workspace');
  const [termLines, setTermLines] = useState<Array<{ cmd: string; cwd: string; out: string }>>([]);
  const [opsTemplates, setOpsTemplates] = useState<OpsTemplateItem[]>([]);
  const [remoteFileMode, setRemoteFileMode] = useState(false);
  const [currentDir, setCurrentDir] = useState('/workspace');
  const [idleMin, setIdleMin] = useState<number>(0);
  const [localPort, setLocalPort] = useState<number>(8188);
  const [remotePort, setRemotePort] = useState<number>(8188);
  const [syncingCloud, setSyncingCloud] = useState(false);
  const [forwardBusy, setForwardBusy] = useState(false);
  const [outputDir, setOutputDir] = useState('/content/ComfyUI/output');
  const [outputItems, setOutputItems] = useState<OutputMediaItem[]>([]);
  const [outputsBusy, setOutputsBusy] = useState(false);
  const [zipBusy, setZipBusy] = useState(false);

  const loadOutputs = async (dirOverride?: string) => {
    if (!selectedId) return;
    setOutputsBusy(true);
    try {
      const targetDir = dirOverride ?? outputDir;
      const res = await apiFetch<{ output_dir: string; items: OutputMediaItem[] }>(
        `/api/runtimes/${selectedId}/outputs?output_dir=${encodeURIComponent(targetDir)}`
      );
      setOutputDir(res.output_dir || targetDir);
      setOutputItems(res.items || []);
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setOutputsBusy(false);
    }
  };

  const handleDownloadOutputsZip = async () => {
    if (!selectedId) return;
    setZipBusy(true);
    try {
      const res = await apiFetch<{ filename: string; file_count: number; download_url: string }>(
        `/api/runtimes/${selectedId}/outputs/zip`,
        {
          method: 'POST',
          body: JSON.stringify({ output_dir: outputDir, paths: [] }),
        }
      );
      onToast(`已将 ${res.file_count} 个产出打包至 data/downloads/${res.filename}`);
      const a = document.createElement('a');
      a.href = res.download_url;
      a.download = res.filename;
      a.click();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setZipBusy(false);
    }
  };

  const loadRuntimes = useCallback(async () => {
    try {
      const res = await apiFetch<{ runtimes: RuntimeItem[] }>('/api/runtimes');
      setRuntimes(res.runtimes);
      if (res.runtimes.length > 0) {
        const target = res.runtimes.find((r) => r.id === (selectedId || initialRuntimeId)) || res.runtimes[0];
        setSelectedId(target.id);
        setIdleMin(target.auto_shutdown_idle_min);
      } else {
        setSelectedId('');
      }
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [initialRuntimeId, onToast, selectedId]);

  useEffect(() => {
    loadRuntimes();
    apiFetch<{ templates: OpsTemplateItem[] }>('/api/runtimes/ops-templates')
      .then((res) => setOpsTemplates(res.templates || []))
      .catch(() => {});
  }, [loadRuntimes]);

  const loadFiles = useCallback(async (rtId: string, dirPath = '') => {
    if (!rtId) return;
    try {
      const qs = dirPath ? `?path=${encodeURIComponent(dirPath)}` : '';
      const res = await apiFetch<{ files: WorkbenchFile[]; current_path?: string; remote_mode?: boolean }>(`/api/runtimes/${rtId}/files${qs}`);
      setFiles(res.files);
      setRemoteFileMode(Boolean(res.remote_mode));
      setCurrentDir(res.current_path || (res.remote_mode ? '/content' : '/workspace'));
      const firstFile = res.files.find((f) => !f.is_dir);
      if (firstFile && !res.remote_mode) {
        setActiveFilePath(firstFile.path);
        setFileContent(firstFile.content);
      }
    } catch {
      // ignore
    }
  }, []);

  const handleOpenFile = async (f: WorkbenchFile) => {
    if (f.is_dir) {
      if (remoteFileMode) {
        await loadFiles(selectedId, f.path);
      }
      return;
    }
    setActiveFilePath(f.path);
    if (!remoteFileMode && f.content) {
      setFileContent(f.content);
      return;
    }
    try {
      const res = await apiFetch<{ content: string }>(`/api/runtimes/${selectedId}/files/read`, {
        method: 'POST',
        body: JSON.stringify({ path: f.path }),
      });
      setFileContent(res.content);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  useEffect(() => {
    if (selectedId) {
      const target = runtimes.find((r) => r.id === selectedId);
      setTermCwd(target?.has_real_proxy ? '/content' : '/workspace');
      setActiveFilePath('');
      setFileContent('');
      loadFiles(selectedId);
      setTermLines([]);
    }
  }, [selectedId, loadFiles, runtimes]);

  const currentRt = runtimes.find((r) => r.id === selectedId) || null;

  const runCommand = async (cmdOverride?: string, langOverride?: 'bash' | 'python') => {
    if (!selectedId) return;
    const cmd = (cmdOverride ?? cmdInput).trim();
    const lang = langOverride ?? termLang;
    if (!cmd) return;
    try {
      const res = await apiFetch<{ command: string; output: string; cwd?: string; clear?: boolean }>(`/api/runtimes/${selectedId}/terminal`, {
        method: 'POST',
        body: JSON.stringify({ command: cmd, language: lang }),
      });
      if (res.cwd) setTermCwd(res.cwd);
      if (res.clear) {
        setTermLines([]);
      } else {
        setTermLines((prev) => [...prev, { cmd: res.command, cwd: res.cwd || termCwd, out: res.output }]);
      }
      if (!cmdOverride) setCmdInput('');
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleSaveFile = async () => {
    if (!selectedId || !activeFilePath) return;
    try {
      const res = await apiFetch<{ remote_written?: boolean }>(`/api/runtimes/${selectedId}/files`, {
        method: 'POST',
        body: JSON.stringify({ path: activeFilePath, content: fileContent, is_dir: false }),
      });
      onToast(res.remote_written ? `已原子写回远端容器：${activeFilePath}` : `已保存文件 ${activeFilePath}`);
      await loadFiles(selectedId, remoteFileMode ? currentDir : '');
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleCreateFile = async () => {
    if (!selectedId || !newFileName.trim()) return;
    try {
      const baseDir = currentDir || (remoteFileMode ? '/content' : '/workspace');
      const path = newFileName.startsWith('/') ? newFileName.trim() : `${baseDir.replace(/\/$/, '')}/${newFileName.trim()}`;
      await apiFetch(`/api/runtimes/${selectedId}/files`, {
        method: 'POST',
        body: JSON.stringify({ path, content: '# 新建脚本\n', is_dir: false }),
      });
      setNewFileName('');
      onToast(`已创建文件 ${path}`);
      await loadFiles(selectedId, remoteFileMode ? baseDir : '');
      setActiveFilePath(path);
      setFileContent('# 新建脚本\n');
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleDeleteFile = async (path: string) => {
    if (!selectedId) return;
    try {
      await apiFetch(`/api/runtimes/${selectedId}/files?path=${encodeURIComponent(path)}`, { method: 'DELETE' });
      onToast(`已删除 ${path}`);
      await loadFiles(selectedId);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleUpdateIdle = async () => {
    if (!selectedId) return;
    try {
      await apiFetch(`/api/runtimes/${selectedId}`, {
        method: 'PATCH',
        body: JSON.stringify({ auto_shutdown_idle_min: idleMin }),
      });
      onToast(`已更新闲置自动关机阈值为 ${idleMin} 分钟（0=禁用）`);
      await loadRuntimes();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleRelay = async () => {
    if (!selectedId) return;
    try {
      const res = await apiFetch<{ new_runtime_id: string; new_account_alias: string; new_region: string }>(
        `/api/runtimes/${selectedId}/relay`,
        { method: 'POST', body: JSON.stringify({}) }
      );
      onToast(`热迁移接力成功！已无缝切至 ${res.new_account_alias} (${res.new_region})`);
      setSelectedId(res.new_runtime_id);
      await loadRuntimes();
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleStop = async () => {
    if (!selectedId || !currentRt) return;
    if (!window.confirm(`确认释放显卡 ${currentRt.gpu_tier} (${currentRt.account_alias})？`)) return;
    try {
      await apiFetch(`/api/runtimes/${selectedId}/stop`, { method: 'POST' });
      onToast('已释放该显卡实例');
      setSelectedId('');
      await loadRuntimes();
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleSyncCloud = async () => {
    setSyncingCloud(true);
    try {
      const res = await apiFetch<{ restored_total: number; calibrated_total: number; accounts_checked: number }>('/api/runtimes/sync-cloud', {
        method: 'POST',
      });
      onToast(`已同步云端实例（巡检 ${res.accounts_checked} 个账号）：恢复/刷新 ${res.restored_total} 张，校准费率 ${res.calibrated_total} 项`);
      await loadRuntimes();
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setSyncingCloud(false);
    }
  };

  const handleStartForward = async () => {
    if (!selectedId) return;
    setForwardBusy(true);
    try {
      const res = await apiFetch<{ local_url: string; local_port: number }>(`/api/runtimes/${selectedId}/forward`, {
        method: 'POST',
        body: JSON.stringify({ local_port: localPort, remote_port: remotePort }),
      });
      onToast(`纯本地端口直通已开启：${res.local_url}`);
      await loadRuntimes();
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setForwardBusy(false);
    }
  };

  const handleStopForward = async () => {
    if (!selectedId) return;
    setForwardBusy(true);
    try {
      await apiFetch(`/api/runtimes/${selectedId}/forward`, { method: 'DELETE' });
      onToast('已停止纯本地端口直通');
      await loadRuntimes();
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setForwardBusy(false);
    }
  };

  if (runtimes.length === 0) {
    return (
      <div className="card p-10 text-center space-y-3">
        <div className="text-base font-semibold">当前没有运行中的远端显卡实例</div>
        <div className="text-xs text-[var(--text-muted)]">前往「多区域抢卡」锁定一张 GPU，或点击下方按钮同步你在 Google Colab 云端已存在的在线实例。</div>
        <div>
          <button
            type="button"
            disabled={syncingCloud}
            onClick={handleSyncCloud}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-semibold cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncingCloud ? 'animate-spin' : ''}`} />
            {syncingCloud ? '正在同步云端实例...' : '同步云端 Colab 实例'}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Runtime Selector & Quick Controls */}
      <div className="card p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {runtimes.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => {
                setSelectedId(r.id);
                setIdleMin(r.auto_shutdown_idle_min);
              }}
              className={`px-3 py-2 rounded-xl text-xs font-semibold border cursor-pointer ${
                r.id === selectedId
                  ? 'border-blue-500 bg-blue-500/10 text-blue-700 dark:text-blue-300'
                  : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)]'
              }`}
            >
              {r.gpu_tier} ({r.account_alias} · {r.region_code}) · 显存 {r.vram_pct}%
            </button>
          ))}
        </div>

        {currentRt && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="inline-flex items-center gap-1.5 bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] rounded-xl px-2.5 py-1">
              <span className="text-[var(--text-secondary)]">闲置自动关机(0=永久保活):</span>
              <input
                type="number"
                min={0}
                max={720}
                value={idleMin}
                onChange={(e) => setIdleMin(Number(e.target.value))}
                className="w-14 px-1.5 py-0.5 rounded bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-center"
              />
              <button type="button" onClick={handleUpdateIdle} className="text-blue-600 font-semibold cursor-pointer">
                应用
              </button>
            </div>
            <button
              type="button"
              disabled={syncingCloud}
              onClick={handleSyncCloud}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl border border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 font-semibold hover:bg-emerald-500/20 cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${syncingCloud ? 'animate-spin' : ''}`} /> 同步云端
            </button>
            <button
              type="button"
              onClick={handleRelay}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-indigo-600 text-white font-semibold hover:bg-indigo-700 cursor-pointer"
            >
              <Repeat className="w-3.5 h-3.5" /> 无感热迁移续命
            </button>
            <button
              type="button"
              onClick={handleStop}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-rose-600 text-white font-semibold hover:bg-rose-700 cursor-pointer"
            >
              <Power className="w-3.5 h-3.5" /> 释放停机
            </button>
          </div>
        )}
      </div>

      {/* Pure-Local 127.0.0.1 Port Forwarding Strip */}
      {currentRt && (
        <div className="card p-4 flex flex-wrap items-center justify-between gap-3 text-xs border-teal-500/30">
          <div className="flex items-center gap-2">
            <Link2 className="w-4 h-4 text-teal-600 dark:text-teal-400 shrink-0" />
            <div>
              <div className="font-semibold">纯本地端口直通 (127.0.0.1 → 云端 WebUI，零公网暴露)</div>
              <div className="text-[11px] text-[var(--text-muted)]">
                将远端 ComfyUI (8188) / Stable Diffusion (7860) 等端口映射至本机 127.0.0.1，浏览器直接免公网隧道访问
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-1">
              <span className="text-[var(--text-secondary)]">本地端口</span>
              <input
                type="number"
                min={1024}
                max={65535}
                value={localPort}
                onChange={(e) => setLocalPort(Number(e.target.value) || 8188)}
                className="w-20 px-2 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-mono text-center"
              />
            </label>
            <span className="text-[var(--text-muted)]">→ 远端</span>
            <input
              type="number"
              min={1}
              max={65535}
              value={remotePort}
              onChange={(e) => setRemotePort(Number(e.target.value) || 8188)}
              className="w-20 px-2 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-mono text-center"
            />
            {currentRt.local_forward_port ? (
              <>
                <a
                  href={`http://127.0.0.1:${currentRt.local_forward_port}`}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-semibold no-underline"
                >
                  <ExternalLink className="w-3.5 h-3.5" /> 打开 127.0.0.1:{currentRt.local_forward_port}
                </a>
                <button
                  type="button"
                  disabled={forwardBusy}
                  onClick={handleStopForward}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-300 font-semibold cursor-pointer disabled:opacity-50"
                >
                  <Unlink className="w-3.5 h-3.5" /> 停止转发
                </button>
              </>
            ) : (
              <button
                type="button"
                disabled={forwardBusy}
                onClick={handleStartForward}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-teal-600 hover:bg-teal-700 text-white font-semibold cursor-pointer disabled:opacity-50"
              >
                <Link2 className="w-3.5 h-3.5" /> 开启本地直通
              </button>
            )}
          </div>
        </div>
      )}

      {/* 多端口转发 + 常用端口探活 + 逐跳链路体检 */}
      <PortDiagnosticsPanel
        runtimes={runtimes}
        runtimeId={selectedId}
        refreshKey={selectedId}
        onToast={onToast}
        onSelectRuntime={(id) => {
          setSelectedId(id);
          const target = runtimes.find((r) => r.id === id);
          if (target) setIdleMin(target.auto_shutdown_idle_min);
        }}
      />

      {/* 云端环境快照：创建 / 下载 / 一键恢复 / 删除 */}
      <EnvSnapshotsPanel
        runtimes={runtimes}
        refreshKey={selectedId}
        onToast={onToast}
      />

      {/* Main Split: Web Terminal + File Explorer */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
        {/* Web Terminal */}
        <div className="xl:col-span-7 rounded-2xl overflow-hidden border border-slate-700/60 bg-[#0f172a] text-slate-100 flex flex-col">
          <div className="px-4 py-3 bg-[#1e293b]/80 border-b border-slate-700 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-semibold flex-wrap">
              <Terminal className="w-4 h-4 text-emerald-400" />
              <span>Web SSH 终端 · {currentRt ? `${currentRt.account_alias}@${currentRt.gpu_tier}` : ''}</span>
              {currentRt && (
                <span
                  className={`text-[10px] px-2 py-0.5 rounded-full font-semibold ${
                    currentRt.has_real_proxy ? 'bg-emerald-500/20 text-emerald-300' : 'bg-slate-700 text-slate-300'
                  }`}
                >
                  {currentRt.has_real_proxy ? '真实 Colab 内核直连' : '本地演练终端'}
                </span>
              )}
            </div>
            <div className="flex flex-wrap gap-1.5 text-[11px]">
              {['nvidia-smi', 'ps', 'ls', 'df', 'free', 'clear'].map((c) => (
                <button
                  key={c}
                  type="button"
                  onClick={() => runCommand(c, 'bash')}
                  className="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 font-mono text-sky-300 cursor-pointer"
                >
                  {c}
                </button>
              ))}
            </div>
          </div>

          {/* Built-in 1-click Ops Troubleshooting Templates */}
          {opsTemplates.length > 0 && (
            <div className="px-4 py-2 bg-[#162033] border-b border-slate-800 flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="inline-flex items-center gap-1 text-amber-300 font-semibold mr-1">
                <Sparkles className="w-3 h-3" /> 一键排障:
              </span>
              {opsTemplates.map((tpl) => (
                <button
                  key={tpl.id}
                  type="button"
                  title={tpl.description}
                  onClick={() => runCommand(tpl.code, tpl.language)}
                  className="px-2 py-0.5 rounded-md bg-slate-800/90 hover:bg-blue-600/40 text-slate-200 border border-slate-700/80 cursor-pointer"
                >
                  {tpl.title}
                </button>
              ))}
            </div>
          )}

          <div className="p-4 h-[380px] overflow-y-auto font-mono text-xs space-y-3 term-scroll">
            <div className="text-slate-400">
              已连接至 {currentRt?.endpoint_url}（保活心跳 #{currentRt?.keepalive_count} · 目录 <span className="text-emerald-300">{termCwd}</span>）
              <br />
              支持 <code className="text-sky-300">cd 目录</code> 会话保持、上方一键排障模板与 Python/Bash 切换
            </div>
            {termLines.map((item, idx) => (
              <div key={idx} className="space-y-1">
                <div className="text-emerald-400">
                  root@{currentRt?.account_alias}:{item.cwd}# {item.cmd}
                </div>
                <pre className="whitespace-pre-wrap text-slate-200 m-0 leading-relaxed">{item.out}</pre>
              </div>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              runCommand();
            }}
            className="p-3 bg-slate-900 border-t border-slate-800 flex items-center gap-2"
          >
            <select
              value={termLang}
              onChange={(e) => setTermLang(e.target.value as 'bash' | 'python')}
              className="px-2 py-1 rounded-lg bg-slate-800 border border-slate-700 text-[11px] font-mono text-sky-300"
            >
              <option value="bash">bash</option>
              <option value="python">python</option>
            </select>
            <span className="font-mono text-xs text-emerald-400 shrink-0">{termCwd} $</span>
            <input
              value={cmdInput}
              onChange={(e) => setCmdInput(e.target.value)}
              placeholder={termLang === 'python' ? '输入 Python 代码，如 import torch; print(torch.cuda.is_available())' : '输入 Bash 命令，如 cd /content/ComfyUI 或 nvidia-smi'}
              className="flex-1 bg-transparent text-xs font-mono text-slate-100 outline-none"
            />
            <button
              type="submit"
              className="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold inline-flex items-center gap-1 cursor-pointer"
            >
              <Send className="w-3 h-3" /> 执行
            </button>
          </form>
        </div>

        {/* File Explorer & Editor */}
        <div className="xl:col-span-5 card p-4 flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold flex items-center gap-1.5">
                <span>远端文件管理器</span>
                <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-semibold ${remoteFileMode ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300' : 'bg-slate-500/15 text-[var(--text-secondary)]'}`}>
                  {remoteFileMode ? '真实容器直连' : '本地演练工作区'}
                </span>
              </div>
              <div className="text-[11px] font-mono text-[var(--text-muted)]">当前目录：{currentDir}</div>
            </div>
            <div className="flex items-center gap-1.5">
              {remoteFileMode && currentDir !== '/content' && (
                <button
                  type="button"
                  onClick={() => loadFiles(selectedId, '/content')}
                  className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-[11px] hover:bg-[var(--bg-surface-2)] cursor-pointer"
                >
                  根目录
                </button>
              )}
              <input
                value={newFileName}
                onChange={(e) => setNewFileName(e.target.value)}
                placeholder="新文件名.sh"
                className="w-28 px-2 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs"
              />
              <button
                type="button"
                onClick={handleCreateFile}
                className="p-1.5 rounded-lg bg-blue-600 text-white hover:bg-blue-700 cursor-pointer"
                title="新建文件"
              >
                <Plus className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>

          <div className="space-y-1 max-h-[150px] overflow-y-auto border border-[var(--border-subtle)] rounded-xl p-1.5 bg-[var(--bg-surface-2)]">
            {files.map((f) => (
              <div
                key={f.path}
                onClick={() => handleOpenFile(f)}
                className={`px-2.5 py-1.5 rounded-lg text-xs flex items-center justify-between cursor-pointer ${
                  activeFilePath === f.path ? 'bg-blue-600 text-white font-semibold' : 'hover:bg-[var(--bg-surface)]'
                }`}
              >
                <span className="flex items-center gap-1.5 truncate">
                  {f.is_dir ? <Folder className="w-3.5 h-3.5 text-amber-500" /> : <FileText className="w-3.5 h-3.5" />}
                  {f.path}
                </span>
                {!f.is_dir && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      handleDeleteFile(f.path);
                    }}
                    title={`删除文件 ${f.path}`}
                    aria-label={`删除文件 ${f.path}`}
                    className="opacity-75 hover:opacity-100 cursor-pointer"
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                )}
              </div>
            ))}
          </div>

          <div className="flex-1 flex flex-col gap-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-mono text-[var(--text-secondary)]">{activeFilePath || '未选择文件'}</span>
              <button
                type="button"
                disabled={!activeFilePath}
                onClick={handleSaveFile}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 text-white font-semibold hover:bg-emerald-700 cursor-pointer disabled:opacity-40"
              >
                <Save className="w-3 h-3" /> 保存文件
              </button>
            </div>
            <textarea
              rows={9}
              value={fileContent}
              onChange={(e) => setFileContent(e.target.value)}
              className="w-full flex-1 p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-mono text-xs outline-none focus:border-blue-500"
            />
          </div>
        </div>
      </div>

      {/* Container Output Gallery & 1-Click ZIP Export (Bypass Google Drive quota) */}
      {currentRt && (
        <div className="card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <ImageIcon className="w-4 h-4 text-violet-600 dark:text-violet-400" />
              <div>
                <div className="text-sm font-semibold">容器产出画廊 & 一键打包回传本地（免挂载 Google Drive）</div>
                <div className="text-xs text-[var(--text-muted)]">直接浏览 ComfyUI 生成图/视频并一键打包 ZIP 下载到本机 data/downloads/</div>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <input
                value={outputDir}
                onChange={(e) => setOutputDir(e.target.value)}
                className="w-56 px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-mono text-xs"
                placeholder="/content/ComfyUI/output"
              />
              <button
                type="button"
                disabled={outputsBusy}
                onClick={() => loadOutputs()}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] font-semibold cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${outputsBusy ? 'animate-spin' : ''}`} /> 扫描产出
              </button>
              <button
                type="button"
                disabled={zipBusy}
                onClick={handleDownloadOutputsZip}
                className="inline-flex items-center gap-1 px-3.5 py-1.5 rounded-xl bg-violet-600 hover:bg-violet-700 text-white font-semibold cursor-pointer disabled:opacity-50"
              >
                <Package className="w-3.5 h-3.5" /> {zipBusy ? '打包下载中...' : '一键打包 ZIP 回传'}
              </button>
            </div>
          </div>

          {outputItems.length === 0 ? (
            <div className="text-xs text-[var(--text-muted)] py-4 text-center rounded-xl border border-dashed border-[var(--border-subtle)]">
              点击上方「扫描产出」查看该容器目录最新生成图片/文件，或直接点击「一键打包 ZIP 回传」保存全部成果到本地。
            </div>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-6 gap-3">
              {outputItems.map((item) => (
                <div key={item.path} className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] overflow-hidden p-2 space-y-1.5 text-xs">
                  {item.preview_data_uri ? (
                    <a href={item.preview_data_uri} target="_blank" rel="noreferrer" className="block rounded-lg overflow-hidden bg-black/20">
                      <img src={item.preview_data_uri} alt={item.name} className="w-full h-24 object-cover" />
                    </a>
                  ) : (
                    <div className="w-full h-24 rounded-lg bg-[var(--bg-surface)] flex items-center justify-center text-[var(--text-muted)] font-mono">
                      <Download className="w-5 h-5 mr-1 opacity-60" /> {item.ext}
                    </div>
                  )}
                  <div className="font-medium truncate" title={item.path}>
                    {item.name}
                  </div>
                  <div className="text-[10px] text-[var(--text-muted)]">{Math.max(1, Math.round(item.size_bytes / 1024))} KB</div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
