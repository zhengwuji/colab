export type PageKey =
  | 'overview'
  | 'accounts'
  | 'race'
  | 'proxies'
  | 'workbench'
  | 'recipes'
  | 'notebooks'
  | 'drive'
  | 'models'
  | 'gateway'
  | 'ledger'
  | 'settings';

export interface GpuTier {
  id: string;
  label: string;
  vram_gb: number;
  category?: string;
  badge: string;
  cu_per_hour: number;
  cu_per_hour_standard?: number;
  cu_per_hour_high_ram?: number;
  ram_standard?: string;
  ram_high_ram?: string;
  supports_high_ram?: boolean;
  fixed_high_ram?: boolean;
  colab_shape: string;
  description: string;
}

export interface CuBatchItem {
  id: string;
  account_id: string;
  granted_cu: number;
  remaining_cu: number;
  granted_at: string;
  expires_at: string;
  note: string;
  days_left: number;
  is_expired: boolean;
  expiring_soon: boolean;
}

export interface AccountItem {
  id: string;
  alias: string;
  email: string;
  cu_balance: number;
  cu_unit_price_cny: number;
  mode: string;
  preferred_region: string;
  tier_label: string;
  status: string;
  budget_limit_cu: number;
  expires_at: string;
  token_encrypted?: boolean;
  has_token?: boolean;
  consecutive_failures?: number;
  active_runtimes?: Array<{ account_id: string; gpu_tier: string; cu_per_hour: number }>;
  batch_count?: number;
  active_batch_cu?: number;
  expiring_soon_cu?: number;
  earliest_expires_at?: string;
  earliest_days_left?: number | null;
  batches?: CuBatchItem[];
}

export interface DeployedModel {
  id: string;
  recipe_id: string;
  model_name: string;
  category: string;
  engine: string;
  runtime_id: string;
  account_alias: string;
  gpu_tier: string;
  vram_allocated_gb: number;
  status: string;
  endpoint_url: string;
  health: string;
  latency_ms: number;
  tokens_per_sec: number;
  active_concurrency: number;
  total_requests: number;
  total_tokens: number;
  deployed_at: string;
}

export interface RuntimeItem {
  id: string;
  account_id: string;
  account_alias: string;
  gpu_tier: string;
  vram_total_gb: number;
  vram_used_gb: number;
  gpu_util_pct: number;
  region_code: string;
  region_name: string;
  cu_per_hour: number;
  status: string;
  source_label: string;
  keepalive_count: number;
  last_heartbeat_at: string;
  idle_seconds: number;
  auto_shutdown_idle_min: number;
  started_at: string;
  endpoint_url: string;
  is_orphan: number;
  account_cu_balance: number;
  account_ttl_hours: number;
  uptime_hours: number;
  session_remaining_hours: number;
  effective_ttl_hours: number;
  heartbeat_age_sec: number;
  vram_pct: number;
  oom_risk: boolean;
  session_expiring_soon: boolean;
  has_real_proxy?: boolean;
  high_ram?: number;
  live_rate_calibrated?: number;
  local_forward_port?: number;
  remote_forward_port?: number;
  models: DeployedModel[];
}

export interface SecurityCheck {
  id: string;
  title: string;
  status: 'pass' | 'info' | 'warning' | 'danger';
  deduction: number;
  action?: string;
  recommendation: string;
}

export interface SecurityEvent {
  id: number;
  event_type: string;
  severity: string;
  source_ip: string;
  detail: string;
  acknowledged: number;
  created_at: string;
}

export interface SecurityHealth {
  score: number;
  level: string;
  unack_failed_logins: number;
  orphan_count: number;
  checks: SecurityCheck[];
  events: SecurityEvent[];
}

export interface OverviewData {
  app_name: string;
  app_version: string;
  kpis: {
    total_cu: number;
    schedulable_cu: number;
    account_count: number;
    burn_rate_per_hour: number;
    billing_gpu_count: number;
    theoretical_runway_hours: number;
    min_barrel_ttl_hours: number;
    min_barrel_account: string;
    today_cu: number;
    month_cu: number;
    online_gpu_count: number;
    online_model_count: number;
    total_deploys: number;
    vram_used_total_gb: number;
    vram_cap_total_gb: number;
    proxy_count: number;
    notebook_count?: number;
    expiring_soon_cu?: number;
    expiring_accounts_count?: number;
  };
  chart: {
    range: '24h' | '7d' | '30d';
    peak_cu: number;
    series: Array<{
      label: string;
      date?: string;
      cu: number;
      cost_cny: number;
      minutes: number;
      by_account: Record<string, number>;
    }>;
  };
  online_models: DeployedModel[];
  online_runtimes: RuntimeItem[];
  security: SecurityHealth;
  settings: Record<string, string>;
  ai_bridge?: {
    ai_prompt: string;
    mcp_config_json: string;
    llms_txt_url: string;
  };
}

export interface RaceLogItem {
  id?: number;
  task_id?: string;
  ts: string;
  round_num: number;
  level: string;
  event_type: string;
  account_alias: string;
  country_code: string;
  country_name: string;
  message: string;
}

export interface RaceTaskItem {
  id: string;
  title: string;
  status: string;
  gpu_priorities: string[];
  account_ids: string[];
  regions: string[];
  poll_interval_sec: number;
  max_rounds: number;
  current_round: number;
  fallback_mode: string;
  downgrade_after_rounds: number;
  sticky_geo: number;
  jitter_enabled: number;
  winner_account_alias: string;
  winner_gpu: string;
  winner_vram_gb: number;
  winner_region_code: string;
  winner_region_name: string;
  winner_runtime_id: string;
  total_probes: number;
  proxy_failures: number;
  alert_acknowledged?: number;
  min_vram_gb?: number;
  started_at: string;
  finished_at: string | null;
}

export interface RacerPresetItem {
  id: string;
  name: string;
  description: string;
  gpu_priorities: string[];
  min_vram_gb: number;
  account_ids: string[];
  regions: string[];
  poll_interval_sec: number;
  max_rounds: number;
  fallback_mode: 'timeout_downgrade' | 'hold_and_upgrade';
  downgrade_after_rounds: number;
  sticky_geo: boolean;
  jitter_enabled: boolean;
  concurrency: number;
  use_proxy: boolean;
  high_ram: boolean;
  target_win_count: number;
  post_win_notebook_id: string;
}

export interface OpsTemplateItem {
  id: string;
  title: string;
  category: string;
  language: 'bash' | 'python';
  description: string;
  code: string;
}

export interface RegionSummary {
  code: string;
  name: string;
  recommended: boolean;
  total_nodes: number;
  healthy_nodes: number;
  open_circuits: number;
  avg_latency_ms: number;
  avg_health_score: number;
}

export interface ProxyNode {
  id: string;
  subscription_id: string;
  name: string;
  protocol: string;
  country_code: string;
  country_name: string;
  host: string;
  port: number;
  local_port: number;
  health_score: number;
  latency_ms: number;
  status: string;
  circuit_state: string;
  fail_count: number;
  success_count: number;
  last_checked_at: string;
}

export interface ModelRecipe {
  id: string;
  name: string;
  repo_id: string;
  category: string;
  engine: string;
  params_b: number;
  quantization: string;
  min_vram_gb: number;
  recommended_gpu: string;
  default_port: number;
  startup_script: string;
  description: string;
  supports_cohost: number;
  benchmark_tps: number;
  benchmark_ttft_ms: number;
  deploy_count: number;
}

export interface GatewayKey {
  id: string;
  name: string;
  api_key: string;
  rate_limit_rpm: number;
  monthly_quota_tokens: number;
  used_tokens: number;
  enabled: number;
  created_at: string;
}
