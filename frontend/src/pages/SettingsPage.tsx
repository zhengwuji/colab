import React, { useCallback, useEffect, useState } from 'react';
import { Bell, Bot, Copy, ExternalLink, Save, ShieldAlert, Sliders, Terminal } from 'lucide-react';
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

export const SettingsPage: React.FC<SettingsPageProps> = ({ onRefreshGlobal, onToast }) => {
  const [settings, setSettings] = useState<Record<string, string>>({});
  const [aiManifest, setAiManifest] = useState<AiManifest | null>(null);
  const [saving, setSaving] = useState(false);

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
