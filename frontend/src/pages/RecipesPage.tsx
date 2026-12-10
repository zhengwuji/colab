import React, { useCallback, useEffect, useState } from 'react';
import { Box, Calculator, CheckCircle2, Cpu, Plus, Rocket, Sparkles } from 'lucide-react';
import { apiFetch } from '../api';
import { Modal } from '../components/Modal';
import type { ModelRecipe, PageKey, RuntimeItem } from '../types';

interface VramEstimate {
  weights_gb: number;
  kv_cache_gb: number;
  overhead_gb: number;
  total_vram_gb: number;
  compatible_gpus: Array<{ gpu_tier: string; label: string; vram_gb: number; fits: boolean; free_vram_gb: number; cohost_possible: boolean }>;
}

interface RecipesPageProps {
  initialRuntimeId?: string;
  onNavigate: (p: PageKey) => void;
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

export const RecipesPage: React.FC<RecipesPageProps> = ({ initialRuntimeId, onNavigate, onRefreshGlobal, onToast }) => {
  const [recipes, setRecipes] = useState<ModelRecipe[]>([]);
  const [runtimes, setRuntimes] = useState<RuntimeItem[]>([]);
  const [cat, setCat] = useState('all');

  // VRAM Planner
  const [paramsB, setParamsB] = useState(32);
  const [quant, setQuant] = useState('FP8');
  const [ctxK, setCtxK] = useState(32);
  const [vramRes, setVramRes] = useState<VramEstimate | null>(null);

  // Deploy Modal
  const [deployRecipe, setDeployRecipe] = useState<ModelRecipe | null>(null);
  const [targetRtId, setTargetRtId] = useState(initialRuntimeId || '');
  const [allowCohost, setAllowCohost] = useState(true);
  const [deploying, setDeploying] = useState(false);

  // Create Recipe Modal
  const [createOpen, setCreateOpen] = useState(false);
  const [rName, setRName] = useState('');
  const [rRepo, setRRepo] = useState('');
  const [rCat, setRCat] = useState('chat');
  const [rVram, setRVram] = useState(16);
  const [rScript, setRScript] = useState('vllm serve Qwen/Qwen2.5-14B-Instruct --port 8000');

  const load = useCallback(async () => {
    try {
      const [recRes, rtRes] = await Promise.all([
        apiFetch<{ recipes: ModelRecipe[] }>('/api/recipes'),
        apiFetch<{ runtimes: RuntimeItem[] }>('/api/runtimes'),
      ]);
      setRecipes(recRes.recipes);
      setRuntimes(rtRes.runtimes);
      if (!targetRtId && rtRes.runtimes.length > 0) {
        setTargetRtId(initialRuntimeId || rtRes.runtimes[0].id);
      }
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [initialRuntimeId, onToast, targetRtId]);

  useEffect(() => {
    load();
  }, [load]);

  const runVramCalc = useCallback(async () => {
    try {
      const res = await apiFetch<VramEstimate>('/api/recipes/vram-calc', {
        method: 'POST',
        body: JSON.stringify({ params_b: paramsB, quantization: quant, context_k: ctxK, batch_size: 1 }),
      });
      setVramRes(res);
    } catch {
      // ignore
    }
  }, [paramsB, quant, ctxK]);

  useEffect(() => {
    runVramCalc();
  }, [runVramCalc]);

  const handleDeploy = async () => {
    if (!deployRecipe || !targetRtId) return onToast('请先选择目标在线显卡', 'err');
    setDeploying(true);
    try {
      const res = await apiFetch<{ model_name: string; cohosted: boolean; new_vram_used_gb: number }>('/api/models/deploy', {
        method: 'POST',
        body: JSON.stringify({ recipe_id: deployRecipe.id, runtime_id: targetRtId, allow_cohost: allowCohost }),
      });
      onToast(`部署成功！${res.model_name}${res.cohosted ? '（已启用一卡混部）' : ''}，当前卡显存占用 ${res.new_vram_used_gb} GB`);
      setDeployRecipe(null);
      await load();
      onRefreshGlobal();
    } catch (e) {
      onToast((e as Error).message, 'err');
    } finally {
      setDeploying(false);
    }
  };

  const handleCreateRecipe = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await apiFetch('/api/recipes', {
        method: 'POST',
        body: JSON.stringify({
          name: rName,
          repo_id: rRepo || rName,
          category: rCat,
          min_vram_gb: rVram,
          startup_script: rScript,
          supports_cohost: true,
        }),
      });
      onToast(`已添加自定义模型配方「${rName}」`);
      setCreateOpen(false);
      setRName('');
      setRRepo('');
      await load();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const filtered = cat === 'all' ? recipes : recipes.filter((r) => r.category === cat);

  return (
    <div className="space-y-5">
      {/* VRAM Fit Planner */}
      <div className="card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Calculator className="w-4 h-4 text-blue-600" />
            <div>
              <div className="text-sm font-semibold">显存适配计算器与一卡混部规划器 (VRAM Fit Planner)</div>
              <div className="text-xs text-[var(--text-muted)]">输入参数量、量化精度与上下文长度，自动评估兼容显卡及剩余 KV Cache 混部空间</div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setCreateOpen(true)}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" /> 新建自定义配方
          </button>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs">
          <label className="block">
            <span className="text-[var(--text-secondary)]">模型参数量 (B)</span>
            <input
              type="number"
              min={1}
              max={600}
              value={paramsB}
              onChange={(e) => setParamsB(Number(e.target.value))}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
          </label>
          <label className="block">
            <span className="text-[var(--text-secondary)]">量化精度</span>
            <select
              value={quant}
              onChange={(e) => setQuant(e.target.value)}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            >
              {['BF16', 'FP16', 'FP8', 'AWQ-INT4', 'GGUF-Q4_K_M', 'QLoRA'].map((q) => (
                <option key={q} value={q}>
                  {q}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="text-[var(--text-secondary)]">上下文长度 (K)</span>
            <input
              type="number"
              min={2}
              max={128}
              value={ctxK}
              onChange={(e) => setCtxK(Number(e.target.value))}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
          </label>
          {vramRes && (
            <div className="card-muted p-3 flex flex-col justify-center">
              <div className="text-[11px] text-[var(--text-muted)]">预估总显存占用</div>
              <div className="text-xl font-bold text-blue-600 dark:text-blue-400">{vramRes.total_vram_gb} GB</div>
              <div className="text-[10px] text-[var(--text-muted)]">
                权重 {vramRes.weights_gb}G + KV {vramRes.kv_cache_gb}G + 冗余 {vramRes.overhead_gb}G
              </div>
            </div>
          )}
        </div>

        {vramRes && (
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
            {vramRes.compatible_gpus.map((g) => (
              <div
                key={g.gpu_tier}
                className={`p-2.5 rounded-xl border text-xs ${
                  g.fits
                    ? 'border-emerald-500/40 bg-emerald-500/8'
                    : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] opacity-60'
                }`}
              >
                <div className="font-bold flex items-center justify-between">
                  <span>{g.label}</span>
                  <span>{g.vram_gb}G</span>
                </div>
                <div className="text-[11px] mt-1">
                  {g.fits ? (
                    <span className="text-emerald-700 dark:text-emerald-300 font-medium">
                      可运行 · 余 {g.free_vram_gb}G {g.cohost_possible ? '· 可混部' : ''}
                    </span>
                  ) : (
                    <span className="text-rose-500">显存不足</span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Category Filter */}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {(
          [
            ['all', '全部配方'],
            ['chat', '对话大模型'],
            ['video', '视频生成'],
            ['image', '生图工作流'],
            ['embedding', '向量混部'],
            ['training', '微调训练'],
          ] as const
        ).map(([k, lbl]) => (
          <button
            key={k}
            type="button"
            onClick={() => setCat(k)}
            className={`px-3 py-1.5 rounded-full font-medium border cursor-pointer ${
              cat === k ? 'border-blue-500 bg-blue-600 text-white' : 'border-[var(--border-subtle)] bg-[var(--bg-surface)]'
            }`}
          >
            {lbl}
          </button>
        ))}
      </div>

      {/* Recipe Cards Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
        {filtered.map((r) => (
          <div key={r.id} className="card p-4 flex flex-col justify-between gap-3">
            <div className="space-y-2">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-bold text-sm truncate" title={r.name}>
                    {r.name}
                  </div>
                  <div className="text-xs text-[var(--text-secondary)] mt-0.5">{r.engine}</div>
                </div>
                <span className="text-[11px] px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-700 dark:text-blue-300 font-semibold shrink-0">
                  {r.quantization}
                </span>
              </div>
              <p className="text-xs text-[var(--text-muted)] m-0 leading-relaxed">{r.description}</p>
              <div className="flex flex-wrap gap-1.5 text-[11px]">
                <span className="px-2 py-0.5 rounded bg-[var(--bg-surface-2)] border border-[var(--border-subtle)]">
                  需显存 ≥ {r.min_vram_gb} GB
                </span>
                <span className="px-2 py-0.5 rounded bg-[var(--bg-surface-2)] border border-[var(--border-subtle)]">
                  推荐 {r.recommended_gpu}
                </span>
                {r.supports_cohost === 1 && (
                  <span className="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-medium inline-flex items-center gap-0.5">
                    <Sparkles className="w-3 h-3" /> 支持一卡混部
                  </span>
                )}
              </div>
            </div>

            <div className="pt-3 border-t border-[var(--border-subtle)] flex items-center justify-between text-xs">
              <div className="text-[var(--text-muted)]">
                {r.benchmark_tps > 0 ? `压测 ${r.benchmark_tps} tok/s` : '未压测'} · 部署 {r.deploy_count} 次
              </div>
              <button
                type="button"
                onClick={() => {
                  setDeployRecipe(r);
                  if (runtimes.length > 0 && !targetRtId) setTargetRtId(runtimes[0].id);
                }}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer"
              >
                <Rocket className="w-3.5 h-3.5" /> 一键部署
              </button>
            </div>
          </div>
        ))}
      </div>

      {/* Deploy Modal */}
      <Modal open={!!deployRecipe} title={`一键部署模型 · ${deployRecipe?.name || ''}`} onClose={() => setDeployRecipe(null)}>
        {deployRecipe && (
          <div className="space-y-4 text-xs">
            <div className="card-muted p-3 space-y-1">
              <div className="font-semibold flex items-center gap-1.5">
                <Box className="w-3.5 h-3.5 text-blue-600" /> 启动剧本预览
              </div>
              <pre className="m-0 font-mono text-[11px] overflow-x-auto text-[var(--text-secondary)]">{deployRecipe.startup_script}</pre>
            </div>

            {runtimes.length === 0 ? (
              <div className="p-4 rounded-xl bg-amber-500/10 text-amber-700 dark:text-amber-300 flex items-center justify-between">
                <span>当前没有在线显卡实例，请先抢一张 GPU。</span>
                <button
                  type="button"
                  onClick={() => {
                    setDeployRecipe(null);
                    onNavigate('race');
                  }}
                  className="px-3 py-1 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer"
                >
                  去抢卡
                </button>
              </div>
            ) : (
              <>
                <label className="block">
                  <span className="text-[var(--text-secondary)] font-semibold">选择目标在线显卡</span>
                  <select
                    value={targetRtId}
                    onChange={(e) => setTargetRtId(e.target.value)}
                    className="mt-1.5 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  >
                    {runtimes.map((rt) => {
                      const free = (rt.vram_total_gb - rt.vram_used_gb).toFixed(1);
                      return (
                        <option key={rt.id} value={rt.id}>
                          {rt.gpu_tier} ({rt.account_alias} · {rt.region_code}) — 剩余显存 {free} GB / 总 {rt.vram_total_gb} GB
                        </option>
                      );
                    })}
                  </select>
                </label>

                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={allowCohost} onChange={(e) => setAllowCohost(e.target.checked)} className="accent-blue-600" />
                  <span>允许一卡多模混部（自动校验剩余显存是否 ≥ {deployRecipe.min_vram_gb} GB）</span>
                </label>

                <div className="flex justify-end gap-2 pt-2">
                  <button type="button" onClick={() => setDeployRecipe(null)} className="px-4 py-2 rounded-xl border border-[var(--border-subtle)] cursor-pointer">
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={deploying}
                    onClick={handleDeploy}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer disabled:opacity-50"
                  >
                    <CheckCircle2 className="w-4 h-4" /> {deploying ? '正在部署...' : '确认部署并接入网关'}
                  </button>
                </div>
              </>
            )}
          </div>
        )}
      </Modal>

      {/* Create Recipe Modal */}
      <Modal open={createOpen} title="新建自定义模型配方" onClose={() => setCreateOpen(false)}>
        <form onSubmit={handleCreateRecipe} className="space-y-3 text-xs">
          <label className="block">
            <span className="text-[var(--text-secondary)]">配方名称 *</span>
            <input
              required
              value={rName}
              onChange={(e) => setRName(e.target.value)}
              placeholder="如 Qwen/Qwen2.5-14B-Instruct"
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
            />
          </label>
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="text-[var(--text-secondary)]">分类</span>
              <select
                value={rCat}
                onChange={(e) => setRCat(e.target.value)}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              >
                <option value="chat">对话大模型</option>
                <option value="video">视频生成</option>
                <option value="image">生图工作流</option>
                <option value="embedding">向量混部</option>
              </select>
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">最低显存 (GB)</span>
              <input
                type="number"
                value={rVram}
                onChange={(e) => setRVram(Number(e.target.value))}
                className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
              />
            </label>
          </div>
          <label className="block">
            <span className="text-[var(--text-secondary)]">启动命令剧本</span>
            <textarea
              rows={3}
              value={rScript}
              onChange={(e) => setRScript(e.target.value)}
              className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] font-mono text-xs"
            />
          </label>
          <div className="flex justify-end gap-2">
            <button type="button" onClick={() => setCreateOpen(false)} className="px-4 py-2 rounded-xl border border-[var(--border-subtle)] cursor-pointer">
              取消
            </button>
            <button type="submit" className="px-4 py-2 rounded-xl bg-blue-600 text-white font-semibold hover:bg-blue-700 cursor-pointer">
              <Cpu className="w-3.5 h-3.5 inline mr-1" /> 保存配方
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};
