import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Activity, CheckCircle2, Clock, ExternalLink, KeyRound, Layers, Loader2, Plus, RefreshCw, ShieldCheck, Trash2, Users } from 'lucide-react';
import { apiFetch } from '../api';
import { Modal } from '../components/Modal';
import { AccountHealthHeatmap } from '../components/accounts/AccountHealthHeatmap';
import type { AccountItem, CuBatchItem } from '../types';

interface AccountsPageProps {
  onRefreshGlobal: () => void;
  onToast: (msg: string, tone?: 'ok' | 'err') => void;
}

const POLICIES = [
  { id: 'most_balance', label: '余额最多优先', desc: '优先从剩余 CU 最多的账号调度，最大化单次续航' },
  { id: 'expiring_first', label: '临期订阅优先', desc: '优先消耗即将到期的计算单元，避免浪费' },
  { id: 'balanced', label: '健康负载均衡', desc: '优先使用连续失败次数最少的低风控账号' },
  { id: 'exclude_primary', label: '保护主力高余额号', desc: '自动避开余额最高的主力账号，仅用副号试探抢卡' },
];

export const AccountsPage: React.FC<AccountsPageProps> = ({ onRefreshGlobal, onToast }) => {
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [policy, setPolicy] = useState('most_balance');
  const [recommendedOrder, setRecommendedOrder] = useState<string[]>([]);
  const [viewTab, setViewTab] = useState<'accounts' | 'health'>('accounts');
  const [addOpen, setAddOpen] = useState(false);
  const [addTab, setAddTab] = useState<'oauth' | 'manual'>('oauth');

  // Shared / manual fields
  const [alias, setAlias] = useState('');
  const [email, setEmail] = useState('');
  const [cuBalance, setCuBalance] = useState(0);
  const [unitPrice, setUnitPrice] = useState(0.72);
  const [preferredRegion, setPreferredRegion] = useState('US');
  const [mode, setMode] = useState('CLI多区域');
  const [budgetLimit, setBudgetLimit] = useState(500);
  const [oauthToken, setOauthToken] = useState('');

  // 90-day CU batches modal state
  const [batchModalAcc, setBatchModalAcc] = useState<AccountItem | null>(null);
  const [batchItems, setBatchItems] = useState<CuBatchItem[]>([]);
  const [batchSummary, setBatchSummary] = useState<{ active_total_cu: number; expiring_soon_cu: number }>({
    active_total_cu: 0,
    expiring_soon_cu: 0,
  });
  const [batchCu, setBatchCu] = useState(100);
  const [batchDays, setBatchDays] = useState(90);
  const [batchNote, setBatchNote] = useState('Colab 90天算力包');
  const [batchSyncBal, setBatchSyncBal] = useState(false);

  // Browser OAuth redirect state
  const [oauthBusy, setOauthBusy] = useState(false);
  const [oauthState, setOauthState] = useState('');
  const [oauthUrl, setOauthUrl] = useState('');
  const [oauthStatusText, setOauthStatusText] = useState('');
  const pollRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch<{ accounts: AccountItem[]; selection_policy: string; recommended_order: string[] }>('/api/accounts');
      setAccounts(res.accounts);
      setPolicy(res.selection_policy);
      setRecommendedOrder(res.recommended_order);
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  }, [onToast]);

  useEffect(() => {
    load();
  }, [load]);

  const stopPolling = useCallback(() => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => stopPolling();
  }, [stopPolling]);

  // Listen for instant postMessage from the OAuth callback tab
  useEffect(() => {
    const onMsg = (ev: MessageEvent) => {
      if (ev.data && ev.data.type === 'devil-colab-oauth-done') {
        stopPolling();
        setOauthBusy(false);
        if (ev.data.ok) {
          onToast(ev.data.message || 'Google 账号自动授权成功！');
          setAddOpen(false);
          setOauthState('');
          setOauthUrl('');
          setOauthStatusText('');
          setAlias('');
          setEmail('');
          load();
          onRefreshGlobal();
        } else {
          setOauthStatusText(ev.data.message || '授权失败，请重试');
          onToast(ev.data.message || 'Google 授权未完成', 'err');
        }
      }
    };
    window.addEventListener('message', onMsg);
    return () => window.removeEventListener('message', onMsg);
  }, [load, onRefreshGlobal, onToast, stopPolling]);

  const handleCloseModal = () => {
    stopPolling();
    setOauthBusy(false);
    setOauthState('');
    setOauthUrl('');
    setOauthStatusText('');
    setAddOpen(false);
  };

  const handleStartGoogleOAuth = async () => {
    stopPolling();
    setOauthBusy(true);
    setOauthStatusText('正在向 Google 请求官方授权跳转链接...');
    try {
      const res = await apiFetch<{ state: string; auth_url: string }>('/api/accounts/oauth/start', {
        method: 'POST',
        body: JSON.stringify({
          alias: alias.trim(),
          login_hint: email.trim(),
          cu_unit_price_cny: unitPrice,
          mode,
          preferred_region: preferredRegion,
          budget_limit_cu: budgetLimit,
        }),
      });
      setOauthState(res.state);
      setOauthUrl(res.auth_url);
      setOauthStatusText('已跳转至 Google 账号选择页！请在弹出的页面选择你的 Google 账号并点击「允许」，完成后将自动授权入库...');

      // Open Google's official account chooser in a new tab immediately
      const popup = window.open(res.auth_url, 'devil_colab_google_oauth', 'width=560,height=720');
      if (!popup) {
        setOauthStatusText('浏览器拦截了自动弹窗，请点击下方「手动打开 Google 授权页」按钮完成账号选择：');
      }

      // Poll backend status as reliable fallback even when COOP severs window.opener
      pollRef.current = window.setInterval(async () => {
        try {
          const st = await apiFetch<{ status: string; error: string; account: AccountItem | null }>(
            `/api/accounts/oauth/status/${encodeURIComponent(res.state)}`
          );
          if (st.status === 'completed' && st.account) {
            stopPolling();
            setOauthBusy(false);
            onToast(`授权成功！已自动接入 ${st.account.alias} (${st.account.email}) · 实时余额 ${st.account.cu_balance} CU`);
            setAddOpen(false);
            setOauthState('');
            setOauthUrl('');
            setOauthStatusText('');
            setAlias('');
            setEmail('');
            await load();
            onRefreshGlobal();
          } else if (st.status === 'error') {
            stopPolling();
            setOauthBusy(false);
            setOauthStatusText(st.error || '授权失败，请重试');
            onToast(st.error || 'Google 授权失败', 'err');
          }
        } catch {
          // ignore transient poll error
        }
      }, 1200);
    } catch (err) {
      setOauthBusy(false);
      setOauthStatusText('');
      onToast((err as Error).message, 'err');
    }
  };

  const handlePolicyChange = async (next: string) => {
    try {
      const res = await apiFetch<{ selection_policy: string; recommended_order: string[] }>('/api/accounts/policy', {
        method: 'POST',
        body: JSON.stringify({ policy: next }),
      });
      setPolicy(res.selection_policy);
      setRecommendedOrder(res.recommended_order);
      onToast('已切换智能选号策略');
    } catch (e) {
      onToast((e as Error).message, 'err');
    }
  };

  const handleCreateManual = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await apiFetch('/api/accounts', {
        method: 'POST',
        body: JSON.stringify({
          alias,
          email,
          cu_balance: cuBalance,
          cu_unit_price_cny: unitPrice,
          preferred_region: preferredRegion,
          mode,
          budget_limit_cu: budgetLimit,
          oauth_token: oauthToken,
        }),
      });
      onToast(`已添加账号 ${alias}`);
      handleCloseModal();
      setAlias('');
      setEmail('');
      setOauthToken('');
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleSync = async (id: string, name: string) => {
    try {
      const res = await apiFetch<{ delta: number; live_synced: boolean; account: AccountItem }>(`/api/accounts/${id}/sync-cu`, {
        method: 'POST',
      });
      onToast(
        res.live_synced
          ? `账号 ${name} 已实时同步 Google Colab 余额：${res.account.cu_balance} CU（变动 ${res.delta}）`
          : `账号 ${name} 同步完成（当前 ${res.account.cu_balance} CU）`
      );
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleToggleStatus = async (acc: AccountItem) => {
    const next = acc.status === 'active' ? 'paused' : 'active';
    try {
      await apiFetch(`/api/accounts/${acc.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ status: next }),
      });
      onToast(`账号 ${acc.alias} 已${next === 'active' ? '恢复调度' : '暂停调度'}`);
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleDelete = async (acc: AccountItem) => {
    if (!window.confirm(`确认删除账号「${acc.alias}」？`)) return;
    try {
      await apiFetch(`/api/accounts/${acc.id}`, { method: 'DELETE' });
      onToast(`已删除账号 ${acc.alias}`);
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const openBatchModal = async (acc: AccountItem) => {
    setBatchModalAcc(acc);
    try {
      const res = await apiFetch<{ batches: CuBatchItem[]; active_total_cu: number; expiring_soon_cu: number }>(
        `/api/accounts/${acc.id}/cu-batches`
      );
      setBatchItems(res.batches);
      setBatchSummary({ active_total_cu: res.active_total_cu, expiring_soon_cu: res.expiring_soon_cu });
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleAddBatch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!batchModalAcc) return;
    try {
      const res = await apiFetch<{ batches: CuBatchItem[]; active_total_cu: number; expiring_soon_cu: number }>(
        `/api/accounts/${batchModalAcc.id}/cu-batches`,
        {
          method: 'POST',
          body: JSON.stringify({
            granted_cu: batchCu,
            expires_days: batchDays,
            note: batchNote,
            sync_account_balance: batchSyncBal,
          }),
        }
      );
      setBatchItems(res.batches);
      setBatchSummary({ active_total_cu: res.active_total_cu, expiring_soon_cu: res.expiring_soon_cu });
      onToast(`已为「${batchModalAcc.alias}」登记 ${batchCu} CU 算力批次（有效期 ${batchDays} 天）`);
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  const handleDeleteBatch = async (batchId: string) => {
    if (!batchModalAcc) return;
    try {
      const res = await apiFetch<{ batches: CuBatchItem[]; active_total_cu: number; expiring_soon_cu: number }>(
        `/api/accounts/${batchModalAcc.id}/cu-batches/${batchId}`,
        { method: 'DELETE' }
      );
      setBatchItems(res.batches);
      setBatchSummary({ active_total_cu: res.active_total_cu, expiring_soon_cu: res.expiring_soon_cu });
      onToast('已移除算力批次');
      await load();
      onRefreshGlobal();
    } catch (err) {
      onToast((err as Error).message, 'err');
    }
  };

  return (
    <div className="space-y-5">
      {/* Smart Selection Policy */}
      <div className="card p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Users className="w-4 h-4 text-blue-600" />
            <div>
              <div className="text-sm font-semibold">智能选号策略与算力池管理</div>
              <div className="text-xs text-[var(--text-muted)]">决定多区域抢卡和热迁移续命时的账号优先调度顺序</div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              setAddTab('oauth');
              setAddOpen(true);
            }}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer shadow-xs"
          >
            <Plus className="w-4 h-4" /> 添加 Colab 账号（Google 自动授权）
          </button>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
          {POLICIES.map((p) => {
            const active = policy === p.id;
            return (
              <button
                key={p.id}
                type="button"
                onClick={() => handlePolicyChange(p.id)}
                className={`p-3 rounded-xl border text-left cursor-pointer ${
                  active
                    ? 'border-blue-500 bg-blue-500/8'
                    : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)] hover:border-[var(--border-strong)]'
                }`}
              >
                <div className={`text-xs font-bold ${active ? 'text-blue-600 dark:text-blue-400' : ''}`}>{p.label}</div>
                <div className="text-[11px] text-[var(--text-muted)] mt-1">{p.desc}</div>
              </button>
            );
          })}
        </div>
      </div>

      {/* View Tabs: 账号列表 / 健康度与出卡热力图 */}
      <div className="inline-flex items-center gap-1 p-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-xs">
        <button
          type="button"
          onClick={() => setViewTab('accounts')}
          className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg font-semibold cursor-pointer transition-colors ${
            viewTab === 'accounts'
              ? 'bg-[var(--bg-surface)] text-blue-600 dark:text-blue-400 shadow-xs'
              : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          }`}
        >
          <Users className="w-3.5 h-3.5" /> 账号与批次管理
        </button>
        <button
          type="button"
          onClick={() => setViewTab('health')}
          className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg font-semibold cursor-pointer transition-colors ${
            viewTab === 'health'
              ? 'bg-[var(--bg-surface)] text-emerald-600 dark:text-emerald-400 shadow-xs'
              : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          }`}
        >
          <Activity className="w-3.5 h-3.5" /> 健康度与出卡热力图
        </button>
      </div>

      {viewTab === 'health' ? (
        <AccountHealthHeatmap onToast={onToast} refreshKey={accounts.length} />
      ) : (
        <div tabIndex={0} role="region" aria-label="托管算力账号列表" className="table-wrapper">
        <table>
          <thead>
            <tr>
              <th>调度序</th>
              <th>账号别名 / 邮箱</th>
              <th>剩余 CU</th>
              <th>单价 (CNY)</th>
              <th>亲和区域 / 模式</th>
              <th>预算上限 / 到期</th>
              <th>授权加密状态</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {accounts.length === 0 ? (
              <tr>
                <td colSpan={9} className="text-center py-10 text-sm text-[var(--text-muted)]">
                  当前暂无托管账号，点击右上角「添加 Colab 账号」即可一键跳转 Google 选择账号并自动授权接入。
                </td>
              </tr>
            ) : (
              accounts.map((acc) => {
                const rank = recommendedOrder.indexOf(acc.id);
                return (
                  <tr key={acc.id}>
                    <td>
                      {rank !== -1 ? (
                        <span className="px-2 py-0.5 rounded-full text-xs font-bold bg-blue-500/15 text-blue-600 dark:text-blue-300">
                          #{rank + 1}
                        </span>
                      ) : (
                        <span className="text-xs text-[var(--text-muted)]">跳过</span>
                      )}
                    </td>
                    <td>
                      <div className="font-semibold flex items-center gap-1.5">
                        <span>{acc.alias}</span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-violet-500/10 text-violet-600 dark:text-violet-300">
                          {acc.tier_label}
                        </span>
                      </div>
                      <div className="text-xs text-[var(--text-muted)]">{acc.email}</div>
                    </td>
                    <td className="font-bold text-base">
                      <div>{acc.cu_balance.toFixed(1)}</div>
                      {(acc.expiring_soon_cu ?? 0) > 0 && (
                        <div className="text-[10px] font-semibold text-amber-600 dark:text-amber-400 flex items-center gap-0.5">
                          <Clock className="w-3 h-3" /> 14天临期 {Number(acc.expiring_soon_cu).toFixed(1)}
                        </div>
                      )}
                    </td>
                    <td>¥{acc.cu_unit_price_cny.toFixed(2)}</td>
                    <td>
                      <div className="text-xs font-medium">亲和：{acc.preferred_region}</div>
                      <div className="text-[11px] text-[var(--text-muted)]">{acc.mode}</div>
                    </td>
                    <td>
                      <div className="text-xs">上限 {acc.budget_limit_cu} CU</div>
                      <div className="text-[11px] text-[var(--text-muted)]">
                        到期 {acc.earliest_expires_at ? acc.earliest_expires_at.slice(0, 10) : acc.expires_at || '-'}
                        {acc.earliest_days_left !== null && acc.earliest_days_left !== undefined ? ` (余 ${acc.earliest_days_left}天)` : ''}
                      </div>
                    </td>
                    <td>
                      {acc.has_token ? (
                        <span className="inline-flex items-center gap-1 text-xs text-emerald-600 dark:text-emerald-400 font-medium">
                          <ShieldCheck className="w-3.5 h-3.5" />
                          {acc.token_encrypted ? 'OAuth AES-256' : '明文风险'}
                        </span>
                      ) : (
                        <span className="text-xs text-amber-600 dark:text-amber-400 font-medium">未绑定凭据</span>
                      )}
                    </td>
                    <td>
                      <span
                        className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                          acc.status === 'active'
                            ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                            : 'bg-slate-500/15 text-slate-600 dark:text-slate-300'
                        }`}
                      >
                        {acc.status === 'active' ? '可调度' : '已暂停'}
                      </span>
                    </td>
                    <td>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => handleSync(acc.id, acc.alias)}
                          title="实时同步 Google Colab CU 余额"
                          aria-label={`同步账号 ${acc.alias} CU 余额`}
                          className="p-1.5 rounded-lg border border-[var(--border-subtle)] hover:bg-[var(--bg-surface-2)] cursor-pointer"
                        >
                          <RefreshCw className="w-3.5 h-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => openBatchModal(acc)}
                          title="90 天算力批次与有效期追踪"
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-xs hover:bg-[var(--bg-surface-2)] cursor-pointer"
                        >
                          <Layers className="w-3 h-3" /> 批次{acc.batch_count ? `(${acc.batch_count})` : ''}
                        </button>
                        <button
                          type="button"
                          onClick={() => handleToggleStatus(acc)}
                          className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-xs hover:bg-[var(--bg-surface-2)] cursor-pointer"
                        >
                          {acc.status === 'active' ? '暂停' : '启用'}
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDelete(acc)}
                          title="删除账号"
                          aria-label={`删除账号 ${acc.alias}`}
                          className="p-1.5 rounded-lg border border-[var(--border-subtle)] hover:text-rose-600 cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
        </div>
      )}

      {/* Add Account Modal — Google One-Click OAuth Redirect First! */}
      <Modal open={addOpen} title="添加 Google Colab 算力账号" onClose={handleCloseModal} maxWidth="560px">
        <div className="space-y-4">
          {/* Mode Tabs */}
          <div className="grid grid-cols-2 gap-1.5 p-1 rounded-xl bg-[var(--bg-surface-2)] border border-[var(--border-subtle)] text-xs">
            <button
              type="button"
              onClick={() => setAddTab('oauth')}
              className={`py-2 rounded-lg font-semibold cursor-pointer transition-colors ${
                addTab === 'oauth' ? 'bg-[var(--bg-surface)] text-blue-600 dark:text-blue-400 shadow-xs' : 'text-[var(--text-secondary)]'
              }`}
            >
              Google 一键跳转自动授权（推荐）
            </button>
            <button
              type="button"
              onClick={() => setAddTab('manual')}
              className={`py-2 rounded-lg font-semibold cursor-pointer transition-colors ${
                addTab === 'manual' ? 'bg-[var(--bg-surface)] text-blue-600 dark:text-blue-400 shadow-xs' : 'text-[var(--text-secondary)]'
              }`}
            >
              手动录入信息
            </button>
          </div>

          {addTab === 'oauth' ? (
            <div className="space-y-4 text-xs">
              <div className="card-muted p-3.5 space-y-1.5 leading-relaxed text-[var(--text-secondary)]">
                <div className="font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
                  <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                  免复制授权码 · 全自动回跳入库
                </div>
                <div>
                  点击下方按钮后，将直接跳转到 Google 官方账号选择页；你只需<strong>选择对应谷歌账号并点击「继续 / 允许」</strong>，系统会自动回跳本地回调地址、拉取真实邮箱与 Colab 实时计算单元余额，并使用 AES-256-GCM 本地加密保存。
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="text-[var(--text-secondary)]">账号别名（选填，留空自动编 A1/A2）</span>
                  <input
                    value={alias}
                    onChange={(e) => setAlias(e.target.value)}
                    placeholder="如 主力号 / A1"
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
                <label className="block">
                  <span className="text-[var(--text-secondary)]">指定登录邮箱提示（选填，留空自由选号）</span>
                  <input
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="留空弹出全部已登录谷歌号"
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
              </div>

              <div className="grid grid-cols-3 gap-3">
                <label className="block">
                  <span className="text-[var(--text-secondary)]">默认亲和区域</span>
                  <select
                    value={preferredRegion}
                    onChange={(e) => setPreferredRegion(e.target.value)}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  >
                    {['US', 'SE', 'JP', 'SG', 'DE', 'NL', 'KR', 'GB'].map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="block">
                  <span className="text-[var(--text-secondary)]">CU 单价 (CNY)</span>
                  <input
                    type="number"
                    step="0.01"
                    value={unitPrice}
                    onChange={(e) => setUnitPrice(Number(e.target.value))}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
                <label className="block">
                  <span className="text-[var(--text-secondary)]">预算上限 (CU)</span>
                  <input
                    type="number"
                    value={budgetLimit}
                    onChange={(e) => setBudgetLimit(Number(e.target.value))}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
              </div>

              {oauthStatusText && (
                <div className="p-3 rounded-xl border border-blue-500/30 bg-blue-500/8 text-blue-700 dark:text-blue-300 space-y-2">
                  <div className="flex items-center gap-2 font-medium">
                    {oauthBusy && <Loader2 className="w-4 h-4 animate-spin shrink-0" />}
                    <span>{oauthStatusText}</span>
                  </div>
                  {oauthUrl && (
                    <a
                      href={oauthUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-xs font-semibold underline text-blue-600 dark:text-blue-300"
                    >
                      <ExternalLink className="w-3.5 h-3.5" /> 若浏览器未自动打开，点此手动前往 Google 选择账号
                    </a>
                  )}
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={handleCloseModal}
                  className="px-4 py-2 rounded-xl border border-[var(--border-subtle)] text-xs cursor-pointer"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={handleStartGoogleOAuth}
                  className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 shadow-sm cursor-pointer"
                >
                  <ExternalLink className="w-4 h-4" />
                  {oauthState ? '重新打开 Google 账号选择页' : '前往 Google 选择账号并自动授权'}
                </button>
              </div>
            </div>
          ) : (
            <form onSubmit={handleCreateManual} className="space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="text-[var(--text-secondary)]">账号别名 *</span>
                  <input
                    required
                    value={alias}
                    onChange={(e) => setAlias(e.target.value)}
                    placeholder="如 A1"
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
                <label className="block">
                  <span className="text-[var(--text-secondary)]">Google 邮箱 *</span>
                  <input
                    required
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="yourname@gmail.com"
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
              </div>
              <div className="grid grid-cols-3 gap-3">
                <label className="block">
                  <span className="text-[var(--text-secondary)]">初始计算单元</span>
                  <input
                    type="number"
                    value={cuBalance}
                    onChange={(e) => setCuBalance(Number(e.target.value))}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
                <label className="block">
                  <span className="text-[var(--text-secondary)]">CU 单价 (CNY)</span>
                  <input
                    type="number"
                    step="0.01"
                    value={unitPrice}
                    onChange={(e) => setUnitPrice(Number(e.target.value))}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
                <label className="block">
                  <span className="text-[var(--text-secondary)]">预算上限 (CU)</span>
                  <input
                    type="number"
                    value={budgetLimit}
                    onChange={(e) => setBudgetLimit(Number(e.target.value))}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  />
                </label>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <label className="block">
                  <span className="text-[var(--text-secondary)]">默认亲和区域</span>
                  <select
                    value={preferredRegion}
                    onChange={(e) => setPreferredRegion(e.target.value)}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  >
                    {['US', 'SE', 'JP', 'SG', 'DE', 'NL', 'KR', 'GB'].map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="block">
                  <span className="text-[var(--text-secondary)]">调度通道模式</span>
                  <select
                    value={mode}
                    onChange={(e) => setMode(e.target.value)}
                    className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                  >
                    <option value="CLI多区域">CLI多区域</option>
                    <option value="多区域">多区域</option>
                  </select>
                </label>
              </div>
              <label className="block">
                <span className="text-[var(--text-secondary)] flex items-center gap-1">
                  <KeyRound className="w-3.5 h-3.5" /> OAuth Token JSON / 凭据（可选，AES-256-GCM 加密保存）
                </span>
                <input
                  type="password"
                  value={oauthToken}
                  onChange={(e) => setOauthToken(e.target.value)}
                  placeholder="粘贴已有 OAuth 凭据（留空可稍后授权）"
                  className="mt-1 w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] text-sm"
                />
              </label>
              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={handleCloseModal}
                  className="px-4 py-2 rounded-xl border border-[var(--border-subtle)] text-xs cursor-pointer"
                >
                  取消
                </button>
                <button
                  type="submit"
                  className="px-4 py-2 rounded-xl bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 cursor-pointer"
                >
                  保存账号
                </button>
              </div>
            </form>
          )}
        </div>
      </Modal>

      {/* 90-day Rolling CU Batches Modal */}
      <Modal
        open={Boolean(batchModalAcc)}
        title={`90 天滚动算力批次 · ${batchModalAcc?.alias || ''}`}
        onClose={() => setBatchModalAcc(null)}
        maxWidth="620px"
      >
        <div className="space-y-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 p-3 rounded-xl bg-[var(--bg-surface-2)] border border-[var(--border-subtle)]">
            <span>
              批次登记有效总额：<strong>{batchSummary.active_total_cu.toFixed(1)} CU</strong>
            </span>
            <span className={batchSummary.expiring_soon_cu > 0 ? 'text-amber-600 dark:text-amber-400 font-semibold' : 'text-[var(--text-muted)]'}>
              14 天内临期：{batchSummary.expiring_soon_cu.toFixed(1)} CU（FIFO 优先扣减快过期批次）
            </span>
          </div>

          <form onSubmit={handleAddBatch} className="grid grid-cols-2 sm:grid-cols-4 gap-2 items-end">
            <label className="block">
              <span className="text-[var(--text-secondary)]">新增额度 (CU)</span>
              <input
                type="number"
                step="0.1"
                min={0.1}
                value={batchCu}
                onChange={(e) => setBatchCu(Number(e.target.value))}
                className="mt-1 w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
            <label className="block">
              <span className="text-[var(--text-secondary)]">有效天数</span>
              <input
                type="number"
                min={1}
                max={365}
                value={batchDays}
                onChange={(e) => setBatchDays(Number(e.target.value))}
                className="mt-1 w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
            <label className="block sm:col-span-2">
              <span className="text-[var(--text-secondary)]">批次备注</span>
              <input
                value={batchNote}
                onChange={(e) => setBatchNote(e.target.value)}
                className="mt-1 w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]"
              />
            </label>
            <label className="col-span-2 sm:col-span-3 inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
              <input type="checkbox" checked={batchSyncBal} onChange={(e) => setBatchSyncBal(e.target.checked)} />
              同步累加到账号总余额 (本地记录未联网对账时勾选)
            </label>
            <button type="submit" className="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer">
              + 登记批次
            </button>
          </form>

          <div className="space-y-1.5 max-h-[240px] overflow-y-auto">
            {batchItems.length === 0 ? (
              <div className="py-6 text-center text-[var(--text-muted)]">暂未登记算力批次，可通过上方表单添加每笔充值/赠送的 90 天算力包</div>
            ) : (
              batchItems.map((b) => (
                <div
                  key={b.id}
                  className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] flex items-center justify-between gap-2"
                >
                  <div>
                    <div className="font-semibold flex items-center gap-2">
                      <span>{b.note || '算力批次'}</span>
                      {b.is_expired ? (
                        <span className="px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-600 text-[10px]">已过期</span>
                      ) : b.expiring_soon ? (
                        <span className="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 text-[10px]">
                          余 {b.days_left} 天临期
                        </span>
                      ) : (
                        <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 text-[10px]">
                          余 {b.days_left} 天
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] text-[var(--text-muted)] mt-0.5">
                      剩余 {b.remaining_cu.toFixed(1)} / 初始 {b.granted_cu.toFixed(1)} CU · 到期：{b.expires_at.slice(0, 10)}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleDeleteBatch(b.id)}
                    className="p-1.5 rounded-lg border border-[var(--border-subtle)] hover:text-rose-500 cursor-pointer"
                    title="删除该批次"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))
            )}
          </div>
        </div>
      </Modal>
    </div>
  );
};
