"""Core Pydantic domain models for ez-bench."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class HarnessKind(StrEnum):
    OPENCODE = "opencode"
    PI = "pi"
    OMP = "omp"
    CODEX = "codex"
    CLAUDE = "claude"
    CUSTOM = "custom"


class ProfileMode(StrEnum):
    STOCK = "stock"
    USER = "user"


class ExecutionMode(StrEnum):
    HARBOR_OFFLINE = "harbor_offline"
    EZ_CODE_DAEMON = "ez_code_daemon"
    MOCK = "mock"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TrialStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    INFRA_ERROR = "infra_error"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


class FailureCategory(StrEnum):
    NONE = "none"
    INFRA_RATE_LIMIT = "infra_rate_limit"
    INFRA_UPSTREAM = "infra_upstream"
    INFRA_AUTH = "infra_auth"
    INFRA_PROXY = "infra_proxy"
    INFRA_CONTAINER = "infra_container"
    INFRA_VERIFIER = "infra_verifier"
    INFRA_UNKNOWN = "infra_unknown"
    MODEL_TEST_FAIL = "model_test_fail"
    MODEL_EDIT_ERROR = "model_edit_error"
    MODEL_LOOP = "model_loop"
    MODEL_TIMEOUT = "model_timeout"
    MODEL_TOOL_ERROR = "model_tool_error"
    MODEL_RUNTIME_ERROR = "model_runtime_error"

    @property
    def is_infra(self) -> bool:
        return self.value.startswith("infra_")

    @property
    def is_model(self) -> bool:
        return self.value.startswith("model_")


class AdapterSnapshot(BaseModel):
    """Public built-in invocation template. Never store a rendered command here."""

    version: int
    options: list[
        Literal[
            "run",
            "exec",
            "--json",
            "json",
            "stream-json",
            "-p",
            "--standalone",
            "--auto",
            "--format",
            "--archived",
            "--model",
            "--print",
            "--mode",
            "--no-session",
            "--agent-dir",
            "--thinking",
            "--no-extensions",
            "--no-mcp",
            "--no-skills",
            "--no-prompt-templates",
            "--no-context-files",
            "--no-themes",
            "--no-pty",
            "--smol",
            "--slow",
            "--plan",
            "--no-prewalk",
            "--no-judge",
            "--no-spotlight",
            "--offline",
            "--output-format",
            "<isolated>",
            "<target>",
            "<target>#<thinking>",
            "<target>#<variant>",
            "<thinking>",
        ]
    ]
    profile: ProfileMode
    pin_single_model: bool
    proxy: bool
    offline: bool
    has_extra_args: bool


class TargetSpec(BaseModel):
    """A concrete (Harness x Model) evaluation target."""

    id: str
    name: str
    harness: HarnessKind
    model: str
    executable: str = ""
    source: str = "yaml"  # ez_code_static | ez_code_daemon | yaml | cli
    ez_code_provider_id: str | None = None
    profile_dir: str | None = None
    native_config: str | None = None
    env_paths: dict[str, str] = Field(default_factory=dict)
    allow_env: list[str] = Field(default_factory=list)
    base_url: str | None = None
    api_key_env: str | None = None
    thinking_level: str | None = None
    profile_mode: ProfileMode = ProfileMode.STOCK
    pin_single_model: bool = True
    concurrency: int = Field(default=2, ge=1, le=32)
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1000)
    extra_args: list[str] = Field(default_factory=list)
    adapter_snapshot: AdapterSnapshot | None = None
    available_models: list[str] = Field(default_factory=list)
    provider_version: str | None = None
    provider_protocol: str | None = None
    management: str | None = None
    catalog_state: str | None = None
    lifecycle: str | None = None
    default_model: str | None = None
    variants: dict[str, list[str]] = Field(default_factory=dict)
    distribution_verified: bool | None = None
    binary_digest: str | None = None
    config_digest: str | None = None
    linked: bool = False
    source_target_id: str | None = None
    proxy_ready: bool | None = None
    binary_exists: bool = False
    binary_glibc_max: str | None = None
    notes: str = ""

    @field_validator("api_key_env", "allow_env")
    @classmethod
    def validate_env_names(cls, value):
        for name in value if isinstance(value, list) else [value]:
            if name is not None and not re.fullmatch("[a-zA-Z_][a-zA-Z0-9_]*", name):
                raise ValueError("Only environment variable names are allowed")
        return value

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value):
        if value:
            url = urlsplit(value)
            if (
                url.scheme not in ("http", "https")
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise ValueError("An HTTP(S) base URL without credentials or query parameters is required")
        return value


class BenchmarkSpec(BaseModel):
    """Definition of a coding or agentic benchmark in the ez-bench catalog."""

    id: str
    name: str
    family: str
    harbor_dataset: str
    version: str = "latest"
    phase: int = 1
    description: str = ""
    languages: list[str] = Field(default_factory=list)
    default_timeout_sec: int = 600
    total_tasks_estimate: int = 0
    metrics_focus: list[str] = Field(default_factory=list)
    local_builtin: bool = False
    cached: bool = False
    cached_task_count: int = 0


class PresetSpec(BaseModel):
    """Preconfigured execution tier."""

    id: str
    name: str
    description: str
    benchmarks: list[str]
    tasks_per_benchmark: dict[str, int] = Field(default_factory=dict)
    repeats: int = 1
    target_total_tasks: int = 0
    recommended_use: str = ""


class TimeoutPolicy(StrEnum):
    TASK_DEFAULT = "task_default"
    MULTIPLIER = "multiplier"
    HARD_CAP = "hard_cap"


class GuardrailConfig(BaseModel):
    """Safety, budget, rate-limit, and isolation controls."""

    timeout_policy: TimeoutPolicy = TimeoutPolicy.TASK_DEFAULT
    timeout_multiplier: float = Field(default=1.0, gt=0, le=100)
    task_timeout_sec: int = Field(default=600, ge=1, le=86400)

    @model_validator(mode="before")
    @classmethod
    def legacy_seconds(cls, raw):
        if isinstance(raw, dict) and "task_timeout_sec" in raw and "timeout_policy" not in raw:
            return {**raw, "timeout_policy": "hard_cap"}
        return raw

    max_turns: int = Field(default=60, ge=1, le=500)
    max_tokens: int = Field(default=500_000, ge=1_000, le=20_000_000)
    default_concurrency: int = Field(default=2, ge=1, le=32)
    max_infra_retries: int = Field(default=3, ge=0, le=10)
    backoff_base_sec: float = Field(default=5.0, ge=0.1, le=120.0)
    backoff_max_sec: float = Field(default=120.0, ge=1.0, le=900.0)
    block_container_internet: bool = False
    use_metering_proxy: bool = True
    strict_metering: bool = False


class RunCreateRequest(BaseModel):
    """Request to create and launch a benchmark matrix run."""

    name: str = ""
    preview_digest: str | None = None
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    environment_notes: str = Field(default="", max_length=1000)
    target_ids: list[str] = Field(min_length=1)
    preset: str = "sanity"
    benchmarks: list[str] = Field(default_factory=list)
    task_ids: list[str] = Field(default_factory=list)
    model_overrides: dict[str, list[str]] = Field(default_factory=dict)
    thinking_overrides: dict[str, str] = Field(default_factory=dict)
    thinking_levels: dict[str, list[str]] = Field(default_factory=dict)
    source_run_id: str | None = None
    max_tasks_per_benchmark: int | None = Field(default=None, ge=1)
    repeats: int | None = Field(default=None, ge=1, le=10)
    profile_mode: ProfileMode = ProfileMode.STOCK
    thinking_level: str | None = None
    pin_single_model: bool = True
    execution_mode: ExecutionMode = ExecutionMode.HARBOR_OFFLINE
    guardrails: GuardrailConfig = Field(default_factory=GuardrailConfig)
    notes: str = ""


class TrialMetrics(BaseModel):
    """Unified accuracy + harness efficiency telemetry for one trial."""

    passed: bool = False
    reward: float = 0.0
    duration_sec: float = 0.0
    agent_duration_sec: float | None = None
    setup_duration_sec: float | None = None
    verifier_duration_sec: float | None = None
    completed_turns: int = 0
    usage_samples: int = 0
    reasoning_tokens: int = 0
    cache_write_tokens: int = 0
    usage_source: str = "unknown"
    http_auth_error_count: int = 0
    ttft_samples: int = 0
    measured_requests: int = 0
    ttft_ms: float | None = None
    tokens_per_sec: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    prompt_bytes_total: int = 0
    system_prompt_bytes: int = 0  # "harness tax" proxy
    turns: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    edit_calls: int = 0
    edit_errors: int = 0
    http_requests: int = 0
    http_retries: int = 0
    http_429_count: int = 0
    http_5xx_count: int = 0
    request_ttft_ms: list[float] | None = None
    cost_known: bool | None = None
    cost_usd: float = 0.0
    metering_source: str = "harness_json"  # proxy | harness_json | hybrid


class ToolActivity(BaseModel):
    calls: dict[str, int] = Field(default_factory=dict)
    errors: dict[str, int] = Field(default_factory=dict)
    categories: dict[str, int] = Field(default_factory=dict)
    repeated_calls: int = 0
    edit_recoveries: int = 0
    first_tool_sec: float | None = None
    first_edit_sec: float | None = None
    first_error_event: int | None = None
    last_success_event: int | None = None
    signals: list[str] = Field(default_factory=list)


class TrialDiagnostics(BaseModel):
    """Optional evidence, absent from original records created before B1."""

    activity: ToolActivity | None = None
    score: float | None
    agent_termination: str
    verifier_error: Literal["RewardFileNotFoundError"] | None = None
    input_tool: Literal["Web Search"] | None = None
    build_failed: bool
    submission_issue: Literal["compile_error"] | None = None
    first_diagnostic: str = ""
    provider_version: str | None = None
    version_status: Literal["match", "mismatch", "unknown"]
    proxy_complete: bool
    harness_complete: bool
    warning_codes: list[str]
    repeated_tool_name_errors: int | None = None
    delegation_calls: int | None = None
    harness_usage_samples: int | None = None
    proxy_usage_samples: int | None = None


_RETRY_PRESERVE_FIELDS = (
    "id",
    "run_id",
    "target_id",
    "harness",
    "model",
    "benchmark_id",
    "task_id",
    "repeat_index",
    "plan_index",
    "attempt",
    "task_checksum",
    "effective_timeout_sec",
    "dataset_version",
    "network_policy",
    "image_digest",
    "task_timeout_sec",
    "metrics_version",
)


class TrialRecord(BaseModel):
    """Persistent state of a single (target, benchmark, task, repeat) execution."""

    id: str
    run_id: str
    target_id: str
    harness: HarnessKind
    model: str
    benchmark_id: str
    task_id: str
    previous_tokens: int | None = None
    plan_index: int | None = None
    observed_image: str | None = None
    cpu_limit: float | None = None
    memory_limit_bytes: int | None = None
    repeat_index: int = 0
    status: TrialStatus = TrialStatus.PENDING
    failure_category: FailureCategory = FailureCategory.NONE
    failure_reason: str = ""
    attempt: int = 0
    metrics_version: int = 1
    termination_reason: str = "unknown"
    verifier_status: str = "unknown"
    telemetry_status: str = "legacy"
    effective_timeout_sec: float | None = None
    task_checksum: str | None = None
    task_timeout_sec: float | None = None
    dataset_version: str | None = None
    network_policy: str = "unknown"
    image_digest: str | None = None
    diff_status: str = "unknown"
    stage: str = "pending"
    stage_started_at: str | None = None
    harness_version: str | None = None
    last_output: str = ""
    last_tool: str = ""
    warnings: list[str] = Field(default_factory=list)
    metrics: TrialMetrics = Field(default_factory=TrialMetrics)
    trace_path: str | None = None
    diff_excerpt: str = ""
    verifier_output: str = ""
    diagnostics: TrialDiagnostics | None = None
    adapter_snapshot: AdapterSnapshot | None = None
    adapter_status: Literal["match", "changed", "unrecorded"] | None = None
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str = Field(default_factory=utc_now_iso)

    def next_attempt(self) -> TrialRecord:
        """Keep planned inputs and the last attempt number, never its evidence."""
        return TrialRecord(
            **{k: getattr(self, k) for k in _RETRY_PRESERVE_FIELDS}, telemetry_status="unknown"
        )


class RunRecord(BaseModel):
    """Persistent state of a benchmark matrix run."""

    id: str
    name: str
    status: RunStatus = RunStatus.QUEUED
    preset: str
    benchmarks: list[str]
    target_ids: list[str]
    targets_snapshot: list[TargetSpec] = Field(default_factory=list)
    repeats: int = 1
    profile_mode: ProfileMode = ProfileMode.STOCK
    thinking_level: str | None = None
    pin_single_model: bool = True
    execution_mode: ExecutionMode = ExecutionMode.HARBOR_OFFLINE
    guardrails: GuardrailConfig = Field(default_factory=GuardrailConfig)
    notes: str = ""
    total_trials: int = 0
    metrics_version: int = 1
    reanalysis_of: str | None = None
    source_run_id: str | None = None
    diagnostic_of: str | None = None
    tags: list[str] = Field(default_factory=list)
    favorite: bool = False
    baseline: bool = False
    seed: int | None = None
    versions: dict[str, str] | None = None
    environment_notes: str = ""

    def public_record(self) -> dict:
        # Keep private execution inputs usable for resume without exposing free CLI arguments.
        return self.model_dump(mode="json", exclude={"targets_snapshot": {"__all__": {"extra_args"}}})

    @model_validator(mode="before")
    @classmethod
    def legacy_network(cls, raw):
        # v0.1.0 serialized this flag but never enforced it. Preserve the original
        # execution semantics on resume and replay.
        if isinstance(raw, dict) and raw.get("metrics_version", 1) == 1:
            guard = raw.get("guardrails")
            if isinstance(guard, dict) and "timeout_policy" not in guard:
                return {**raw, "guardrails": {**guard, "block_container_internet": False}}
        return raw

    completed_trials: int = 0
    passed_trials: int = 0
    failed_trials: int = 0
    infra_error_trials: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str = Field(default_factory=utc_now_iso)


class CellStats(BaseModel):
    """Aggregated statistics for one (target_id, benchmark_id) matrix cell."""

    target_id: str
    target_name: str
    harness: HarnessKind
    model: str
    benchmark_id: str
    total_trials: int = 0
    evaluated_trials: int = 0  # excludes infra_error for clean model quality
    passed_trials: int = 0
    model_failed_trials: int = 0
    infra_error_trials: int = 0
    pass_rate: float | None = None
    wilson_low: float | None = None
    wilson_high: float | None = None
    planned_repeats: int = 1
    complete_tasks: int = 0
    evaluated_tasks: int = 0
    pass_at_k: float | None = None
    pass_all_k: float | None = None
    consistency: float | None = None
    mean_at_k: float | None = None
    pass_at_1: float | None = None
    task_std: float | None = None
    avg_duration_sec: float | None = None
    p50_duration_sec: float | None = None
    p95_duration_sec: float | None = None
    avg_ttft_ms: float | None = None
    p50_ttft_ms: float | None = None
    p95_ttft_ms: float | None = None
    request_latency: dict[str, float] | None = None
    latency_samples: int = 0
    p10_tokens_per_sec: float | None = None
    p50_tokens_per_sec: float | None = None
    avg_setup_sec: float | None = None
    avg_agent_sec: float | None = None
    avg_verifier_sec: float | None = None
    seconds_per_solved: float | None = None
    failed_tokens: int | None = None
    previous_tokens: int | None = None
    cache_read_ratio: float | None = None
    avg_tokens_per_sec: float | None = None
    avg_total_tokens: float | None = None
    tokens_per_solved: float | None = None
    avg_system_prompt_bytes: float | None = None
    avg_turns: float | None = None
    tool_error_rate: float | None = None
    edit_error_rate: float | None = None
    total_cost_usd: float | None = None
    efficiency_trials: int = 0
    proxy_trials: int = 0
    usage_trials: int = 0
    ttft_trials: int = 0
    throughput_trials: int = 0
    complete_trials: int = 0
    finished_trials: int = 0
    proxy_complete_trials: int | None = None
    harness_complete_trials: int | None = None
    http_requests: int = 0
    measured_requests: int = 0
    ttft_samples: int = 0
    http_429_count: int = 0
    http_5xx_count: int = 0
    http_auth_error_count: int = 0
    http_retries: int = 0
    tool_calls: int = 0
    edit_calls: int = 0
    avg_input_tokens: float | None = None
    avg_output_tokens: float | None = None
    avg_cached_tokens: float | None = None
    avg_cache_write_tokens: float | None = None
    avg_reasoning_tokens: float | None = None
    failure_breakdown: dict[str, int] = Field(default_factory=dict)


class PairwiseComparison(BaseModel):
    """Paired McNemar + Bootstrap 95% CI comparison between two targets on shared tasks."""

    target_a: str
    target_b: str
    benchmark_id: str
    shared_tasks: int
    a_pass_rate: float
    b_pass_rate: float
    delta_pass_rate: float
    delta_ci_low: float | None = None
    delta_ci_high: float | None = None
    both_pass: int | None = None
    a_only_pass: int | None = None
    b_only_pass: int | None = None
    both_fail: int | None = None
    mcnemar_p_value: float | None = None
    significant_005: bool | None = None
    holm_p_value: float | None = None
    improved: list[tuple[str, str]] = Field(default_factory=list)
    regressed: list[tuple[str, str]] = Field(default_factory=list)
    win_rate: float = 0
    regression_rate: float | None = None
    recovery_rate: float | None = None
    repeated: bool = False


class ComparisonMatrix(BaseModel):
    """Full comparison summary returned to the dashboard and HTML exporter."""

    run_id: str
    run_name: str
    preset: str
    status: RunStatus
    cells: list[CellStats] = Field(default_factory=list)
    overall_by_target: list[CellStats] = Field(default_factory=list)
    balanced_pairwise: list[PairwiseComparison] = Field(default_factory=list)
    pairwise: list[PairwiseComparison] = Field(default_factory=list)
    task_matrix: list[dict[str, Any]] = Field(default_factory=list)
    generated_at: str = Field(default_factory=utc_now_iso)
