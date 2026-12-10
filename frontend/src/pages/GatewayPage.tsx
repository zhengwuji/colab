import React, { useCallback, useEffect, useState } from 'react';
import { Bot, Gauge, MessageSquare, Scale, Send, Video } from 'lucide-react';
import { apiFetch } from '../api';
import type { DeployedModel } from '../types';

interface GatewayPageProps {
  initialTab?: 'chat' | 'video' | 'arena' | 'benchmark';
  initialModelName?: string;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

export const GatewayPage: React.FC<GatewayPageProps> = ({ initialTab, initialModelName, onToast }) => {
  const [tab, setTab] = useState<'chat' | 'video' | 'arena' | 'benchmark'>(initialTab || 'chat');
  const [models, setModels] = useState<DeployedModel[]>([]);

  // Chat state
  const [chatModel, setChatModel] = useState(initialModelName || '');
  const [chatInput, setChatInput] = useState('');
  const [chatHistory, setChatHistory] = useState<Array<{ role: 'user' | 'assistant'; content: string; meta?: string }>>([]);
  const [chatBusy, setChatBusy] = useState(false);

  // Video state
  const [videoPrompt, setVideoPrompt] = useState('赛博朋克霓虹雨夜，一台透明水冷量子超算主机镜头缓慢环绕，电影级光追，4K');
  const [videoDur, setVideoDur] = useState(5);
  const [videoJobs, setVideoJobs] = useState<
    Array<{ id: string; model: string; prompt: string; resolution: string; duration_sec: number; render_time_sec: number; estimated_cost_cny: number }>
  >([]);
  const [videoBusy, setVideoBusy] = useState(false);

  // Arena state
  const [arenaPrompt, setArenaPrompt] = useState('请用简洁的架构图思路，对比 vLLM 与 SGLang 在多并发 KV Cache 复用上的核心差异。');
  const [arenaRes, setArenaRes] = useState<{ left: { model: string; text: string; meta: string }; right: { model: string; text: string; meta: string } } | null>(null);
  const [arenaBusy, setArenaBusy] = useState(false);

  // Benchmark state
  const [benchModelId, setBenchModelId] = useState('');
  const [benchConc, setBenchConc] = useState(4);
  const [benchTokens, setBenchTokens] = useState(512);
  const [benchRes, setBenchRes] = useState<{
    model_name: string;
    gpu_tier: string;
    concurrency: number;
    ttft_ms: number;
    tpot_ms: number;
    aggregate_tps: number;
    per_user_tps: number;
    peak_vram_gb: number;
  } | null>(null);
  const [benchBusy, setBenchBusy] = useState(false);

  const loadModels = useCallback(async () => {
    try {
      const res = await apiFetch<{ models: DeployedModel[] }>('/api/models');
      setModels(res.models);
      if (res.models.length > 0) {
        const firstChat = res.models.find((m) => m.category === 'chat') || res.models[0];
        setChatModel((prev) => prev || initialModelName || firstChat.model_name);
        setBenchModelId((prev) => prev || firstChat.id);
      }
    } catch {
      // ignore
    }
  }, [initialModelName]);

  useEffect(() => {
    loadModels();
  }, [loadModels]);

  useEffect(() => {
    if (initialTab) setTab(initialTab);
  }, [initialTab]);

  const sendChat = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!chatInput.trim()) return;
    const prompt = chatInput.trim();
    setChatInput('');
    setChatHistory((prev) => [...prev, { role: 'user', content: prompt }]);
    setChatBusy(true);
    try {
      const res = await apiFetch<{
        model: string;
        choices: Array<{ message: { content: string } }>;
        devil_meta?: { account_alias: string; gpu_tier: string; latency_ms: number; tokens_per_sec: number };
      }>('/v1/chat/completions', {
        method: 'POST',
        body: JSON.stringify({ model: chatModel || null, messages: [{ role: 'user', content: prompt }] }),
      });
      const meta = res.devil_meta
        ? `${res.model} · ${res.devil_meta.account_alias}/${res.devil_meta.gpu_tier} · ${res.devil_meta.latency_ms}ms · ${res.devil_meta.tokens_per_sec} tok/s`
        : res.model;
      setChatHistory((prev) => [...prev, { role: 'assistant', content: res.choices[0]?.message?.content || '', meta }]);
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setChatBusy(false);
    }
  };

  const generateVideo = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!videoPrompt.trim()) return;
    setVideoBusy(true);
    try {
      const res = await apiFetch<{
        id: string;
        model: string;
        prompt: string;
        resolution: string;
        duration_sec: number;
        render_time_sec: number;
        estimated_cost_cny: number;
      }>('/v1/videos/generations', {
        method: 'POST',
        body: JSON.stringify({ prompt: videoPrompt.trim(), duration_sec: videoDur, resolution: '1080p' }),
      });
      setVideoJobs((prev) => [res, ...prev]);
      onToast(`视频生成任务 ${res.id} 完成（预估成本 ¥${res.estimated_cost_cny}）`);
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setVideoBusy(false);
    }
  };

  const runArena = async () => {
    if (!arenaPrompt.trim()) return;
    setArenaBusy(true);
    try {
      const chatModels = models.filter((m) => m.category === 'chat');
      const res = await apiFetch<{
        left: { model: string; choices: Array<{ message: { content: string } }>; devil_meta?: { latency_ms: number; tokens_per_sec: number } };
        right: { model: string; choices: Array<{ message: { content: string } }>; devil_meta?: { latency_ms: number; tokens_per_sec: number } };
      }>('/api/gateway/arena', {
        method: 'POST',
        body: JSON.stringify({
          prompt: arenaPrompt,
          model_a: chatModels[0]?.model_name || null,
          model_b: chatModels[1]?.model_name || chatModels[0]?.model_name || null,
        }),
      });
      setArenaRes({
        left: {
          model: res.left.model,
          text: res.left.choices[0]?.message?.content || '',
          meta: `${res.left.devil_meta?.latency_ms || 0}ms · ${res.left.devil_meta?.tokens_per_sec || 0} tok/s`,
        },
        right: {
          model: res.right.model,
          text: res.right.choices[0]?.message?.content || '',
          meta: `${res.right.devil_meta?.latency_ms || 0}ms · ${res.right.devil_meta?.tokens_per_sec || 0} tok/s`,
        },
      });
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setArenaBusy(false);
    }
  };

  const runBenchmark = async () => {
    if (!benchModelId) return onToast('请先选择待压测的在线模型', 'err');
    setBenchBusy(true);
    try {
      const res = await apiFetch<typeof benchRes>(`/api/models/${benchModelId}/benchmark`, {
        method: 'POST',
        body: JSON.stringify({ concurrency: benchConc, prompt_tokens: benchTokens }),
      });
      setBenchRes(res);
      onToast('并发性能压测完成，结果已回写至模型配方');
    } catch (err) {
      onToast((err as Error).message, 'err');
    } finally {
      setBenchBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* Mode Tabs */}
      <div className="flex flex-wrap items-center gap-2">
        {(
          [
            ['chat', '对话试聊 (/v1/chat)', MessageSquare],
            ['video', '视频生成 (/v1/videos)', Video],
            ['arena', '双模型对比竞技场', Scale],
            ['benchmark', '自动化并发压测', Gauge],
          ] as const
        ).map(([k, lbl, Icon]) => (
          <button
            key={k}
            type="button"
            onClick={() => setTab(k)}
            className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold border cursor-pointer ${
              tab === k
                ? 'border-blue-600 bg-blue-600 text-white'
                : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            <Icon className="w-3.5 h-3.5" /> {lbl}
          </button>
        ))}
      </div>

      {/* Chat Tab */}
      {tab === 'chat' && (
        <div className="card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold">
              <Bot className="w-4 h-4 text-blue-600" /> OpenAI 兼容统一网关直连试聊
            </div>
            <select
              value={chatModel}
              onChange={(e) => setChatModel(e.target.value)}
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs"
            >
              {models
                .filter((m) => m.category === 'chat')
                .map((m) => (
                  <option key={m.id} value={m.model_name}>
                    {m.model_name} ({m.account_alias} · {m.gpu_tier})
                  </option>
                ))}
            </select>
          </div>

          <div className="h-[340px] overflow-y-auto space-y-3 p-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]">
            {chatHistory.length === 0 ? (
              <div className="h-full flex items-center justify-center text-xs text-[var(--text-muted)]">
                向在线大模型发送任意问题，实时验证统一网关路由与吞吐速度
              </div>
            ) : (
              chatHistory.map((m, idx) => (
                <div key={idx} className={`flex flex-col ${m.role === 'user' ? 'items-end' : 'items-start'}`}>
                  <div
                    className={`max-w-[82%] px-3.5 py-2.5 rounded-2xl text-xs whitespace-pre-wrap leading-relaxed ${
                      m.role === 'user' ? 'bg-blue-600 text-white' : 'bg-[var(--bg-surface)] border border-[var(--border-subtle)]'
                    }`}
                  >
                    {m.content}
                  </div>
                  {m.meta && <span className="text-[10px] text-[var(--text-muted)] mt-1">{m.meta}</span>}
                </div>
              ))
            )}
          </div>

          <form onSubmit={sendChat} className="flex gap-2">
            <input
              value={chatInput}
              onChange={(e) => setChatInput(e.target.value)}
              placeholder="输入对话内容..."
              className="flex-1 px-3.5 py-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm outline-none focus:border-blue-500"
            />
            <button
              type="submit"
              disabled={chatBusy}
              className="inline-flex items-center gap-1.5 px-5 py-2.5 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer disabled:opacity-50"
            >
              <Send className="w-3.5 h-3.5" /> {chatBusy ? '生成中...' : '发送'}
            </button>
          </form>
        </div>
      )}

      {/* Video Generation Tab */}
      {tab === 'video' && (
        <div className="card p-5 space-y-4">
          <div className="text-sm font-semibold">文生视频试验场（路由至在线 MiniMax-H3 引擎）</div>
          <form onSubmit={generateVideo} className="space-y-3 text-xs">
            <textarea
              rows={3}
              value={videoPrompt}
              onChange={(e) => setVideoPrompt(e.target.value)}
              className="w-full p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="inline-flex items-center gap-2">
                <span>视频时长：</span>
                <select
                  value={videoDur}
                  onChange={(e) => setVideoDur(Number(e.target.value))}
                  className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
                >
                  <option value={5}>5 秒 (1080p)</option>
                  <option value={10}>10 秒 (1080p)</option>
                </select>
              </label>
              <button
                type="submit"
                disabled={videoBusy}
                className="px-5 py-2 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer disabled:opacity-50"
              >
                {videoBusy ? '正在渲染...' : '生成视频'}
              </button>
            </div>
          </form>

          {videoJobs.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2">
              {videoJobs.map((j) => (
                <div key={j.id} className="card-muted p-4 space-y-2 text-xs">
                  <div className="h-28 rounded-xl bg-gradient-to-br from-indigo-900 via-slate-900 to-cyan-900 text-white flex flex-col items-center justify-center p-3 text-center">
                    <Video className="w-6 h-6 text-cyan-300 mb-1" />
                    <div className="font-semibold">1080p 视频渲染完成 · {j.duration_sec}s</div>
                    <div className="text-[11px] text-slate-300">{j.model} · 耗时 {j.render_time_sec}s</div>
                  </div>
                  <div className="text-[var(--text-secondary)] line-clamp-2">{j.prompt}</div>
                  <div className="flex justify-between text-[11px] text-[var(--text-muted)]">
                    <span>任务 {j.id}</span>
                    <span className="text-emerald-600 dark:text-emerald-400 font-semibold">单条实算成本 ≈ ¥{j.estimated_cost_cny}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Arena Comparison Tab */}
      {tab === 'arena' && (
        <div className="card p-5 space-y-4">
          <div className="text-sm font-semibold">双模型并行对比竞技场 (Arena)</div>
          <div className="flex gap-2">
            <input
              value={arenaPrompt}
              onChange={(e) => setArenaPrompt(e.target.value)}
              className="flex-1 px-3.5 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
            <button
              type="button"
              disabled={arenaBusy}
              onClick={runArena}
              className="px-5 py-2 rounded-xl bg-indigo-600 text-white text-xs font-semibold hover:bg-indigo-700 cursor-pointer disabled:opacity-50"
            >
              {arenaBusy ? '并发对比中...' : '同时发问对比'}
            </button>
          </div>
          {arenaRes && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {[
                { label: '通道 A (temp=0.7)', data: arenaRes.left },
                { label: '通道 B (temp=0.85)', data: arenaRes.right },
              ].map((side) => (
                <div key={side.label} className="card-muted p-4 space-y-2">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-bold">{side.label} · {side.data.model}</span>
                    <span className="text-emerald-600 dark:text-emerald-400 font-mono">{side.data.meta}</span>
                  </div>
                  <div className="text-xs whitespace-pre-wrap leading-relaxed text-[var(--text-secondary)]">{side.data.text}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Benchmark Tab */}
      {tab === 'benchmark' && (
        <div className="card p-5 space-y-4">
          <div className="text-sm font-semibold">自动化并发性能压测（自动回写模型配方评分）</div>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs items-end">
            <label className="block">
              <span className="text-[var(--text-secondary)]">目标在线模型</span>
              <select
                value={benchModelId}
                onChange={(e) => setBenchModelId(e.target.value)}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              >
                {models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.model_name} ({m.gpu_tier})
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">并发请求数</span>
              <input
                type="number"
                min={1}
                max={32}
                value={benchConc}
                onChange={(e) => setBenchConc(Number(e.target.value))}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              />
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">输入 Prompt Tokens</span>
              <input
                type="number"
                min={64}
                max={16384}
                value={benchTokens}
                onChange={(e) => setBenchTokens(Number(e.target.value))}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              />
            </label>
            <button
              type="button"
              disabled={benchBusy}
              onClick={runBenchmark}
              className="py-2.5 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer disabled:opacity-50"
            >
              {benchBusy ? '压测执行中...' : '开始并发压测'}
            </button>
          </div>

          {benchRes && (
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 pt-2">
              <div className="card-muted p-4 text-center">
                <div className="text-xs text-[var(--text-muted)]">首字延迟 (TTFT)</div>
                <div className="text-2xl font-bold mt-1 text-blue-600 dark:text-blue-400">{benchRes.ttft_ms} ms</div>
              </div>
              <div className="card-muted p-4 text-center">
                <div className="text-xs text-[var(--text-muted)]">聚合总吞吐</div>
                <div className="text-2xl font-bold mt-1 text-emerald-600 dark:text-emerald-400">{benchRes.aggregate_tps} tok/s</div>
              </div>
              <div className="card-muted p-4 text-center">
                <div className="text-xs text-[var(--text-muted)]">单用户速率 / TPOT</div>
                <div className="text-2xl font-bold mt-1">{benchRes.per_user_tps} tok/s</div>
                <div className="text-[11px] text-[var(--text-muted)]">TPOT {benchRes.tpot_ms} ms</div>
              </div>
              <div className="card-muted p-4 text-center">
                <div className="text-xs text-[var(--text-muted)]">压测峰值显存</div>
                <div className="text-2xl font-bold mt-1 text-amber-600 dark:text-amber-400">{benchRes.peak_vram_gb} GB</div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
