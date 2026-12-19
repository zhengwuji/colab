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

/** 多端口转发列表项 */
export interface PortForwardItem {
  runtime_id: string;
  local_port: number;
  remote_port: number;
  local_url: string;
  mode?: string;
  websocket_ready?: boolean;
  ws_ready?: boolean;
}

/** 常用端口探活结果 */
export interface PortProbeItem {
  port: number;
  service?: string;
  reachable?: boolean;
  status_code?: number | null;
  latency_ms?: number | null;
  detail?: string;
}

/** 链路体检单跳结果（兼容 hop / step / name 字段） */
export interface DiagnoseHopItem {
  name?: string;
  hop?: string;
  step?: string;
  ok?: boolean;
  reachable?: boolean;
  latency_ms?: number | null;
  detail?: string;
  port?: number;
  service?: string;
  status_code?: number | null;
}

/** 环境快照条目 */
export interface EnvSnapshotItem {
  id: string;
  name?: string;
  runtime_id?: string;
  source_runtime_id?: string;
  snapshot_type?: string;
  kind?: string;
  mode?: string;
  size_bytes?: number;
  file_count?: number;
  created_at?: string;
  updated_at?: string;
  account_alias?: string;
  gpu_tier?: string;
  runtime_label?: string;
  source_label?: string;
  include_paths?: string[] | string;
}

/** Notebook 参数预设 */
export interface NotebookPresetItem {
  id: string;
  notebook_id?: string;
  name: string;
  description?: string;
  params?: unknown;
  created_at?: string;
  updated_at?: string;
}

export type NotebookQueueStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'partial'
  | 'failed'
  | 'stopped'
  | 'skipped';

/** 串行队列步骤执行结果 */
export interface NotebookQueueStepResult {
  index?: number;
  notebook_id?: string;
  name?: string;
  preset_id?: string | null;
  status?: NotebookQueueStatus | string;
  error?: string;
  started_at?: string;
  finished_at?: string;
  elapsed_sec?: number;
  run_id?: string;
  run_status?: string;
  preset_applied?: boolean;
  preset_changed_count?: number;
  missing_params?: string[];
  output_zip?: {
    packed?: boolean;
    filename?: string;
    file_count?: number;
    size_bytes?: number;
    local_path?: string;
    download_url?: string;
  };
  output_zip_error?: string;
  notification?: unknown;
  notification_error?: string;
}

export interface NotebookQueueDraftItem {
  notebook_id: string;
  preset_id?: string;
  name?: string;
}

/** 串行队列任务 */
export interface NotebookQueueJob {
  id: string;
  runtime_id?: string;
  status?: NotebookQueueStatus | string;
  items?: NotebookQueueDraftItem[];
  results?: NotebookQueueStepResult[];
  current_index?: number;
  auto_zip_outputs?: boolean;
  notify_on_step?: boolean;
  error?: string;
  created_at?: string;
  started_at?: string;
  finished_at?: string;
  updated_at?: string;
}

/** 账号健康度行 */
export interface AccountHealthRow {
  id?: string;
  account_id?: string;
  alias?: string;
  account_alias?: string;
  email?: string;
  status?: string;
  health_score?: number;
  risk_level?: string;
  rate_limit_count_24h?: number;
  fail_count_24h?: number;
  consecutive_failures?: number;
  cooldown_remaining_sec?: number;
  cooldown_until?: string;
  oauth_days_remaining?: number | null;
  cu_balance?: number;
  active_runtime_count?: number;
  earliest_batch_expiry_days?: number | null;
  suggestions?: string[] | string;
}

/** 出卡热力图单元格 */
export interface AccountHeatmapCell {
  hour?: number;
  hour_utc?: number;
  region?: string;
  region_code?: string;
  region_name?: string;
  attempts?: number;
  hits?: number;
  hit_rate?: number;
  hit_rate_pct?: number;
  gpu_tier?: string;
}

export interface AccountHealthHeatmapData {
  generated_at?: string;
  accounts?: AccountHealthRow[] | Record<string, AccountHealthRow>;
  heatmap?: {
    hours?: number[];
    hours_utc?: number[];
    regions?: Array<string | {
      code?: string;
      region?: string;
      region_code?: string;
      name?: string;
      region_name?: string;
    }>;
    region_codes?: string[];
    region_names?: Record<string, string>;
    matrix?: number[][];
    heatmap?: number[][];
    hit_rate_matrix?: number[][];
    attempts_matrix?: number[][];
    sample_matrix?: number[][];
    hits_matrix?: number[][];
    cells?: AccountHeatmapCell[];
    total_attempts?: number;
    total_hits?: number;
    overall_hit_rate?: number;
    top5?: AccountHeatmapCell[];
    recommendations?: AccountHeatmapCell[];
  };
  top_slots?: AccountHeatmapCell[];
  summary?: Record<string, unknown>;
  global?: Record<string, unknown>;
  risk_counts?: Record<string, number>;
}
