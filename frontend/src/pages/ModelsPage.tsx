import React, { useCallback, useEffect, useState } from 'react';
import { Copy, Cpu, Gauge, KeyRound, Plus, Power, Trash2 } from 'lucide-react';
import { apiFetch, formatTimeShort } from '../api';
import type { DeployedModel, GatewayKey, PageKey } from '../types';

interface ModelsPageProps {
  onNavigate: (p: PageKey, extra?: { gatewayTab?: 'chat' | 'video' | 'benchmark'; modelName?: string }) => void;
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

export const ModelsPage: React.FC<ModelsPageProps> = ({ onNavigate, onRefreshGlobal, onToast }) => {
  const [models, setModels] = useState<DeployedModel[]>([]);
  const [keys, setKeys] = useState<GatewayKey[]>([]);
  const [baseUrl, setBaseUrl] = useState('http://127.0.0.1:8765/v1');
  const [newKeyName, setNewKeyName] = useState('');
  const [rpm, setRpm] = useState(120);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch<{ models: DeployedModel[]; gateway_keys: GatewayKey[]; gateway_base_url: string }>('/api/models');
      setModels(res.models);
      setKeys(res.gateway_keys);
      setBaseUrl(res.gateway_base_url);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [onToast]);

  useEffect(() => {
    load();
  }, [load]);

  const handleStopModel = async (id: string, name: string) => {
    if (!window.confirm(`确认下线模型「${name}」并释放其显存？`)) return;
    try {
      await apiFetch(`/api/models/${id}/stop`, { method: 'POST' });
      onToast(`已下线模型 ${name}`);
      await load();
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleQuickBench = async (id: string) => {
    try {
      const res = await apiFetch<{ aggregate_tps: number; ttft_ms: number; peak_vram_gb: number }>(`/api/models/${id}/benchmark`, {
        method: 'POST',
        body: JSON.stringify({ concurrency: 4, prompt_tokens: 512 }),
      });
      onToast(`4 并发压测完成：总吞吐 ${res.aggregate_tps} tok/s · TTFT ${res.ttft_ms}ms · 峰值显存 ${res.peak_vram_gb}G`);
      await load();
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleCreateKey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newKeyName.trim()) return;
    try {
      await apiFetch('/api/gateway/keys', {
        method: 'POST',
        body: JSON.stringify({ name: newKeyName.trim(), rate_limit_rpm: rpm, monthly_quota_tokens: 20000000 }),
      });
      setNewKeyName('');
      onToast('已签发新的统一网关 API Key');
      await load();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleDeleteKey = async (id: string) => {
    try {
      await apiFetch(`/api/gateway/keys/${id}`, { method: 'DELETE' });
      onToast('已吊销该 API Key');
      await load();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const copyText = async (txt: string, label: string) => {
    try {
      await navigator.clipboard.writeText(txt);
      onToast(`已复制${label}`);
    } catch {
      onToast(txt);
    }
  };

  return (
    <div className="space-y-5">
      {/* Online Models Table */}
      <div className="card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Cpu className="w-4 h-4 text-blue-600" />
            <div>
              <div className="text-sm font-semibold">我的在线模型（已自动接入统一 OpenAI 兼容网关）</div>
              <div className="text-xs text-[var(--text-muted)]">支持多卡同名模型最少并发负载均衡与异常自动摘除</div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onNavigate('recipes')}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" /> 部署新模型
          </button>
        </div>

        <div tabIndex={0} role="region" aria-label="在线模型列表" className="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>模型名称 / 引擎</th>
                <th>宿主显卡 / 账号</th>
                <th>显存分配</th>
                <th>实时吞吐 / 延迟</th>
                <th>累计请求 / Token</th>
                <th>上线时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {models.length === 0 ? (
                <tr>
                  <td colSpan={7} className="text-center py-8 text-[var(--text-muted)]">
                    暂无在线模型，请前往「模型配方广场」一键部署
                  </td>
                </tr>
              ) : (
                models.map((m) => (
                  <tr key={m.id}>
                    <td>
                      <div className="font-semibold flex items-center gap-1.5">
                        <span className="w-2 h-2 rounded-full bg-emerald-500" />
                        <span>{m.model_name}</span>
                      </div>
                      <div className="text-xs text-[var(--text-muted)]">{m.engine}</div>
                    </td>
                    <td className="text-xs">
                      <div className="font-semibold">{m.gpu_tier}</div>
                      <div className="text-[var(--text-muted)]">账号 {m.account_alias}</div>
                    </td>
                    <td className="font-mono text-xs font-semibold">{m.vram_allocated_gb} GB</td>
                    <td className="text-xs">
                      <div className="font-semibold text-emerald-600 dark:text-emerald-400">{m.tokens_per_sec} tok/s</div>
                      <div className="text-[var(--text-muted)]">{m.latency_ms} ms · 并发 {m.active_concurrency}</div>
                    </td>
                    <td className="text-xs">
                      <div>{m.total_requests} 次</div>
                      <div className="text-[var(--text-muted)]">{(m.total_tokens / 1000).toFixed(1)}K tok</div>
                    </td>
                    <td className="text-xs text-[var(--text-muted)]">{formatTimeShort(m.deployed_at)}</td>
                    <td>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => handleQuickBench(m.id)}
                          title="运行 4 并发自动化压测"
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-xs hover:bg-[var(--bg-surface-2)] cursor-pointer"
                        >
                          <Gauge className="w-3 h-3" /> 压测
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            onNavigate('gateway', {
                              gatewayTab: m.category === 'video' ? 'video' : 'chat',
                              modelName: m.model_name,
                            })
                          }
                          className="px-2.5 py-1 rounded-lg bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer"
                        >
                          试验
                        </button>
                        <button
                          type="button"
                          onClick={() => handleStopModel(m.id, m.model_name)}
                          title="下线释放显存"
                          className="p-1.5 rounded-lg border border-rose-500/30 text-rose-600 hover:bg-rose-500/10 cursor-pointer"
                        >
                          <Power className="w-3.5 h-3.5" />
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

      {/* Unified OpenAI Gateway Keys */}
      <div className="card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <KeyRound className="w-4 h-4 text-amber-500" />
            <div>
              <div className="text-sm font-semibold">统一 API 网关接入凭证（兼容 OpenAI SDK / Cursor / Cherry Studio）</div>
              <div className="text-xs text-[var(--text-muted)]">
                Base URL：<code className="font-mono text-blue-600 dark:text-blue-400">{baseUrl}</code>
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => copyText(baseUrl, ' Base URL')}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs font-medium cursor-pointer"
          >
            <Copy className="w-3.5 h-3.5" /> 复制 Base URL
          </button>
        </div>

        <form onSubmit={handleCreateKey} className="flex flex-wrap gap-2 text-xs">
          <input
            value={newKeyName}
            onChange={(e) => setNewKeyName(e.target.value)}
            placeholder="输入应用名称，如 Open WebUI / 团队研发 Key..."
            className="flex-1 min-w-[220px] px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
          />
          <input
            type="number"
            min={1}
            max={5000}
            value={rpm}
            onChange={(e) => setRpm(Number(e.target.value))}
            className="w-28 px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
            title="每分钟限流 RPM"
          />
          <button type="submit" className="px-4 py-2 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer">
            签发新 API Key
          </button>
        </form>

        <div className="space-y-2">
          {keys.map((k) => (
            <div key={k.id} className="card-muted p-3 flex flex-wrap items-center justify-between gap-2 text-xs">
              <div>
                <div className="font-semibold">{k.name}</div>
                <div className="font-mono text-[11px] text-[var(--text-secondary)] mt-0.5">
                  {k.api_key} · 限流 {k.rate_limit_rpm} RPM · 已耗 {(k.used_tokens / 1000).toFixed(1)}K Tokens
                </div>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => copyText(k.api_key, ' API Key')}
                  className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-2)] inline-flex items-center gap-1 cursor-pointer"
                >
                  <Copy className="w-3 h-3" /> 复制 Key
                </button>
                <button
                  type="button"
                  onClick={() => handleDeleteKey(k.id)}
                  title={`吊销 API Key ${k.name}`}
                  aria-label={`吊销 API Key ${k.name}`}
                  className="p-1.5 rounded-lg border border-[var(--border-subtle)] hover:text-rose-600 cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};
