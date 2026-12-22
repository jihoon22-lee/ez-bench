export type HarnessKind = "opencode" | "pi" | "omp" | "codex" | "claude" | "custom";
export type ProfileMode = "stock" | "user";
export type ExecutionMode = "harbor_offline" | "ez_code_daemon" | "mock";
export type RunStatus = "queued" | "running" | "paused" | "completed" | "failed" | "cancelled";
export type TrialStatus = "pending" | "running" | "passed" | "failed" | "infra_error" | "cancelled" | "skipped";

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
    url: string | null;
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

export interface RunRecord {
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

export interface TrialRecord {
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
  pass_rate: number;
  wilson_low: number;
  wilson_high: number;
  mean_at_k: number;
  pass_at_1: number;
  task_std: number;
  avg_duration_sec: number;
  p50_duration_sec: number;
  p95_duration_sec: number;
  avg_ttft_ms: number | null;
  p50_ttft_ms: number | null;
  p95_ttft_ms: number | null;
  avg_tokens_per_sec: number | null;
  avg_total_tokens: number;
  tokens_per_solved: number | null;
  avg_system_prompt_bytes: number;
  avg_turns: number;
  tool_error_rate: number;
  edit_error_rate: number;
  total_cost_usd: number;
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
  delta_ci_low: number;
  delta_ci_high: number;
  both_pass: number;
  a_only_pass: number;
  b_only_pass: number;
  both_fail: number;
  mcnemar_p_value: number;
  significant_005: boolean;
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
  task_matrix: TaskMatrixRow[];
  generated_at: string;
}

export interface RunEventItem {
  seq: number;
  run_id: string;
  kind: string;
  message: string;
  payload: Record<string, unknown>;
  created_at: string;
}
