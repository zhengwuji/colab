import React, { useCallback, useEffect, useState } from 'react';
import { Activity, Cpu, Download, FileCode2, Globe, Play, Plus, RefreshCw, RotateCcw, Square, Trash2 } from 'lucide-react';
import { apiFetch } from '../api';
import { Modal } from '../components/Modal';
import type { ProxyNode, RegionSummary } from '../types';

interface ProxiesPageProps {
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

export const ProxiesPage: React.FC<ProxiesPageProps> = ({ onRefreshGlobal, onToast }) => {
  const [nodes, setNodes] = useState<ProxyNode[]>([]);
  const [subs, setSubs] = useState<Array<{ id: string; name: string; url: string; format: string; node_count: number }>>([]);
  const [regions, setRegions] = useState<RegionSummary[]>([]);
  const [countryFilter, setCountryFilter] = useState('');
  const [checking, setChecking] = useState(false);

  const [importOpen, setImportOpen] = useState(false);
  const [subName, setSubName] = useState('');
  const [subUrl, setSubUrl] = useState('');
  const [subContent, setSubContent] = useState('');

  const [mihomoOpen, setMihomoOpen] = useState(false);
  const [mihomoYaml, setMihomoYaml] = useState('');
  const [kernelStatus, setKernelStatus] = useState<{
    running: boolean;
    pid: number | null;
    binary_found: boolean;
    binary_path: string;
    expected_bin_dir: string;
    config_path: string;
  } | null>(null);
  const [kernelBusy, setKernelBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const q = countryFilter ? `?country=${encodeURIComponent(countryFilter)}` : '';
      const [res, kRes] = await Promise.all([
        apiFetch<{ nodes: ProxyNode[]; subscriptions: typeof subs; regions: RegionSummary[] }>(`/api/proxies${q}`),
        apiFetch<{
          running: boolean;
          pid: number | null;
          binary_found: boolean;
          binary_path: string;
          expected_bin_dir: string;
          config_path: string;
        }>('/api/proxies/kernel/status'),
      ]);
      setNodes(res.nodes);
      setSubs(res.subscriptions);
      setRegions(res.regions);
      setKernelStatus(kRes);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [countryFilter, onToast]);

  useEffect(() => {
    load();
  }, [load]);

  const handlePreflightAll = async (nodeIds?: string[]) => {
    setChecking(true);
    try {
      const res = await apiFetch<{ checked: number; healthy: number; degraded: number; offline: number }>('/api/proxies/preflight', {
        method: 'POST',
        body: JSON.stringify({ node_ids: nodeIds || null }),
      });
      onToast(`预检完成（共 ${res.checked} 节点）：健康 ${res.healthy} / 降级 ${res.degraded} / 熔断 ${res.offline}`);
      await load();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setChecking(false);
    }
  };

  const handleResetCircuits = async () => {
    try {
      const res = await apiFetch<{ reset_count: number }>('/api/proxies/reset-circuits', { method: 'POST' });
      onToast(`已复位 ${res.reset_count} 个熔断/半开节点`);
      await load();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleImport = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const res = await apiFetch<{
        imported_count: number;
        diagnostics?: { detected_format_label?: string; total_candidates?: number; skipped?: Record<string, number> };
      }>('/api/proxies/subscriptions', {
        method: 'POST',
        body: JSON.stringify({ name: subName, url: subUrl, content: subContent }),
      });
      const fmtLabel = res.diagnostics?.detected_format_label ? `（格式：${res.diagnostics.detected_format_label}）` : '';
      const skippedEntries = Object.values(res.diagnostics?.skipped || {}).reduce((a, b) => a + b, 0);
      const skipNote = skippedEntries > 0 ? ` · 自动跳过策略组/重复等 ${skippedEntries} 条` : '';
      onToast(`订阅导入成功${fmtLabel}：新增 ${res.imported_count} 个区域代理节点${skipNote}`);
      setImportOpen(false);
      setSubName('');
      setSubUrl('');
      setSubContent('');
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleDeleteSub = async (id: string) => {
    if (!window.confirm('删除订阅将同时移除其下属节点，确认继续？')) return;
    try {
      await apiFetch(`/api/proxies/subscriptions/${id}`, { method: 'DELETE' });
      onToast('已删除订阅');
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const openMihomo = async () => {
    try {
      const txt = await apiFetch<string>('/api/proxies/mihomo-config');
      setMihomoYaml(txt);
      setMihomoOpen(true);
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleKernelAction = async (action: 'start' | 'stop' | 'download') => {
    setKernelBusy(true);
    try {
      const res = await apiFetch<{
        ok: boolean;
        message?: string;
        running: boolean;
        pid: number | null;
        binary_found: boolean;
        binary_path: string;
        expected_bin_dir: string;
        config_path: string;
      }>(`/api/proxies/kernel/${action}`, { method: 'POST' });
      setKernelStatus(res);
      onToast(res.message || (action === 'start' ? 'mihomo 代理内核已启动' : action === 'download' ? 'mihomo 内核下载完成' : 'mihomo 代理内核已停止'), res.ok ? 'ok' : 'err');
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setKernelBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* Top Action Bar */}
      <div className="card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Globe className="w-4 h-4 text-blue-600" />
            <div>
              <div className="text-sm font-semibold">区域代理节点池（支持预检健康分 + 熔断半开恢复）</div>
              <div className="text-xs text-[var(--text-muted)]">抢卡前自动剔除异常节点，降低官方 Colab CLI 经由代理连接失败率</div>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={checking}
              onClick={() => handlePreflightAll()}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-emerald-600 text-white text-xs font-semibold hover:bg-emerald-700 cursor-pointer disabled:opacity-50"
            >
              <Activity className={`w-3.5 h-3.5 ${checking ? 'animate-spin' : ''}`} />
              {checking ? '预检探测中...' : '全池 Colab 预检'}
            </button>
            <button
              type="button"
              onClick={handleResetCircuits}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs font-medium hover:border-[var(--border-strong)] cursor-pointer"
            >
              <RotateCcw className="w-3.5 h-3.5" /> 重置熔断
            </button>
            <button
              type="button"
              onClick={openMihomo}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs font-medium hover:border-[var(--border-strong)] cursor-pointer"
            >
              <FileCode2 className="w-3.5 h-3.5" /> 导出 mihomo 配置
            </button>
            <button
              type="button"
              onClick={() => setImportOpen(true)}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" /> 导入订阅 / 节点
            </button>
          </div>
        </div>

        {/* Managed Local mihomo Proxy Kernel Bar */}
        {kernelStatus && (
          <div className="card-muted p-3.5 flex flex-wrap items-center justify-between gap-3 text-xs border border-indigo-500/25">
            <div className="flex items-start gap-2.5 min-w-0">
              <Cpu className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0 mt-0.5" />
              <div className="min-w-0">
                <div className="font-semibold flex items-center gap-2 flex-wrap">
                  <span>内置 mihomo 多区域代理内核托管</span>
                  <span
                    className={`text-[11px] px-2 py-0.5 rounded-full font-semibold ${
                      kernelStatus.running
                        ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                        : 'bg-slate-500/15 text-slate-600 dark:text-slate-300'
                    }`}
                  >
                    {kernelStatus.running ? `运行中 (PID ${kernelStatus.pid})` : '未启动'}
                  </span>
                </div>
                <div className="text-[11px] text-[var(--text-muted)] mt-0.5 truncate">
                  {kernelStatus.binary_found
                    ? `内核路径：${kernelStatus.binary_path} · 自动加载最新多端口 YAML 并在 stop.bat 时随主程序退出`
                    : `未检测到 mihomo.exe，放入 ${kernelStatus.expected_bin_dir} 或在「系统设置」指定路径后可一键启动（点击启动也会先生成配置）`}
                </div>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {!kernelStatus.binary_found && (
                <button
                  type="button"
                  disabled={kernelBusy}
                  onClick={() => handleKernelAction('download')}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-indigo-500/40 bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 font-semibold hover:bg-indigo-500/20 cursor-pointer disabled:opacity-50"
                >
                  <Download className="w-3.5 h-3.5" /> 一键安装 mihomo.exe
                </button>
              )}
              {kernelStatus.running ? (
                <button
                  type="button"
                  disabled={kernelBusy}
                  onClick={() => handleKernelAction('stop')}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white font-semibold cursor-pointer disabled:opacity-50"
                >
                  <Square className="w-3 h-3 fill-current" /> 停止代理内核
                </button>
              ) : (
                <button
                  type="button"
                  disabled={kernelBusy}
                  onClick={() => handleKernelAction('start')}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer disabled:opacity-50"
                >
                  <Play className="w-3 h-3 fill-current" /> 启动代理内核
                </button>
              )}
            </div>
          </div>
        )}

        {/* Region Filter Cards */}
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => setCountryFilter('')}
            className={`px-3 py-1.5 rounded-xl text-xs font-medium border cursor-pointer ${
              countryFilter === ''
                ? 'border-blue-500 bg-blue-500/10 text-blue-700 dark:text-blue-300'
                : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)]'
            }`}
          >
            全部区域 ({regions.reduce((s, r) => s + r.total_nodes, 0)})
          </button>
          {regions.map((r) => (
            <button
              key={r.code}
              type="button"
              onClick={() => setCountryFilter(r.code)}
              className={`px-3 py-1.5 rounded-xl text-xs font-medium border cursor-pointer ${
                countryFilter === r.code
                  ? 'border-blue-500 bg-blue-500/10 text-blue-700 dark:text-blue-300'
                  : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)]'
              }`}
            >
              {r.code} {r.name} · 健康 {r.healthy_nodes}/{r.total_nodes} · {r.avg_latency_ms}ms
            </button>
          ))}
        </div>

        {/* Subscription Pills */}
        <div className="flex flex-wrap gap-2 pt-2 border-t border-[var(--border-subtle)] text-xs">
          {subs.map((s) => (
            <div key={s.id} className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl bg-[var(--bg-surface-2)] border border-[var(--border-subtle)]">
              <span className="font-semibold">{s.name}</span>
              <span className="text-[var(--text-muted)]">{s.node_count} 节点</span>
              <button type="button" onClick={() => handleDeleteSub(s.id)} className="hover:text-rose-600 cursor-pointer" title="删除订阅">
                <Trash2 className="w-3 h-3" />
              </button>
            </div>
          ))}
        </div>
      </div>

      {/* Nodes Table */}
      <div tabIndex={0} role="region" aria-label="区域代理节点列表" className="table-wrapper">
        <table>
          <thead>
            <tr>
              <th>节点名称</th>
              <th>国家/区域</th>
              <th>协议</th>
              <th>本地监听端口</th>
              <th>健康分</th>
              <th>延迟</th>
              <th>熔断器状态</th>
              <th>成功/失败</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {nodes.length === 0 ? (
              <tr>
                <td colSpan={9} className="text-center py-10 text-sm text-[var(--text-muted)]">
                  当前暂无代理节点，请点击右上角「导入订阅 / 节点」导入你的真实机场订阅或节点链接。
                </td>
              </tr>
            ) : (
              nodes.map((n) => (
                <tr key={n.id}>
                  <td className="font-medium">{n.name}</td>
                  <td>
                    <span className="px-2 py-0.5 rounded bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] text-xs font-medium">
                      {n.country_code} {n.country_name}
                    </span>
                  </td>
                  <td className="uppercase text-xs font-mono text-[var(--text-secondary)]">{n.protocol}</td>
                  <td className="font-mono text-xs">127.0.0.1:{n.local_port}</td>
                  <td>
                    <div className="flex items-center gap-2">
                      <div className="w-16 h-1.5 rounded-full bg-[var(--bg-surface-2)] overflow-hidden">
                        <div
                          className={`h-full rounded-full ${
                            n.health_score >= 80 ? 'bg-emerald-500' : n.health_score >= 55 ? 'bg-amber-500' : 'bg-rose-500'
                          }`}
                          style={{ width: `${n.health_score}%` }}
                        />
                      </div>
                      <span className="text-xs font-bold">{n.health_score}</span>
                    </div>
                  </td>
                  <td className="text-xs font-mono">{n.latency_ms} ms</td>
                  <td>
                    <span
                      className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                        n.circuit_state === 'closed'
                          ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                          : n.circuit_state === 'half_open'
                            ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                            : 'bg-rose-500/15 text-rose-600 dark:text-rose-300'
                      }`}
                    >
                      {n.circuit_state === 'closed' ? '正常闭环' : n.circuit_state === 'half_open' ? '半开试探' : '已熔断'}
                    </span>
                  </td>
                  <td className="text-xs text-[var(--text-secondary)]">
                    {n.success_count} / {n.fail_count}
                  </td>
                  <td>
                    <button
                      type="button"
                      onClick={() => handlePreflightAll([n.id])}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-xs hover:bg-[var(--bg-surface-2)] cursor-pointer"
                    >
                      <RefreshCw className="w-3 h-3" /> 单测
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* Import Subscription Modal */}
      <Modal open={importOpen} title="导入代理订阅或节点链接" onClose={() => setImportOpen(false)}>
        <form onSubmit={handleImport} className="space-y-3 text-xs">
          <label className="block">
            <span className="text-[var(--text-secondary)]">订阅名称 *</span>
            <input
              required
              value={subName}
              onChange={(e) => setSubName(e.target.value)}
              placeholder="如 欧洲专线订阅"
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
          </label>
          <label className="block">
            <span className="text-[var(--text-secondary)]">订阅链接 URL（选填）</span>
            <input
              value={subUrl}
              onChange={(e) => setSubUrl(e.target.value)}
              placeholder="https://example.com/sub?type=clash"
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
          </label>
          <label className="block">
            <span className="text-[var(--text-secondary)]">或粘贴节点内容（支持 VMess / VLESS / Trojan / SS / Clash YAML）</span>
            <textarea
              rows={5}
              value={subContent}
              onChange={(e) => setSubContent(e.target.value)}
              placeholder="vless://uuid@se-01.example.com:443#瑞典-斯德哥尔摩-01"
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-mono text-xs"
            />
          </label>
          <div className="flex justify-end gap-2">
            <button type="button" onClick={() => setImportOpen(false)} className="px-4 py-2 rounded-xl border border-[var(--border-subtle)] cursor-pointer">
              取消
            </button>
            <button type="submit" className="px-4 py-2 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer">
              解析并导入
            </button>
          </div>
        </form>
      </Modal>

      {/* Mihomo Config Modal */}
      <Modal open={mihomoOpen} title="自动生成的 mihomo (Clash Meta) 多端口代理配置" onClose={() => setMihomoOpen(false)} maxWidth="740px">
        <div className="space-y-3">
          <div className="flex justify-end">
            <button
              type="button"
              onClick={async () => {
                await navigator.clipboard.writeText(mihomoYaml);
                onToast('已复制 mihomo YAML 配置');
              }}
              className="px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-semibold cursor-pointer"
            >
              复制全部 YAML
            </button>
          </div>
          <pre className="p-4 rounded-xl bg-slate-950 text-slate-100 text-xs overflow-auto max-h-[420px] font-mono">{mihomoYaml}</pre>
        </div>
      </Modal>
    </div>
  );
};
