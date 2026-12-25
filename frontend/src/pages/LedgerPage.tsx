import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Download, PiggyBank, ReceiptText } from 'lucide-react';
import { apiFetch } from '../api';

interface LedgerAccountSummary {
  account_alias: string;
  cu_used: number;
  cost_cny: number;
  saved_cny: number;
  minutes: number;
}

interface LedgerPayload {
  summary: {
    total_cu: number;
    total_cost_cny: number;
    commercial_equiv_cny: number;
    total_saved_cny: number;
    savings_pct: number;
    total_tokens: number;
    total_videos: number;
    total_minutes: number;
    cost_per_million_tokens_cny: number;
    cost_per_video_cny: number;
  };
  by_account: LedgerAccountSummary[];
  all_accounts?: LedgerAccountSummary[];
  all_gpu_tiers?: string[];
  entries: Array<{
    id: number;
    utc_date: string;
    utc_hour: number;
    account_alias: string;
    gpu_tier: string;
    cu_used: number;
    duration_minutes: number;
    cost_cny: number;
    commercial_equiv_cny: number;
    tokens_served: number;
    videos_generated: number;
    note: string;
  }>;
}

function buildLedgerQuery(accountAlias: string, gpuTier: string, fmt?: 'csv' | 'json'): string {
  const qs = new URLSearchParams();
  if (fmt) qs.set('fmt', fmt);
  if (accountAlias) qs.set('account_alias', accountAlias);
  if (gpuTier) qs.set('gpu_tier', gpuTier);
  const raw = qs.toString();
  return raw ? `?${raw}` : '';
}

function formatScopeLabel(accountAlias: string, gpuTier: string): string {
  const parts: string[] = [];
  if (accountAlias) parts.push(accountAlias);
  if (gpuTier) parts.push(gpuTier);
  return parts.length > 0 ? parts.join(' · ') : '全部';
}

export const LedgerPage: React.FC<{ onToast: (msg: string, tone?: 'ok' | 'err') => void }> = ({ onToast }) => {
  const [data, setData] = useState<LedgerPayload | null>(null);
  const [accFilter, setAccFilter] = useState('');
  const [gpuFilter, setGpuFilter] = useState('');
  const [appliedFilter, setAppliedFilter] = useState({ account_alias: '', gpu_tier: '' });
  const [loading, setLoading] = useState(false);
  const reqSeqRef = useRef(0);

  const load = useCallback(
    async (targetAcc: string, targetGpu: string) => {
      const seq = ++reqSeqRef.current;
      setLoading(true);
      try {
        const res = await apiFetch<LedgerPayload>(`/api/ledger${buildLedgerQuery(targetAcc, targetGpu)}`);
        if (seq !== reqSeqRef.current) return;
        setData(res);
        setAppliedFilter({ account_alias: targetAcc, gpu_tier: targetGpu });
      } catch (e) {
        if (seq !== reqSeqRef.current) return;
        onToast((e as Error).message, 'err');
      } finally {
        if (seq === reqSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [onToast],
  );

  useEffect(() => {
    load(accFilter, gpuFilter);
  }, [accFilter, gpuFilter, load]);

  if (!data) {
    return <div className="p-8 text-center text-sm text-[var(--text-muted)]">正在加载算力账本审计...</div>;
  }

  const { summary, by_account, entries } = data;
  const accountOptions = data.all_accounts ?? by_account;
  const gpuOptions = data.all_gpu_tiers ?? [];
  const scopeLabel = formatScopeLabel(appliedFilter.account_alias, appliedFilter.gpu_tier);
  const csvHref = `/api/ledger/export${buildLedgerQuery(appliedFilter.account_alias, appliedFilter.gpu_tier, 'csv')}`;
  const jsonHref = `/api/ledger/export${buildLedgerQuery(appliedFilter.account_alias, appliedFilter.gpu_tier, 'json')}`;
  const exportBtnCls = `inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] no-underline text-[var(--text-primary)] ${
    loading ? 'opacity-50 pointer-events-none cursor-not-allowed' : 'hover:border-[var(--border-strong)]'
  }`;

  return (
    <div className="space-y-5">
      {/* Savings & Unit Economics KPIs */}
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
        <div className="card p-4">
          <div className="text-xs text-[var(--text-secondary)]">累计实耗算力 / 实际花费</div>
          <div className="text-2xl font-bold mt-1.5">¥{summary.total_cost_cny.toFixed(2)}</div>
          <div className="text-xs text-[var(--text-muted)] mt-1">
            消耗 {summary.total_cu} CU · 运行 {summary.total_minutes} 分钟
          </div>
        </div>
        <div className="card p-4">
          <div className="text-xs text-[var(--text-secondary)] flex items-center justify-between">
            <span>对比商用 API 累计省钱</span>
            <PiggyBank className="w-4 h-4 text-emerald-500" />
          </div>
          <div className="text-2xl font-bold mt-1.5 text-emerald-600 dark:text-emerald-400">
            省 ¥{summary.total_saved_cny.toFixed(2)} ({summary.savings_pct}%)
          </div>
          <div className="text-xs text-[var(--text-muted)] mt-1">商用等效价约 ¥{summary.commercial_equiv_cny.toFixed(2)}</div>
        </div>
        <div className="card p-4">
          <div className="text-xs text-[var(--text-secondary)]">每百万 Token 真实推理成本</div>
          <div className="text-2xl font-bold mt-1.5 text-blue-600 dark:text-blue-400">¥{summary.cost_per_million_tokens_cny.toFixed(2)}</div>
          <div className="text-xs text-[var(--text-muted)] mt-1">累计吞吐 {(summary.total_tokens / 1_000_000).toFixed(2)}M Tokens</div>
        </div>
        <div className="card p-4">
          <div className="text-xs text-[var(--text-secondary)]">每条视频真实生成成本</div>
          <div className="text-2xl font-bold mt-1.5 text-violet-600 dark:text-violet-400">¥{summary.cost_per_video_cny.toFixed(2)}</div>
          <div className="text-xs text-[var(--text-muted)] mt-1">累计生成 {summary.total_videos} 条 1080p 视频</div>
        </div>
      </div>

      {/* Filter & Export Bar */}
      <div className="card p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <ReceiptText className="w-4 h-4 text-blue-600" />
          <span className="font-semibold">按账号筛选：</span>
          <button
            type="button"
            onClick={() => setAccFilter('')}
            className={`px-2.5 py-1 rounded-lg border cursor-pointer ${
              accFilter === '' ? 'border-blue-500 bg-blue-500/10 text-blue-600 font-semibold' : 'border-[var(--border-subtle)]'
            }`}
          >
            全部
          </button>
          {accountOptions.map((a) => (
            <button
              key={a.account_alias}
              type="button"
              onClick={() => setAccFilter(a.account_alias)}
              className={`px-2.5 py-1 rounded-lg border cursor-pointer ${
                accFilter === a.account_alias ? 'border-blue-500 bg-blue-500/10 text-blue-600 font-semibold' : 'border-[var(--border-subtle)]'
              }`}
            >
              {a.account_alias} ({a.cu_used} CU · ¥{a.cost_cny})
            </button>
          ))}
          {gpuOptions.length > 0 && (
            <>
              <span className="font-semibold ml-2">显卡：</span>
              <button
                type="button"
                onClick={() => setGpuFilter('')}
                className={`px-2.5 py-1 rounded-lg border cursor-pointer ${
                  gpuFilter === '' ? 'border-blue-500 bg-blue-500/10 text-blue-600 font-semibold' : 'border-[var(--border-subtle)]'
                }`}
              >
                全部显卡
              </button>
              {gpuOptions.map((g) => (
                <button
                  key={g}
                  type="button"
                  onClick={() => setGpuFilter(g)}
                  className={`px-2.5 py-1 rounded-lg border cursor-pointer ${
                    gpuFilter === g ? 'border-blue-500 bg-blue-500/10 text-blue-600 font-semibold' : 'border-[var(--border-subtle)]'
                  }`}
                >
                  {g}
                </button>
              ))}
            </>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-[var(--text-muted)]" data-testid="ledger-export-scope">
            {loading ? `切换筛选中（导出保留：${scopeLabel}）` : `导出范围：${scopeLabel}`}
          </span>
          <a
            href={csvHref}
            aria-disabled={loading}
            onClick={(e) => {
              if (loading) e.preventDefault();
            }}
            className={exportBtnCls}
          >
            <Download className="w-3.5 h-3.5" /> 导出 CSV（{scopeLabel}）
          </a>
          <a
            href={jsonHref}
            aria-disabled={loading}
            onClick={(e) => {
              if (loading) e.preventDefault();
            }}
            className={exportBtnCls}
          >
            <Download className="w-3.5 h-3.5" /> 导出 JSON（{scopeLabel}）
          </a>
        </div>
      </div>

      {/* Responsive Audit Table */}
      <div tabIndex={0} role="region" aria-label="UTC算力账本审计明细" className="table-wrapper">
        <table>
          <thead>
            <tr>
              <th>UTC 日期 / 时段</th>
              <th>账号</th>
              <th>显卡档位</th>
              <th>消耗 CU</th>
              <th>计费时长</th>
              <th>实际成本</th>
              <th>商用等效 / 省钱</th>
              <th>产出统计</th>
              <th>备注</th>
            </tr>
          </thead>
          <tbody>
            {entries.length === 0 ? (
              <tr>
                <td colSpan={9} className="text-center py-10 text-sm text-[var(--text-muted)]">
                  暂无算力消费账本记录，启动真实显卡实例后将按 UTC 自然日自动对账记录。
                </td>
              </tr>
            ) : (
              entries.map((e) => {
                const saved = Math.max(0, e.commercial_equiv_cny - e.cost_cny);
                return (
                  <tr key={e.id}>
                    <td className="font-mono text-xs">
                      {e.utc_date} {String(e.utc_hour).padStart(2, '0')}:00Z
                    </td>
                    <td className="font-semibold">{e.account_alias}</td>
                    <td className="text-xs">{e.gpu_tier}</td>
                    <td className="font-bold">{e.cu_used.toFixed(2)}</td>
                    <td className="text-xs text-[var(--text-secondary)]">{e.duration_minutes} 分钟</td>
                    <td className="font-semibold">¥{e.cost_cny.toFixed(2)}</td>
                    <td className="text-xs">
                      <span className="text-[var(--text-muted)]">¥{e.commercial_equiv_cny.toFixed(0)}</span>{' '}
                      <span className="text-emerald-600 dark:text-emerald-400 font-semibold">(-¥{saved.toFixed(1)})</span>
                    </td>
                    <td className="text-xs text-[var(--text-secondary)]">
                      {e.tokens_served > 0 ? `${(e.tokens_served / 1000).toFixed(0)}K tok` : ''}
                      {e.videos_generated > 0 ? `${e.videos_generated} 条视频` : ''}
                    </td>
                    <td className="text-xs text-[var(--text-muted)]">{e.note}</td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};
