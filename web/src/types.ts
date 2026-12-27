export type HarnessKind =
  "opencode" | "pi" | "omp" | "codex" | "claude" | "custom";
export type ProfileMode = "stock" | "user";
export type ExecutionMode = "harbor_offline" | "ez_code_daemon" | "mock";
export type RunStatus =
  "queued" | "running" | "paused" | "completed" | "failed" | "cancelled";
export type TrialStatus =
  | "pending"
  | "running"
  | "passed"
  | "failed"
  | "infra_error"
  | "cancelled"
  | "skipped";

export interface HealthInfo {
  ok: boolean;
  version: string;
  data_dir: string;
  docker_available: boolean;
  corporate_network: {
    ca_bundle_detected: boolean;
    proxy_keys_present: string[];
    ca_env_keys_present: string[];
  };
}

export interface TargetSpec {
  id: string;
  name: string;
  harness: HarnessKind;
  model: string;
  executable: string;
  source: string;
  ez_code_provider_id?: string | null;
  base_url?: string | null;
  api_key_env?: string | null;
  thinking_level?: string | null;
  profile_mode: ProfileMode;
  pin_single_model: boolean;
  concurrency: number;
  rpm_limit?: number | null;
  tpm_limit?: number | null;
  available_models: string[];
  binary_exists: boolean;
  binary_glibc_max?: string | null;
  notes: string;
}

export interface TargetsResponse {
  targets: TargetSpec[];
  ez_code_instance_root: string | null;
  ez_code_daemon: {
    connected: boolean;
    transport: "disabled" | "standalone" | "http" | "unix" | "static";
    checked_at: string;
    last_connected: string | null;
    features: string[];
    provider_count: number;
    error: string | null;
  };
  targets_yaml: string;
}

export interface BenchmarkSpec {
  id: string;
  name: string;
  family: string;
  harbor_dataset: string;
  version: string;
  phase: number;
  description: string;
  languages: string[];
  default_timeout_sec: number;
  total_tasks_estimate: number;
  metrics_focus: string[];
  local_builtin: boolean;
  cached: boolean;
  cached_task_count: number;
}

export interface PresetSpec {
  id: string;
  name: string;
  description: string;
  benchmarks: string[];
  tasks_per_benchmark: Record<string, number>;
  repeats: number;
  target_total_tasks: number;
  recommended_use: string;
}

export interface GuardrailConfig {
  timeout_policy: "task_default" | "multiplier" | "hard_cap";
  timeout_multiplier: number;
  strict_metering: boolean;
  task_timeout_sec: number;
  max_turns: number;
  max_tokens: number;
  default_concurrency: number;
  max_infra_retries: number;
  backoff_base_sec: number;
  backoff_max_sec: number;
  block_container_internet: boolean;
  use_metering_proxy: boolean;
}

export interface RunRecipe {
  source_run_id?: string | null;
  name: string;
  target_ids: string[];
  model_overrides: Record<string, string[]>;
  thinking_levels: Record<string, string[]>;
  thinking_overrides: Record<string, string>;
  thinking_level: string | null;
  guardrails: GuardrailConfig;
  seed: number;
  profile_mode: string;
  pin_single_model: boolean;
  preset: string;
  benchmarks: string[];
  max_tasks_per_benchmark: number | null;
  task_ids: string[];
  repeats: number | null;
  environment_notes: string;
  execution_mode: ExecutionMode;
}

export interface RunRecord {
  favorite?: boolean;
  tags?: string[];
  baseline?: boolean;
  source_run_id?: string | null;
  metrics_version: number;
  reanalysis_of: string | null;
  diagnostic_of?: string | null;
  id: string;
  name: string;
  status: RunStatus;
  preset: string;
  benchmarks: string[];
  target_ids: string[];
  targets_snapshot: TargetSpec[];
  repeats: number;
  profile_mode: ProfileMode;
  thinking_level: string | null;
  pin_single_model: boolean;
  execution_mode: ExecutionMode;
  guardrails: GuardrailConfig;
  notes: string;
  total_trials: number;
  completed_trials: number;
  passed_trials: number;
  failed_trials: number;
  infra_error_trials: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface TrialMetrics {
  measured_requests: number;
  ttft_samples: number;
  usage_samples: number;
  usage_source: string;
  agent_duration_sec: number | null;
  verifier_duration_sec: number | null;
  setup_duration_sec: number | null;
  reasoning_tokens: number;
  cache_write_tokens: number;
  completed_turns: number;
  http_auth_error_count: number;
  passed: boolean;
  reward: number;
  duration_sec: number;
  ttft_ms: number | null;
  tokens_per_sec: number | null;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  total_tokens: number;
  prompt_bytes_total: number;
  system_prompt_bytes: number;
  turns: number;
  tool_calls: number;
  tool_errors: number;
  edit_calls: number;
  edit_errors: number;
  http_requests: number;
  http_retries: number;
  http_429_count: number;
  http_5xx_count: number;
  cost_usd: number;
  metering_source: string;
}

export interface AdapterSnapshot {
  version: number;
  options: string[];
  profile: ProfileMode;
  pin_single_model: boolean;
  proxy: boolean;
  offline: boolean;
  has_extra_args: boolean;
}

export interface ToolActivity {
  calls: Record<string, number>;
  errors: Record<string, number>;
  categories: Record<string, number>;
  repeated_calls: number;
  edit_recoveries: number;
  first_tool_sec: number | null;
  first_edit_sec: number | null;
  first_error_event: number | null;
  last_success_event: number | null;
  signals: string[];
}

export interface TrialRecord {
  previous_tokens?: number | null;
  adapter_snapshot: AdapterSnapshot | null;
  adapter_status: "match" | "changed" | "unrecorded" | null;
  diagnostics: {
    score: number | null;
    agent_termination: string;
    verifier_error: string | null;
    input_tool: string | null;
    build_failed: boolean;
    submission_issue: string | null;
    first_diagnostic: string;
    provider_version: string | null;
    version_status: "match" | "mismatch" | "unknown";
    proxy_complete: boolean;
    harness_complete: boolean;
    warning_codes: string[];
    activity?: ToolActivity | null;
    repeated_tool_name_errors: number | null;
    delegation_calls: number | null;
    harness_usage_samples: number | null;
    proxy_usage_samples: number | null;
  } | null;
  metrics_version: number;
  task_timeout_sec: number | null;
  effective_timeout_sec: number | null;
  stage: string;
  stage_started_at: string | null;
  termination_reason: string;
  telemetry_status: string;
  verifier_status: string;
  diff_status: string;
  network_policy: string;
  task_checksum: string | null;
  image_digest: string | null;
  harness_version: string | null;
  dataset_version: string | null;
  last_output: string;
  last_tool: string;
  warnings: string[];
  id: string;
  run_id: string;
  target_id: string;
  harness: HarnessKind;
  model: string;
  benchmark_id: string;
  task_id: string;
  repeat_index: number;
  status: TrialStatus;
  failure_category: string;
  failure_reason: string;
  attempt: number;
  metrics: TrialMetrics;
  diff_excerpt: string;
  verifier_output: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface CellStats {
  target_id: string;
  target_name: string;
  harness: HarnessKind;
  model: string;
  benchmark_id: string;
  total_trials: number;
  evaluated_trials: number;
  passed_trials: number;
  model_failed_trials: number;
  infra_error_trials: number;
  pass_rate: number | null;
  wilson_low: number | null;
  wilson_high: number | null;
  mean_at_k: number | null;
  planned_repeats: number;
  complete_tasks: number;
  evaluated_tasks: number;
  pass_at_k: number | null;
  pass_all_k: number | null;
  consistency: number | null;
  pass_at_1: number | null;
  task_std: number | null;
  avg_duration_sec: number | null;
  p50_duration_sec: number | null;
  p95_duration_sec: number | null;
  request_latency: Record<string, number> | null;
  latency_samples: number;
  p10_tokens_per_sec: number | null;
  p50_tokens_per_sec: number | null;
  avg_setup_sec: number | null;
  avg_agent_sec: number | null;
  avg_verifier_sec: number | null;
  seconds_per_solved: number | null;
  failed_tokens: number | null;
  previous_tokens: number | null;
  cache_read_ratio: number | null;
  avg_ttft_ms: number | null;
  p50_ttft_ms: number | null;
  p95_ttft_ms: number | null;
  avg_tokens_per_sec: number | null;
  avg_total_tokens: number | null;
  tokens_per_solved: number | null;
  avg_system_prompt_bytes: number | null;
  avg_turns: number | null;
  tool_error_rate: number | null;
  edit_error_rate: number | null;
  total_cost_usd: number | null;
  efficiency_trials: number;
  proxy_trials: number;
  usage_trials: number;
  ttft_trials: number;
  throughput_trials: number;
  complete_trials: number;
  finished_trials: number;
  proxy_complete_trials: number | null;
  harness_complete_trials: number | null;
  http_requests: number;
  measured_requests: number;
  ttft_samples: number;
  http_429_count: number;
  http_5xx_count: number;
  http_auth_error_count: number;
  http_retries: number;
  tool_calls: number;
  edit_calls: number;
  avg_input_tokens: number | null;
  avg_output_tokens: number | null;
  avg_cached_tokens: number | null;
  avg_cache_write_tokens: number | null;
  avg_reasoning_tokens: number | null;
  failure_breakdown: Record<string, number>;
}

export interface PairwiseComparison {
  target_a: string;
  target_b: string;
  benchmark_id: string;
  shared_tasks: number;
  a_pass_rate: number;
  b_pass_rate: number;
  delta_pass_rate: number;
  delta_ci_low: number | null;
  delta_ci_high: number | null;
  both_pass: number | null;
  a_only_pass: number | null;
  b_only_pass: number | null;
  both_fail: number | null;
  mcnemar_p_value: number | null;
  holm_p_value: number | null;
  improved: [string, string][];
  regressed: [string, string][];
  win_rate: number;
  significant_005: boolean | null;
  repeated: boolean;
}

export interface TaskCompareEntry {
  trial: TrialRecord;
  events: Record<string, unknown>[];
}

export interface TaskCompareResponse {
  run_id: string;
  benchmark_id: string;
  task_id: string;
  entries: TaskCompareEntry[];
}

export interface TaskMatrixRow {
  benchmark_id: string;
  task_id: string;
  targets: Record<
    string,
    {
      passed: number;
      total: number;
      infra_errors: number;
      trial_ids: string[];
      statuses: TrialStatus[];
    }
  >;
}

export interface ComparisonMatrix {
  run_id: string;
  run_name: string;
  preset: string;
  status: RunStatus;
  cells: CellStats[];
  overall_by_target: CellStats[];
  pairwise: PairwiseComparison[];
  balanced_pairwise: PairwiseComparison[];
  task_matrix: TaskMatrixRow[];
  generated_at: string;
  charts?: Chart[];
}

export interface RunEventItem {
  seq: number;
  run_id: string;
  kind: string;
  message: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface TargetSpec {
  adapter_snapshot: AdapterSnapshot | null;
  provider_version: string | null;
  management: string | null;
  catalog_state: string | null;
  linked: boolean;
  default_model: string | null;
  variants: Record<string, string[]>;
  lifecycle: string | null;
  binary_digest: string | null;
  config_digest: string | null;
  source_target_id: string | null;
  proxy_ready: boolean | null;
  distribution_verified: boolean | null;
}

export interface UsageMetrics {
  total?: number;
  turns?: number;
  sessions?: number;
  pricedTurns?: number;
  cost?: number;
  input?: number;
  output?: number;
  reasoning?: number;
  cacheRead?: number;
  cacheWrite?: number;
  performance: Partial<
    Record<
      | "liveTurns"
      | "timedTurns"
      | "avgTtftMs"
      | "p50TtftMs"
      | "avgTtfaMs"
      | "genTokPerSec"
      | "estTokPerSec"
      | "toolDurationMs"
      | "modelDurationMs"
      | "totalDurationMs",
      number
    >
  >;
}

export type UsageGroup = UsageMetrics & {
  key: string;
  label: string;
  providerId?: string;
  modelId?: string;
  launch?: {
    status: string;
    target_id?: string;
    model?: string;
    thinking?: string | null;
  };
  benchmarks?: LatestResult[];
};

export interface Mapping {
  provider_id: string;
  target_id: string;
}

export interface UsageResponse {
  range: { from: string; to: string; tz: string; by: string };
  groups: UsageGroup[];
  buckets: (UsageMetrics & { date: string; groups: UsageGroup[] })[];
  totals: UsageMetrics;
  previous: UsageMetrics;
  coverage: Partial<
    Record<
      | "sessionsTotal"
      | "sessionsIngested"
      | "sessionsOffline"
      | "sessionsUnreadable",
      number
    >
  >;
}
export interface RunPreview {
  preview_digest: string;
  targets: (Pick<
    TargetSpec,
    | "id"
    | "model"
    | "harness"
    | "thinking_level"
    | "name"
    | "concurrency"
    | "proxy_ready"
    | "provider_version"
    | "binary_digest"
    | "config_digest"
    | "adapter_snapshot"
  > & { estimated_duration_sec: number | null })[];
  tasks: {
    benchmark_id: string;
    task_id: string;
    task_timeout_sec: number;
    effective_timeout_sec: number;
    network_policy: string;
    verifier_network_policy: string;
    dataset_version: string;
    task_checksum: string | null;
    image_digest?: string;
  }[];
  repeats: number;
  ready: boolean;
  blockers: string[];
  warnings: string[];
  total_trials: number;
  estimated_duration_sec: number | null;
  agent_budget_sec: number;
  host_slots: number;
  estimated_tokens: number | null;
}
export interface Preflight {
  total: number;
  ready_count: number;
  ready: boolean;
  tasks: {
    benchmark_id: string | null;
    task_id: string | null;
    reasons: string[];
    ready: boolean;
    image?: string;
  }[];
}
export interface TrialTrace extends TaskCompareEntry {
  attempts: number[];
  next_offset: number | null;
}
export interface RunQuery {
  favorite?: boolean;
  baseline?: boolean;
  family?: string;
  tag?: string;
  q?: string;
  status?: RunStatus | "";
  limit?: number;
  offset?: number;
}
export interface Shape {
  kind: "rect" | "line" | "circle" | "text";
  coords: number[];
  size: number;
  color: string;
  content: string;
  title: string;
  anchor: "start" | "middle" | "end";
}
export interface Chart {
  id: string;
  title: string;
  note: string;
  width: number;
  height: number;
  legend: [string, string][];
  items: Shape[];
}
export interface Observation {
  adapter_snapshot: AdapterSnapshot | null;
  run_id: string;
  run_name: string;
  captured_at: string;
  position: number;
  target_id: string;
  target_name: string;
  series: string;
  profile: string;
  pin_single_model: boolean;
  thinking: string | null;
  source: string;
  metrics_version: number;
  reanalysis_of: string | null;
  diagnostic_of?: string | null;
  harness_versions: string[];
  provider_version: string | null;
  binary_digest: string | null;
  config_digest: string | null;
  timeout_policy: string;
  min_timeout_sec: number | null;
  max_timeout_sec: number | null;
  networks: string[];
  datasets: string[];
  repeats: number;
  strict_metering: boolean;
  overall: CellStats;
  common: CellStats | null;
  delta: PairwiseComparison | null;
  reference: string | null;
}
export interface CrossRun {
  run_ids: string[];
  benchmark_id: string;
  common_tasks: number;
  balanced_tasks: number;
  union_tasks: number;
  exclusions: Record<string, number>;
  warnings: string[];
  changes: string[];
  points: Observation[];
  charts: Chart[];
}

export interface LatestResult extends Pick<
  CellStats,
  | "harness"
  | "model"
  | "benchmark_id"
  | "passed_trials"
  | "evaluated_trials"
  | "infra_error_trials"
  | "pass_rate"
  | "wilson_low"
  | "wilson_high"
  | "avg_ttft_ms"
  | "avg_tokens_per_sec"
  | "tokens_per_solved"
  | "avg_duration_sec"
  | "tool_error_rate"
  | "edit_error_rate"
  | "complete_trials"
  | "proxy_complete_trials"
  | "harness_complete_trials"
> {
  run_id: string;
  finished_at: string;
  provider_id: string | null;
  thinking: string | null;
  profile: ProfileMode;
  dataset_version: string | null;
  task_count: number;
  repeats: number;
  pin_single_model: boolean;
  timeout_policy: string;
  strict_metering: boolean;
  provider_version: string | null;
  harness_versions: string[];
  version_status: "match" | "mismatch" | "unknown";
  termination_counts: Record<string, number>;
  warnings: string[];
}
