import React, { useCallback, useEffect, useState } from 'react';
import { Bell, Bot, CheckCircle2, Copy, ExternalLink, KeyRound, Loader2, RefreshCw, Save, ShieldAlert, ShieldCheck, Sliders, Terminal, Trash2 } from 'lucide-react';
import { apiFetch } from '../api';

interface AiManifest {
  llms_txt_url: string;
  cli_path: string;
  skill_path: string;
  mcp_config_json: string;
  ai_prompt: string;
  cli_examples: string[];
}

interface SettingsPageProps {
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

type SettingsAction = '' | 'token' | 'rotate' | 'alerts' | 'backup' | 'prune';

function pickSecurityToken(res: unknown): string {
  if (!res) return '';
  if (typeof res === 'string') return res.trim();
  if (typeof res === 'object') {
    const obj = res as Record<string, unknown>;
    for (const key of ['token', 'security_token', 'local_access_token', 'new_token', 'api_key']) {
      const value = obj[key];
      if (typeof value === 'string' && value.trim()) return value.trim();
    }
  }
  return '';
}

export const SettingsPage: React.FC<SettingsPageProps> = ({ onRefreshGlobal, onToast }) => {
  const [settings, setSettings] = useState<Record<string, string>>({});
  const [aiManifest, setAiManifest] = useState<AiManifest | null>(null);
  const [saving, setSaving] = useState(false);
  const [securityToken, setSecurityToken] = useState('');
  const [tokenError, setTokenError] = useState('');
  const [actionBusy, setActionBusy] = useState<SettingsAction>('');

  const load = useCallback(async () => {
    try {
      const [setRes, aiRes] = await Promise.all([
        apiFetch<{ settings: Record<string, string> }>('/api/settings'),
        apiFetch<AiManifest>('/api/ai-manifest'),
      ]);
      setSettings(setRes.settings);
      setAiManifest(aiRes);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [onToast]);

  useEffect(() => {
    load();
  }, [load]);

  const loadSecurityToken = useCallback(async () => {
    setTokenError('');
    try {
      const res = await apiFetch<unknown>('/api/settings/security-token');
      setSecurityToken(pickSecurityToken(res));
    } catch (e) {
      setSecurityToken('');
      setTokenError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    loadSecurityToken();
  }, [loadSecurityToken]);

  const setVal = (k: string, v: string) => setSettings((prev) => ({ ...prev, [k]: v }));

  const copyText = async (txt: string, label: string) => {
    try {
      await navigator.clipboard.writeText(txt);
      onToast(`已复制${label}`);
    } catch {
      onToast('复制失败，请手动选中复制', 'err');
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      await apiFetch('/api/settings', {
        method: 'PATCH',
        body: JSON.stringify({ updates: settings }),
      });
      onToast('系统设置已保存并立即生效');
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setSaving(false);
    }
  };

  const handleTestWebhook = async () => {
    try {
      const res = await apiFetch<{ ok: boolean; message: string }>('/api/settings/test-webhook', {
        method: 'POST',
        body: JSON.stringify({
          provider: settings.webhook_provider || 'feishu',
          url: settings.webhook_url || '',
        }),
      });
      onToast(res.message, res.ok ? 'ok' : 'err');
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleTestDesktopNotify = async () => {
    try {
      const res = await apiFetch<{ ok: boolean; message: string }>('/api/settings/test-desktop-notify', {
        method: 'POST',
      });
      onToast(res.message, res.ok ? 'ok' : 'err');
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleSimulateAlert = async () => {
    try {
      await apiFetch('/api/security/simulate-failed-login', { method: 'POST' });
      onToast('已模拟记录 1 次异常登录，可前往顶栏「安全体检」验证扣分联动');
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleRotateToken = async () => {
    if (actionBusy) return;
    setActionBusy('rotate');
    try {
      const res = await apiFetch<unknown>('/api/settings/security-token/rotate', { method: 'POST' });
      const nextToken = pickSecurityToken(res);
      if (nextToken) {
        setSecurityToken(nextToken);
        setTokenError('');
      } else {
        await loadSecurityToken();
      }
      onToast('本地访问令牌已轮换，旧令牌立即失效');
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setActionBusy('');
    }
  };

  const handleCheckAlerts = async () => {
    if (actionBusy) return;
    setActionBusy('alerts');
    try {
      const res = await apiFetch<unknown>('/api/settings/check-alerts', { method: 'POST' });
      let message = '告警检查完成';
      let failed = false;
      if (res && typeof res === 'object') {
        const obj = res as Record<string, unknown>;
        const alerts = Array.isArray(obj.alerts) ? obj.alerts : null;
        const count =
          typeof obj.count === 'number'
            ? obj.count
            : typeof obj.triggered === 'number'
              ? obj.triggered
              : alerts
                ? alerts.length
                : null;
        if (obj.ok === false) failed = true;
        if (typeof obj.message === 'string' && obj.message) {
          message = obj.message;
        } else if (count !== null) {
          message = count > 0 ? `告警检查完成：命中 ${count} 条告警` : '告警检查完成：当前没有触发告警';
        }
      }
      onToast(message, failed ? 'err' : 'ok');
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setActionBusy('');
    }
  };

  const handleBackupNow = async () => {
    if (actionBusy) return;
    setActionBusy('backup');
    try {
      const res = await apiFetch<unknown>('/api/backups/auto-run', { method: 'POST' });
      let message = '已立即创建一份系统备份';
      if (res && typeof res === 'object') {
        const obj = res as Record<string, unknown>;
        const nestedBackup =
          obj.backup && typeof obj.backup === 'object'
            ? (obj.backup as Record<string, unknown>)
            : null;
        const created = obj.created ?? obj.created_count ?? obj.count;
        const filename =
          obj.filename ??
          obj.name ??
          obj.backup_name ??
          nestedBackup?.filename ??
          nestedBackup?.name;
        if (obj.ok === false) {
          throw new Error(typeof obj.message === 'string' ? obj.message : '立即备份未成功');
        }
        if (typeof filename === 'string' && filename) {
          message = `备份完成：${filename}`;
        } else if (typeof obj.message === 'string' && obj.message) {
          message = obj.message;
        } else if (typeof created === 'number' && created === 0) {
          message = '当前备份已是最新，无需重复创建';
        }
      }
      onToast(message);
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setActionBusy('');
    }
  };

  const handlePruneBackups = async () => {
    if (actionBusy) return;
    const keepLast = Math.max(1, Math.floor(Number(settings.auto_backup_keep_last) || 10));
    setActionBusy('prune');
    try {
      const res = await apiFetch<unknown>('/api/backups/prune', {
        method: 'POST',
        body: JSON.stringify({ keep_last: keepLast }),
      });
      let message = `已清理旧备份，仅保留最近 ${keepLast} 份`;
      if (res && typeof res === 'object') {
        const obj = res as Record<string, unknown>;
        const deleted = obj.deleted ?? obj.deleted_count ?? obj.removed ?? obj.removed_count;
        const kept = obj.kept ?? obj.kept_count;
        if (typeof deleted === 'number') {
          message = `旧备份清理完成：删除 ${deleted} 份${typeof kept === 'number' ? `，保留 ${kept} 份` : ''}`;
        }
      }
      onToast(message);
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setActionBusy('');
    }
  };

  return (
    <div className="space-y-5 max-w-4xl">
      {/* AI Native Integration Center */}
      {aiManifest && (
        <div className="card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Bot className="w-4 h-4 text-blue-600" />
              <div>
                <div className="text-sm font-semibold">AI 助手一键接入中心（MCP Server / 统一 CLI / 全局 Skill / llms.txt）</div>
                <div className="text-xs text-[var(--text-muted)]">
                  已全局安装 Agent Skill（<code>{aiManifest.skill_path}</code>），任何支持 MCP 或终端的 AI 均可一键操控全部功能
                </div>
              </div>
            </div>
            <a
              href="/llms.txt"
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-blue-500/40 bg-blue-500/10 text-blue-700 dark:text-blue-300 text-xs font-semibold no-underline hover:bg-blue-500/20"
            >
              <ExternalLink className="w-3.5 h-3.5" /> 查看实时 /llms.txt
            </a>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs">
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-[var(--text-secondary)]">1. MCP Server 配置 JSON（Antigravity / Cursor / Claude）</span>
                <button
                  type="button"
                  onClick={() => copyText(aiManifest.mcp_config_json, ' MCP 配置 JSON')}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer shrink-0 whitespace-nowrap"
                >
                  <Copy className="w-3 h-3" /> 复制 MCP 配置
                </button>
              </div>
              <pre className="m-0 p-3 rounded-xl bg-slate-950 text-slate-100 font-mono text-[11px] overflow-auto max-h-[170px]">
                {aiManifest.mcp_config_json}
              </pre>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-[var(--text-secondary)]">2. AI 引导提示词（直接发给任意对话 AI）</span>
                <button
                  type="button"
                  onClick={() => copyText(aiManifest.ai_prompt, ' AI 引导提示词')}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-semibold hover:border-[var(--border-strong)] cursor-pointer shrink-0 whitespace-nowrap"
                >
                  <Copy className="w-3 h-3" /> 复制提示词
                </button>
              </div>
              <pre className="m-0 p-3 rounded-xl bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] font-sans text-[11.5px] whitespace-pre-wrap leading-relaxed max-h-[170px] overflow-auto">
                {aiManifest.ai_prompt}
              </pre>
            </div>
          </div>

          <div className="space-y-1.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-[var(--text-secondary)] inline-flex items-center gap-1">
                <Terminal className="w-3.5 h-3.5" /> 3. 统一 JSON CLI 速查命令（无需 MCP 也能让 AI 秒懂）
              </span>
              <button
                type="button"
                onClick={() => copyText(aiManifest.cli_examples.join('\n'), ' CLI 速查命令')}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-semibold hover:border-[var(--border-strong)] cursor-pointer"
              >
                <Copy className="w-3 h-3" /> 复制全部命令
              </button>
            </div>
            <pre className="m-0 p-3 rounded-xl bg-slate-950 text-emerald-300 font-mono text-[11px] overflow-auto">
              {aiManifest.cli_examples.join('\n')}
            </pre>
          </div>
        </div>
      )}

      {/* Core Engine Settings */}
      <div className="card p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Sliders className="w-4 h-4 text-blue-600" />
          <div className="text-sm font-semibold">核心调度引擎与守护进程配置</div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
          <label className="block">
            <span className="text-[var(--text-secondary)]">Colab 执行驱动模式</span>
            <select
              value={settings.driver_mode || 'real_cli'}
              onChange={(e) => setVal('driver_mode', e.target.value)}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            >
              <option value="real_cli">官方 Colab CLI 实机模式（通过本地代理端口真实创建 GPU）</option>
              <option value="simulation">高保真仿真联调模式（无需外部 CLI 即可全功能实测）</option>
            </select>
          </label>
          <label className="block">
            <span className="text-[var(--text-secondary)]">官方 Colab CLI 路径</span>
            <input
              value={settings.colab_cli_path || 'colab'}
              onChange={(e) => setVal('colab_cli_path', e.target.value)}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm font-mono"
            />
          </label>
          <label className="block">
            <span className="text-[var(--text-secondary)]">本地代理分流内核</span>
            <select
              value={settings.proxy_kernel || 'mihomo'}
              onChange={(e) => setVal('proxy_kernel', e.target.value)}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            >
              <option value="mihomo">mihomo (Clash Meta) 多入站端口模式</option>
              <option value="sing-box">sing-box 多区域分流内核</option>
            </select>
          </label>
          <label className="block">
            <span className="text-[var(--text-secondary)]">默认闲置自动关机时长 (分钟，0=一直保活不自动释放)</span>
            <input
              type="number"
              value={settings.scale_to_zero_idle_min || '0'}
              onChange={(e) => setVal('scale_to_zero_idle_min', e.target.value)}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
          </label>
          <label className="block md:col-span-2">
            <span className="text-[var(--text-secondary)]">mihomo.exe 自定义可执行路径（留空则自动探测 bin/mihomo.exe 或系统 PATH）</span>
            <input
              value={settings.mihomo_binary_path || ''}
              onChange={(e) => setVal('mihomo_binary_path', e.target.value)}
              placeholder="如 C:\colab\bin\mihomo.exe"
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm font-mono"
            />
          </label>
        </div>

        <div className="space-y-2 text-xs pt-2">
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={settings.auto_reaper_enabled === 'true'}
              onChange={(e) => setVal('auto_reaper_enabled', e.target.checked ? 'true' : 'false')}
              className="accent-blue-600"
            />
            <span>启用后台游离实例自动巡检器 (Reaper，防幽灵 GPU 持续扣费)</span>
          </label>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={settings.scale_to_zero_enabled === 'true'}
              onChange={(e) => setVal('scale_to_zero_enabled', e.target.checked ? 'true' : 'false')}
              className="accent-blue-600"
            />
            <span>启用闲置自动关机（默认关闭：抢到算力卡后持续保活，除非你手动停止）</span>
          </label>
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={settings.auto_relay_enabled === 'true'}
                onChange={(e) => setVal('auto_relay_enabled', e.target.checked ? 'true' : 'false')}
                className="accent-indigo-600"
              />
              <span>启用 12h/24h 上限前自动预热接班卡（仅预热并桌面通知，绝不自动停止原有卡）</span>
            </label>
            <label className="inline-flex items-center gap-1 text-[var(--text-secondary)]">
              <span>提前阈值:</span>
              <input
                type="number"
                min={5}
                max={180}
                value={settings.auto_relay_threshold_min || '30'}
                onChange={(e) => setVal('auto_relay_threshold_min', e.target.value)}
                className="w-16 px-2 py-0.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-center"
              />
              <span>分钟</span>
            </label>
          </div>
          <div className="p-3 rounded-xl border border-blue-500/30 bg-blue-500/8 text-blue-700 dark:text-blue-300 font-medium">
            持续保活保护已启用：抢到算力卡后后台将自动持续发送保活心跳，不会自动释放或因常规操作导致算力卡丢失，仅在你手动点击「停机/释放」时停止。
          </div>
          <div className="p-3 rounded-xl border border-emerald-500/30 bg-emerald-500/8 text-emerald-700 dark:text-emerald-300 font-medium">
            本地独占安全模式：本软件仅监听 <code>127.0.0.1:8765</code>，已完全移除公网访问与公网隧道穿透功能，仅限本机浏览器使用。
          </div>
        </div>
      </div>

      {/* 安全锁与自动备份 */}
      <div className="card p-5 space-y-4">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="font-semibold flex items-center gap-2" style={{ color: 'var(--text-primary)' }}>
              <ShieldCheck size={16} style={{ color: 'var(--accent)' }} />
              安全锁与自动备份
            </h3>
            <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
              保护本机控制台与 API 不被局域网其他设备调用，并定期把数据库与配置归档到本地备份目录。
            </p>
          </div>
          <span
            className="text-[11px] px-2 py-1 rounded-full shrink-0"
            style={{ background: 'var(--bg-surface-2)', color: 'var(--text-secondary)' }}
          >
            仅 127.0.0.1
          </span>
        </div>

        <div
          className="rounded-xl border p-3 space-y-2"
          style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-surface-2)' }}
        >
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <label className="text-xs font-medium flex items-center gap-1.5" style={{ color: 'var(--text-secondary)' }}>
              <KeyRound size={13} />
              本地访问令牌（X-Local-Token）
            </label>
            <label className="flex items-center gap-2 text-xs cursor-pointer" style={{ color: 'var(--text-secondary)' }}>
              <input
                type="checkbox"
                checked={settings.local_access_token_enabled === 'true'}
                onChange={(e) => setVal('local_access_token_enabled', e.target.checked ? 'true' : 'false')}
                className="accent-[var(--accent)]"
              />
              启用本地 Token 锁
            </label>
          </div>
          <div className="flex flex-col sm:flex-row gap-2">
            <input
              readOnly
              value={securityToken}
              placeholder={tokenError ? `读取失败：${tokenError}` : '正在读取本地访问令牌…'}
              className="input text-xs font-mono flex-1"
              onFocus={(e) => e.currentTarget.select()}
              aria-label="本地访问令牌"
            />
            <div className="flex gap-2 shrink-0">
              <button
                type="button"
                className="btn-secondary text-xs flex items-center gap-1.5"
                disabled={!securityToken}
                onClick={() => {
                  if (!securityToken) return;
                  navigator.clipboard
                    ?.writeText(securityToken)
                    .then(() => onToast('本地访问令牌已复制到剪贴板'))
                    .catch(() => onToast('复制失败，请手动选中令牌复制', 'err'));
                }}
              >
                <Copy size={13} />
                复制
              </button>
              <button
                type="button"
                className="btn-secondary text-xs flex items-center gap-1.5"
                disabled={!!actionBusy}
                onClick={handleRotateToken}
              >
                {actionBusy === 'rotate' ? (
                  <Loader2 size={13} className="animate-spin" />
                ) : (
                  <RefreshCw size={13} />
                )}
                轮换令牌
              </button>
            </div>
          </div>
          <p className="text-[11px] flex items-start gap-1.5" style={{ color: 'var(--text-muted)' }}>
            <CheckCircle2 size={13} className="mt-0.5 shrink-0" />
            开启后，非本机访问 API 需在请求头携带该令牌或对应 API Key；轮换会立即使旧令牌失效，已保存的 MCP / CLI 配置需同步更新。
          </p>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <label className="flex items-center gap-2 text-xs sm:col-span-3 cursor-pointer" style={{ color: 'var(--text-secondary)' }}>
            <input
              type="checkbox"
              checked={settings.auto_backup_enabled === 'true'}
              onChange={(e) => setVal('auto_backup_enabled', e.target.checked ? 'true' : 'false')}
              className="accent-[var(--accent)]"
            />
            启用后台自动备份（服务启动时与到期自动执行）
          </label>
          <div>
            <label className="text-xs block mb-1.5" style={{ color: 'var(--text-secondary)' }}>
              备份间隔（小时）
            </label>
            <input
              type="number"
              min={1}
              max={168}
              step={1}
              value={settings.auto_backup_interval_hours ?? '24'}
              onChange={(e) => setVal('auto_backup_interval_hours', e.target.value)}
              className="input text-sm"
              aria-label="备份间隔（小时）"
            />
          </div>
          <div>
            <label className="text-xs block mb-1.5" style={{ color: 'var(--text-secondary)' }}>
              最多保留份数
            </label>
            <input
              type="number"
              min={1}
              max={100}
              step={1}
              value={settings.auto_backup_keep_last ?? '10'}
              onChange={(e) => setVal('auto_backup_keep_last', e.target.value)}
              className="input text-sm"
              aria-label="最多保留份数"
            />
          </div>
          <div className="flex items-end">
            <span className="text-[11px] leading-snug" style={{ color: 'var(--text-muted)' }}>
              超过保留份数的旧自动备份会被清理；手动备份不受影响。
            </span>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className="btn-primary text-xs flex items-center gap-1.5"
            disabled={!!actionBusy}
            onClick={handleBackupNow}
          >
            {actionBusy === 'backup' ? <Loader2 size={13} className="animate-spin" /> : <ShieldCheck size={13} />}
            立即备份
          </button>
          <button
            type="button"
            className="btn-secondary text-xs flex items-center gap-1.5"
            disabled={!!actionBusy}
            onClick={handlePruneBackups}
          >
            {actionBusy === 'prune' ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
            清理旧快照（保留 {settings.auto_backup_keep_last || '10'} 份）
          </button>
        </div>
      </div>

      {/* 分级告警阈值 */}
      <div className="card p-5 space-y-4">
        <div>
          <h3 className="font-semibold flex items-center gap-2" style={{ color: 'var(--text-primary)' }}>
            <ShieldAlert size={16} style={{ color: 'var(--warning)' }} />
            分级告警阈值
          </h3>
          <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
            后台巡检与「立即检查告警」会按这里的阈值推送 CU 不足、TTL 偏低与 OAuth 凭据临期提醒。
          </p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <div>
            <label className="text-xs block mb-1.5" style={{ color: 'var(--text-secondary)' }}>
              低 CU 告警阈值（CU）
            </label>
            <input
              type="number"
              min={0}
              step={1}
              value={settings.alert_low_cu_threshold ?? '50'}
              onChange={(e) => setVal('alert_low_cu_threshold', e.target.value)}
              className="input text-sm"
              aria-label="低 CU 告警阈值（CU）"
            />
          </div>
          <div>
            <label className="text-xs block mb-1.5" style={{ color: 'var(--text-secondary)' }}>
              低 TTL 告警阈值（小时）
            </label>
            <input
              type="number"
              min={0}
              step={0.5}
              value={settings.alert_low_ttl_hours ?? '2'}
              onChange={(e) => setVal('alert_low_ttl_hours', e.target.value)}
              className="input text-sm"
              aria-label="低 TTL 告警阈值（小时）"
            />
          </div>
          <div>
            <label className="text-xs block mb-1.5" style={{ color: 'var(--text-secondary)' }}>
              OAuth 过期预警（天）
            </label>
            <input
              type="number"
              min={0}
              step={1}
              value={settings.alert_expiry_days ?? '3'}
              onChange={(e) => setVal('alert_expiry_days', e.target.value)}
              className="input text-sm"
              aria-label="OAuth 过期预警（天）"
            />
          </div>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            className="btn-secondary text-xs flex items-center gap-1.5"
            disabled={!!actionBusy}
            onClick={handleCheckAlerts}
          >
            {actionBusy === 'alerts' ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
            立即检查告警
          </button>
          <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
            修改阈值后请先点击上方「保存全部系统设置」，再执行检查。
          </span>
        </div>
      </div>

      {/* 代理与网关选项 */}
      <div className="card p-5 space-y-4">
        <div>
          <h3 className="font-semibold flex items-center gap-2" style={{ color: 'var(--text-primary)' }}>
            <Sliders size={16} style={{ color: 'var(--accent)' }} />
            代理与网关选项
          </h3>
          <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
            控制端口转发与统一模型网关是否走本地 mihomo 代理，以及局域网 Host 白名单和网关鉴权。
          </p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label
            className="flex items-start gap-2 rounded-xl border p-3 text-xs cursor-pointer"
            style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-surface-2)' }}
          >
            <input
              type="checkbox"
              checked={settings.forward_use_local_proxy !== 'false'}
              onChange={(e) => setVal('forward_use_local_proxy', e.target.checked ? 'true' : 'false')}
              className="mt-0.5 accent-[var(--accent)]"
            />
            <span>
              <span className="font-medium block" style={{ color: 'var(--text-primary)' }}>
                端口转发走本地代理
              </span>
              <span style={{ color: 'var(--text-muted)' }}>关闭后转发隧道直接连接 Colab，不依赖本地 mihomo。</span>
            </span>
          </label>
          <label
            className="flex items-start gap-2 rounded-xl border p-3 text-xs cursor-pointer"
            style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-surface-2)' }}
          >
            <input
              type="checkbox"
              checked={settings.gateway_use_local_proxy !== 'false'}
              onChange={(e) => setVal('gateway_use_local_proxy', e.target.checked ? 'true' : 'false')}
              className="mt-0.5 accent-[var(--accent)]"
            />
            <span>
              <span className="font-medium block" style={{ color: 'var(--text-primary)' }}>
                模型网关走本地代理
              </span>
              <span style={{ color: 'var(--text-muted)' }}>统一模型网关访问上游时复用本地代理端口。</span>
            </span>
          </label>
          <label
            className="flex items-start gap-2 rounded-xl border p-3 text-xs cursor-pointer sm:col-span-2"
            style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-surface-2)' }}
          >
            <input
              type="checkbox"
              checked={settings.gateway_require_api_key === 'true'}
              onChange={(e) => setVal('gateway_require_api_key', e.target.checked ? 'true' : 'false')}
              className="mt-0.5 accent-[var(--accent)]"
            />
            <span>
              <span className="font-medium block" style={{ color: 'var(--text-primary)' }}>
                模型网关要求 API Key
              </span>
              <span style={{ color: 'var(--text-muted)' }}>开启后客户端调用 /v1/chat/completions 等统一网关接口必须携带有效 API Key。</span>
            </span>
          </label>
        </div>
        <div>
          <label className="text-xs block mb-1.5" style={{ color: 'var(--text-secondary)' }}>
            mihomo 内核下载代理
          </label>
          <input
            type="text"
            value={settings.mihomo_download_proxy ?? ''}
            onChange={(e) => setVal('mihomo_download_proxy', e.target.value)}
            placeholder="http://127.0.0.1:7890（留空则直连 GitHub 下载）"
            className="input text-sm font-mono"
          />
        </div>
        <div>
          <label className="text-xs block mb-1.5" style={{ color: 'var(--text-secondary)' }}>
            允许访问的 Host 白名单（allowed_hosts）
          </label>
          <textarea
            rows={3}
            value={settings.allowed_hosts ?? ''}
            onChange={(e) => setVal('allowed_hosts', e.target.value)}
            placeholder="每行或逗号分隔，例如：127.0.0.1, localhost, 192.168.1.20"
            className="input text-sm font-mono resize-y"
          />
          <p className="text-[11px] mt-1" style={{ color: 'var(--text-muted)' }}>
            默认仅放行 127.0.0.1 / localhost / [::1]；需要局域网其他设备访问本机面板时在此追加对应 IP 或主机名。
          </p>
        </div>
      </div>

      {/* Webhook & Desktop Notifications */}
      <div className="card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Bell className="w-4 h-4 text-amber-500" />
            <div className="text-sm font-semibold">桌面强提醒与多渠道 Webhook 通知</div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleTestDesktopNotify}
              className="px-3 py-1.5 rounded-xl border border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 text-xs font-semibold hover:bg-emerald-500/20 cursor-pointer"
            >
              测试桌面强提醒
            </button>
            <button
              type="button"
              onClick={handleTestWebhook}
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs font-semibold hover:border-[var(--border-strong)] cursor-pointer"
            >
              发送 Webhook 测试
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-5 text-xs">
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={settings.desktop_notify_enabled !== 'false'}
              onChange={(e) => setVal('desktop_notify_enabled', e.target.checked ? 'true' : 'false')}
              className="accent-blue-600"
            />
            <span>抢卡胜出时弹出 Windows 桌面强提醒（最小化浏览器也不错过）</span>
          </label>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={settings.webhook_auto_push_on_win !== 'false'}
              onChange={(e) => setVal('webhook_auto_push_on_win', e.target.checked ? 'true' : 'false')}
              className="accent-blue-600"
            />
            <span>抢卡胜出自动推送 Webhook（需在下方填写 URL）</span>
          </label>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
          <label className="block">
            <span className="text-[var(--text-secondary)]">通知渠道</span>
            <select
              value={settings.webhook_provider || 'feishu'}
              onChange={(e) => setVal('webhook_provider', e.target.value)}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            >
              <option value="feishu">飞书机器人</option>
              <option value="dingtalk">钉钉机器人</option>
              <option value="wecom">企业微信</option>
              <option value="telegram">Telegram Bot</option>
              <option value="bark">Bark iOS 推送</option>
            </select>
          </label>
          <label className="block md:col-span-2">
            <span className="text-[var(--text-secondary)]">Webhook URL</span>
            <input
              value={settings.webhook_url || ''}
              onChange={(e) => setVal('webhook_url', e.target.value)}
              placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm font-mono"
            />
          </label>
        </div>
      </div>

      {/* Security Drill & Save */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          onClick={handleSimulateAlert}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs font-semibold cursor-pointer"
        >
          <ShieldAlert className="w-4 h-4" /> 演练异常登录告警联动
        </button>

        <button
          type="button"
          disabled={saving}
          onClick={handleSave}
          className="inline-flex items-center gap-1.5 px-6 py-2.5 rounded-xl bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 shadow-sm cursor-pointer disabled:opacity-50"
        >
          <Save className="w-4 h-4" /> {saving ? '保存中...' : '保存全部系统设置'}
        </button>
      </div>
    </div>
  );
};
