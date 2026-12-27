"""Harbor in-process trial execution, deterministic mock runner, prefetch cache, and air-gap bundles."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from harbor.models.trial.config import AgentConfig, EnvironmentConfig, TaskConfig, TrialConfig
from harbor.trial.hooks import TrialEvent, TrialHookEvent
from harbor.trial.trial import Trial

from ez_bench.adapters.harness import adapter_snapshot
from ez_bench.adapters.native import binary_digest, prepare_native
from ez_bench.artifacts.bundle import export_offline_bundle as export_offline_bundle
from ez_bench.artifacts.bundle import import_offline_bundle as import_offline_bundle
from ez_bench.artifacts.bundle import prepare_image
from ez_bench.catalog import (
    benchmark_cache_dir,
    discover_cached_tasks,
    get_benchmark,
    invalidate_catalog_cache,
)
from ez_bench.config import BenchPaths, CorporateNetworkConfig
from ez_bench.execution.manifest import observe_container
from ez_bench.execution.offline import docker_context
from ez_bench.execution.persistence import finish_write
from ez_bench.execution.policy import describe_task
from ez_bench.failure_classifier import classify_trial_failure
from ez_bench.models import (
    ExecutionMode,
    FailureCategory,
    GuardrailConfig,
    ProfileMode,
    TargetSpec,
    TrialMetrics,
    TrialRecord,
    TrialStatus,
    utc_now_iso,
)
from ez_bench.proxy import MeteringProxyServer, TrialProxyRoute
from ez_bench.redaction import credential_values, redact_text
from ez_bench.stats import complete_metering
from ez_bench.storage import BenchStore
from ez_bench.telemetry.behavior import activity
from ez_bench.telemetry.diagnostics import diagnose
from ez_bench.telemetry.result import finalize_trial, publish_evidence


def _collect_allow_env_values(target: TargetSpec) -> tuple[dict[str, str], tuple[str, ...]]:
    values: dict[str, str] = {}
    secrets: list[str] = []
    keys = list(target.allow_env)
    if target.api_key_env and target.api_key_env not in keys:
        keys.append(target.api_key_env)
    for k in keys:
        v = os.environ.get(k)
        if v:
            values[k] = v
            if any(tok in k.lower() for tok in ("key", "token", "secret", "pass", "auth")):
                secrets.append(v)
    return values, tuple(secrets)


async def execute_trial(
    *,
    trial: TrialRecord,
    target: TargetSpec,
    task_dir: Path | None,
    paths: BenchPaths,
    store: BenchStore,
    guardrails: GuardrailConfig,
    profile_mode: ProfileMode,
    thinking_level: str | None,
    pin_single_model: bool,
    execution_mode: ExecutionMode,
    proxy: MeteringProxyServer | None = None,
    corp_net: CorporateNetworkConfig | None = None,
) -> TrialRecord:
    """Run a single trial via Harbor offline Docker or mock simulator and persist results."""
    if execution_mode == ExecutionMode.MOCK:
        return await execute_trial_mock(trial=trial, target=target, store=store, guardrails=guardrails)
    if execution_mode == ExecutionMode.HARBOR_OFFLINE:
        return await execute_trial_harbor(
            trial=trial,
            target=target,
            task_dir=task_dir,
            paths=paths,
            store=store,
            guardrails=guardrails,
            profile_mode=profile_mode,
            thinking_level=thinking_level,
            pin_single_model=pin_single_model,
            proxy=proxy,
            corp_net=corp_net,
        )
    trial.status = TrialStatus.INFRA_ERROR
    trial.failure_category = FailureCategory.INFRA_UNKNOWN
    trial.failure_reason = f"Unsupported execution mode: {execution_mode}"
    trial.finished_at = utc_now_iso()
    return store.upsert_trial(trial)


async def _prepare_harbor_inputs(
    *,
    trial: TrialRecord,
    target: TargetSpec,
    task_dir: Path,
    guardrails: GuardrailConfig,
    profile_mode: ProfileMode,
    allow_env_vals: dict[str, str],
    proxy: MeteringProxyServer | None,
):
    task_info = await asyncio.to_thread(
        describe_task, trial.benchmark_id, trial.task_id, task_dir, guardrails
    )
    if trial.task_checksum and trial.task_checksum != task_info["task_checksum"]:
        raise ValueError("과제 내용이 실행 계획과 다릅니다.")
    trial.task_checksum = task_info["task_checksum"]
    trial.dataset_version = task_info["dataset_version"]
    trial.task_timeout_sec = task_info["task_timeout_sec"]
    trial.network_policy = task_info["network_policy"]
    if guardrails.block_container_internet:
        from ez_bench.artifacts.bundle import check_task

        check = await asyncio.to_thread(check_task, task_dir)
        if not check["ready"] or (trial.image_digest and trial.image_digest != check["image_digest"]):
            raise ValueError("폐쇄망 이미지 또는 의존성 변경 · 사전 진단이 필요합니다.")
        trial.image_digest = check["image_digest"]
    trial.effective_timeout_sec = trial.effective_timeout_sec or task_info["effective_timeout_sec"]
    native = await asyncio.to_thread(prepare_native, target, profile_mode, allow_env_vals)
    if target.binary_digest and target.binary_digest != await asyncio.to_thread(binary_digest, target):
        raise ValueError("하네스 바이너리가 변경됐습니다. 새 실행을 구성하세요.")
    if target.config_digest and target.config_digest != native.digest:
        raise ValueError("하네스 설정이 변경됐습니다. 새 실행을 구성하세요.")
    if (guardrails.strict_metering or guardrails.block_container_internet) and (
        not native.upstream or not proxy or not guardrails.use_metering_proxy
    ):
        raise ValueError("엄격 계측에 사용할 수 있는 프록시 경로가 없습니다.")
    return native


def _setup_trial_proxy(
    *,
    trial: TrialRecord,
    target: TargetSpec,
    native: Any,
    guardrails: GuardrailConfig,
    pin_single_model: bool,
    proxy: MeteringProxyServer | None,
    allow_env_vals: dict[str, str],
    extra_secrets: tuple[str, ...],
) -> tuple[str | None, bool, dict[str, str], tuple[str, ...]]:
    if native.api_key:
        extra_secrets = (*extra_secrets, native.api_key)
    opaque = credential_values(native.config)
    if native.auth:
        opaque += credential_values(native.auth[1])
    extra_secrets = tuple(dict.fromkeys((*extra_secrets, *opaque)))
    if not (proxy is not None and guardrails.use_metering_proxy and native.upstream):
        return None, False, allow_env_vals, extra_secrets
    inject_headers: dict[str, str] = {}
    if native.api_key:
        prefix = "Bearer " if native.auth_header == "Authorization" else ""
        inject_headers[native.auth_header] = prefix + native.api_key
        allow_env_vals = {k: v for k, v in allow_env_vals.items() if v != native.api_key}
    proxy.register_trial(
        TrialProxyRoute(
            trial_id=trial.id,
            upstream_base_url=native.upstream,
            inject_headers=inject_headers,
            extra_secrets=extra_secrets,
            model=target.model,
            rpm_limit=target.rpm_limit,
            tpm_limit=target.tpm_limit,
            pin_single_model=pin_single_model,
        )
    )
    proxy_url = proxy.trial_base_url(trial.id, for_docker=True)
    return proxy_url, True, allow_env_vals, (*extra_secrets, proxy_url)


def _apply_post_trial_warnings(
    trial: TrialRecord, summary: dict[str, Any] | None, guardrails: GuardrailConfig
) -> None:
    if summary and summary.get("successful_requests", 0) < trial.metrics.usage_samples:
        trial.telemetry_status = "partial"
        trial.warnings.append("확인된 모델 응답 수보다 프록시 성공 요청 수가 적습니다.")
    if summary and summary.get("model_mismatch"):
        trial.warnings.append("모델 고정 위반 · 다른 모델 요청이 감지됐습니다.")
        trial.telemetry_status = "partial"
    if trial.metrics.measured_requests and not complete_metering(trial):
        if trial.telemetry_status == "complete":
            trial.telemetry_status = "partial"
        if trial.diagnostics and not trial.diagnostics.proxy_complete:
            trial.warnings.append(
                "프록시 계측 일부 누락 · 생성 요청과 TTFT·사용량 표본 또는 속도를 확인하세요."
            )
    if guardrails.strict_metering and not complete_metering(trial):
        trial.warnings.append("엄격 계측 · 효율성 비교에서 제외")
    if trial.metrics.turns >= guardrails.max_turns:
        trial.warnings.append("관측 턴 수가 경고 기준에 도달했습니다.")
    if trial.metrics.total_tokens >= guardrails.max_tokens:
        trial.warnings.append("관측 토큰이 경고 기준에 도달했습니다.")


async def execute_trial_harbor(
    *,
    trial: TrialRecord,
    target: TargetSpec,
    task_dir: Path | None,
    paths: BenchPaths,
    store: BenchStore,
    guardrails: GuardrailConfig,
    profile_mode: ProfileMode,
    thinking_level: str | None,
    pin_single_model: bool,
    proxy: MeteringProxyServer | None = None,
    corp_net: CorporateNetworkConfig | None = None,
) -> TrialRecord:
    """Execute one Harbor Trial in-process using EzBenchOfflineAgent + host metering proxy."""
    t0 = time.perf_counter()
    trial.started_at = utc_now_iso()
    trial.stage = "setup"
    trial.stage_started_at = trial.started_at
    trial.attempt += 1
    trial.status = TrialStatus.RUNNING
    await finish_write(store.upsert_trial, trial)

    if task_dir is None or not await asyncio.to_thread(task_dir.is_dir):
        trial.status = TrialStatus.INFRA_ERROR
        trial.failure_category = FailureCategory.INFRA_CONTAINER
        trial.failure_reason = (
            f"Cached Harbor task directory not found for {trial.benchmark_id}/{trial.task_id}. "
            f"Run `ez-bench prefetch {trial.benchmark_id}` first."
        )
        trial.finished_at = utc_now_iso()
        trial.diagnostics = diagnose(trial, target.provider_version)
        return await finish_write(store.upsert_trial, trial)

    net = corp_net or CorporateNetworkConfig.discover()
    allow_env_vals, extra_secrets = _collect_allow_env_values(target)

    try:
        native = await _prepare_harbor_inputs(
            trial=trial,
            target=target,
            task_dir=task_dir,
            guardrails=guardrails,
            profile_mode=profile_mode,
            allow_env_vals=allow_env_vals,
            proxy=proxy,
        )
    except (OSError, ValueError, TypeError) as exc:
        trial.status = TrialStatus.INFRA_ERROR
        trial.failure_category = FailureCategory.INFRA_CONTAINER
        trial.termination_reason = "configuration_error"
        trial.failure_reason = redact_text(str(exc), extra_secrets)
        trial.finished_at = utc_now_iso()
        trial.diagnostics = diagnose(trial, target.provider_version)
        return await finish_write(store.upsert_trial, trial)

    proxy_url_for_container, proxy_active, allow_env_vals, extra_secrets = _setup_trial_proxy(
        trial=trial,
        target=target,
        native=native,
        guardrails=guardrails,
        pin_single_model=pin_single_model,
        proxy=proxy,
        allow_env_vals=allow_env_vals,
        extra_secrets=extra_secrets,
    )

    trial.adapter_snapshot = adapter_snapshot(
        target,
        profile=profile_mode,
        pinned=pin_single_model,
        thinking=thinking_level or target.thinking_level,
        proxy=proxy_active,
        offline=guardrails.block_container_internet,
    )
    if target.adapter_snapshot is None:
        trial.adapter_status = "unrecorded"
    elif target.adapter_snapshot != trial.adapter_snapshot:
        trial.adapter_status = "changed"
        trial.warnings.append("실행 계획과 현재 어댑터 버전 또는 옵션이 다릅니다.")
    else:
        trial.adapter_status = "match"
    trial.metrics_version = 2
    destination = paths.trials_dir / trial.run_id / trial.id / f"attempt-{trial.attempt}"

    agent_kwargs: dict[str, Any] = {
        "harness": target.harness.value,
        "host_binary_path": target.executable,
        "profile_mode": profile_mode.value,
        "pin_single_model": pin_single_model,
        "thinking_level": thinking_level or target.thinking_level,
        "corp_ca_path": net.ca_bundle_path,
        "user_profile_dir": target.profile_dir,
        "native_config_path": target.native_config,
        "extra_args": target.extra_args,
        "task_timeout_sec": trial.effective_timeout_sec,
    }

    error = ""
    cancelled = False
    result_data: dict[str, Any] = {}
    # Keep Harbor's raw files in a private temporary workspace. Only publish
    # the redacted projection; never serialize secret env values in AgentConfig.
    with tempfile.TemporaryDirectory(prefix="ez-bench-trial-") as tmp:
        trial_name = f"{trial.id}-a{trial.attempt}"
        try:
            async with docker_context(
                task_dir,
                Path(tmp),
                offline=guardrails.block_container_internet,
                url=proxy_url_for_container,
                expected_image=trial.image_digest,
            ) as (run_task, overlay_path, local_url):
                if local_url:
                    extra_secrets = (*extra_secrets, local_url)
                cfg = TrialConfig(
                    task=TaskConfig(path=run_task),
                    trial_name=trial_name,
                    trials_dir=Path(tmp),
                    agent=AgentConfig(
                        import_path="ez_bench.adapters.harbor_agent:EzBenchOfflineAgent",
                        model_name=target.model,
                        override_timeout_sec=trial.effective_timeout_sec,
                        kwargs=agent_kwargs,
                    ),
                    environment=EnvironmentConfig(
                        type="docker", delete=True, extra_docker_compose=[overlay_path]
                    ),
                )
                harbor_trial = await Trial.create(cfg)

                async def record_stage(hook: TrialHookEvent) -> None:
                    # Persist only phase and time. The hook config contains private environment data.
                    if hook.event == TrialEvent.AGENT_START:
                        await observe_container(trial, trial_name)
                    trial.stage = hook.event.value
                    trial.stage_started_at = hook.timestamp.isoformat()
                    await finish_write(
                        store.update_trial_stage, trial.id, trial.stage, trial.stage_started_at
                    )
                    await finish_write(
                        store.append_event,
                        trial.run_id,
                        "trial_stage",
                        f"[{target.name}] {trial.task_id} · {trial.stage}",
                        {"trial_id": trial.id, "stage": trial.stage},
                    )

                for phase in (
                    TrialEvent.ENVIRONMENT_START,
                    TrialEvent.AGENT_START,
                    TrialEvent.AGENT_END,
                    TrialEvent.VERIFICATION_START,
                ):
                    harbor_trial.add_hook(phase, record_stage)
                harbor_trial.agent.target = target
                harbor_trial.agent.native = native
                harbor_trial.agent.allow_env_values = allow_env_vals
                harbor_trial.agent.corp_proxy_env = net.proxy_env if not proxy_active else {}
                harbor_trial.agent.proxy_base_url = local_url
                harbor_trial.agent.use_relay = bool(guardrails.block_container_internet and local_url)
                result = await harbor_trial.run()
                result_data = result.model_dump(mode="json", exclude={"config"})
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            summary = proxy.unregister_trial(trial.id) if proxy and proxy_active else None
        events = await asyncio.to_thread(
            finalize_trial,
            trial,
            Path(tmp) / trial_name,
            result_data,
            duration=round(time.perf_counter() - t0, 2),
            max_turns=guardrails.max_turns,
            proxy=summary,
            error=error,
            secrets=extra_secrets,
            cancelled=cancelled,
            provider_version=target.provider_version,
        )
        _apply_post_trial_warnings(trial, summary, guardrails)
        await finish_write(publish_evidence, destination, trial, result_data, extra_secrets)
        trial.trace_path = await finish_write(
            store.write_trace_events, trial.run_id, trial.id, events, attempt=trial.attempt
        )
        trial.finished_at = utc_now_iso()
        await finish_write(store.upsert_trial, trial)
        if cancelled:
            raise asyncio.CancelledError
        return trial


async def execute_trial_mock(
    *,
    trial: TrialRecord,
    target: TargetSpec,
    store: BenchStore,
    guardrails: GuardrailConfig,
) -> TrialRecord:
    """Fast deterministic simulator for testing UI, scheduler, stats, and retry flows without LLM calls."""
    trial.started_at = utc_now_iso()
    trial.stage = "simulation"
    trial.stage_started_at = trial.started_at
    trial.attempt += 1
    trial.metrics_version = 2
    trial.telemetry_status = "simulated"
    trial.termination_reason = "completed"
    trial.verifier_status = "valid"
    trial.effective_timeout_sec = trial.effective_timeout_sec or guardrails.task_timeout_sec
    trial.status = TrialStatus.RUNNING
    store.upsert_trial(trial)

    await asyncio.sleep(0.05)

    seed = hashlib.sha256(
        f"{target.id}:{trial.benchmark_id}:{trial.task_id}:{trial.repeat_index}:{trial.attempt}".encode()
    ).digest()
    score_roll = seed[0] / 255.0

    # Give harnesses distinct realistic profiles (prompt tax, speed, pass tendency)
    harness_bias = {"opencode": 0.72, "pi": 0.68, "omp": 0.78}.get(target.harness.value, 0.65)
    sys_tax = {"opencode": 18_400, "pi": 4_200, "omp": 11_600}.get(target.harness.value, 9_000)

    # Simulate an occasional recoverable 429 on attempt 1 so retry --infra-only can be demonstrated
    if trial.attempt == 1 and seed[1] < 18:
        metrics = TrialMetrics(
            passed=False,
            reward=0.0,
            duration_sec=1.2,
            http_requests=2,
            http_retries=1,
            http_429_count=1,
            system_prompt_bytes=sys_tax,
            metering_source="hybrid",
        )
        trial.metrics = metrics
        trial.status = TrialStatus.INFRA_ERROR
        trial.failure_category = FailureCategory.INFRA_RATE_LIMIT
        trial.failure_reason = "HTTP 429 Too Many Requests (simulated mock rate limit)"
        trial.finished_at = utc_now_iso()
        trial.trace_path = store.write_trace_events(
            trial.run_id,
            trial.id,
            [{"type": "error", "status": 429, "detail": "Rate limit exceeded (mock)"}],
            attempt=trial.attempt,
        )
        trial.diagnostics = diagnose(trial, target.provider_version)
        return store.upsert_trial(trial)

    passed = score_roll <= harness_bias
    turns = 3 + (seed[2] % 9)
    tool_calls = turns * 2
    edit_calls = 1 + (seed[3] % 4)
    edit_errors = 0 if passed else min(edit_calls, 1 + (seed[4] % 2))
    tool_errors = edit_errors
    in_tok = 6_000 + turns * 1_400 + (sys_tax // 4)
    out_tok = 900 + turns * 280
    ttft = round(220.0 + (seed[5] % 450), 1)
    tps = round(38.0 + (seed[6] % 45), 1)
    dur = round(4.0 + turns * 1.3, 2)

    metrics = TrialMetrics(
        passed=passed,
        reward=1.0 if passed else 0.0,
        duration_sec=dur,
        ttft_ms=ttft,
        tokens_per_sec=tps,
        input_tokens=in_tok - int(in_tok * 0.45),
        output_tokens=out_tok,
        cached_tokens=int(in_tok * 0.45),
        total_tokens=in_tok + out_tok,
        prompt_bytes_total=in_tok * 4,
        system_prompt_bytes=sys_tax,
        turns=turns,
        completed_turns=turns,
        usage_samples=turns,
        usage_source="mock",
        measured_requests=turns,
        ttft_samples=turns,
        tool_calls=tool_calls,
        tool_errors=tool_errors,
        edit_calls=edit_calls,
        edit_errors=edit_errors,
        http_requests=turns,
        metering_source="hybrid",
    )

    cat, reason = classify_trial_failure(
        passed=passed,
        metrics=metrics,
        verifier_output="" if passed else "AssertionError: mock verifier test failed",
        max_turns=guardrails.max_turns,
        verifier_ran=True,
    )
    trial.metrics = metrics
    trial.failure_category = cat
    trial.failure_reason = reason
    trial.status = TrialStatus.PASSED if passed else TrialStatus.FAILED
    trial.verifier_output = "1 passed (mock)" if passed else "1 failed: expected 125 got 100 (mock)"
    trial.diff_excerpt = (
        f"diff --git a/src/solution.py b/src/solution.py\n"
        f"@@ -1,3 +1,5 @@\n"
        f"+# {target.harness.value} ({target.model}) mock patch for {trial.task_id}\n"
    )
    trial.finished_at = utc_now_iso()
    trial.diff_status = "simulated"
    events = []
    for turn in range(1, turns + 1):
        events.append({"type": "turn_start", "turn": turn})
        for call in range((turn - 1) * 2, turn * 2):
            tool = "edit" if call < edit_calls else "read"
            events.append(
                {
                    "type": "tool_result",
                    "turn": turn,
                    "tool": tool,
                    "isError": call < edit_errors,
                    "detail": "Mock edit failed" if call < edit_errors else "Mock tool completed",
                }
            )
        events.append({"type": "turn_end", "turn": turn})
    events.append({"type": "verifier", "passed": passed, "reward": metrics.reward})
    trial.trace_path = store.write_trace_events(trial.run_id, trial.id, events, attempt=trial.attempt)
    trial.diagnostics = diagnose(trial, target.provider_version)
    trial.diagnostics.activity = activity(trial, events, None)
    return store.upsert_trial(trial)


def prefetch_benchmark(
    benchmark_id: str,
    paths: BenchPaths,
    *,
    max_tasks: int | None = None,
    pull_images: bool = False,
) -> dict[str, Any]:
    """Pre-download Harbor dataset task specs (and optionally Docker images) into local cache."""
    spec = get_benchmark(benchmark_id, paths)
    if spec is None:
        raise ValueError(f"Unknown benchmark: {benchmark_id}")

    dest = benchmark_cache_dir(paths, benchmark_id)
    dest.mkdir(parents=True, exist_ok=True)
    proc = None
    tasks = discover_cached_tasks(paths, benchmark_id)
    if not spec.local_builtin and not (pull_images and tasks):
        harbor_bin = shutil.which("harbor") or str(Path(os.sys.executable).parent / "harbor")
        cmd = [harbor_bin, "datasets", "download", spec.harbor_dataset, "--output-dir", str(dest)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        invalidate_catalog_cache()
        tasks = discover_cached_tasks(paths, benchmark_id)
    built = [prepare_image(task) for task in tasks[:max_tasks]] if pull_images else []
    return {
        "benchmark_id": benchmark_id,
        "dataset": spec.harbor_dataset,
        "cache_dir": str(dest),
        "cached_tasks": len(tasks),
        "built_images": len(built),
        "images": built,
        "returncode": proc.returncode if proc else 0,
        "stderr_tail": redact_text(proc.stderr[-600:]) if proc and proc.stderr else "",
    }
