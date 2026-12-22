"""Harbor in-process trial execution, deterministic mock runner, prefetch cache, and air-gap bundles."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from harbor.models.trial.config import AgentConfig, EnvironmentConfig, TaskConfig, TrialConfig
from harbor.trial.trial import Trial

from ez_bench.adapters.harness import parse_harness_jsonl
from ez_bench.catalog import (
    benchmark_cache_dir,
    discover_cached_tasks,
    ensure_builtin_sanity_tasks,
    get_benchmark,
)
from ez_bench.config import BenchPaths, CorporateNetworkConfig, resolve_ez_code_daemon_url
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
from ez_bench.redaction import redact_text
from ez_bench.storage import BenchStore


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
    if execution_mode == ExecutionMode.EZ_CODE_DAEMON:
        return await execute_trial_ez_code_daemon(
            trial=trial,
            target=target,
            task_dir=task_dir,
            store=store,
            guardrails=guardrails,
        )
    trial.status = TrialStatus.INFRA_ERROR
    trial.failure_category = FailureCategory.INFRA_UNKNOWN
    trial.failure_reason = f"Unsupported execution mode: {execution_mode}"
    trial.finished_at = utc_now_iso()
    return store.upsert_trial(trial)


async def execute_trial_ez_code_daemon(
    *,
    trial: TrialRecord,
    target: TargetSpec,
    task_dir: Path | None,
    store: BenchStore,
    guardrails: GuardrailConfig,
    daemon_url: str | None = None,
) -> TrialRecord:
    """Optional pass-through execution through a live ez-code Daemon (measures full ez-code stack)."""
    t0 = time.perf_counter()
    trial.started_at = utc_now_iso()
    trial.attempt += 1
    trial.status = TrialStatus.RUNNING
    store.upsert_trial(trial)

    url = resolve_ez_code_daemon_url(daemon_url)
    if not url:
        trial.status = TrialStatus.INFRA_ERROR
        trial.failure_category = FailureCategory.INFRA_PROXY
        trial.failure_reason = "EZ_CODE_DAEMON_URL is not configured for ez_code_daemon mode."
        trial.finished_at = utc_now_iso()
        return store.upsert_trial(trial)

    instruction = ""
    if task_dir and (task_dir / "instruction.md").is_file():
        instruction = (task_dir / "instruction.md").read_text(encoding="utf-8", errors="replace")
    else:
        instruction = f"Solve benchmark task {trial.benchmark_id}/{trial.task_id}."

    provider_id = target.ez_code_provider_id or target.id.removeprefix("ezcode:")
    error_text = ""
    passed = False
    verifier_output = ""
    verifier_ran = False
    input_tok = output_tok = cached_tok = turns = tool_calls = 0

    with tempfile.TemporaryDirectory(prefix=f"ez-bench-daemon-{trial.id}-") as tmp:
        ws_dir = Path(tmp) / "workspace"
        if task_dir and (task_dir / "environment" / "app").is_dir():
            shutil.copytree(task_dir / "environment" / "app", ws_dir)
        else:
            ws_dir.mkdir(parents=True, exist_ok=True)

        try:
            async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
                sess_resp = await client.post(
                    f"{url}/api/sessions",
                    json={
                        "provider": provider_id,
                        "directory": str(ws_dir),
                        "title": f"ez-bench:{trial.id}",
                    },
                )
                if sess_resp.status_code >= 400:
                    raise RuntimeError(f"ez-code POST /api/sessions failed: HTTP {sess_resp.status_code} {sess_resp.text[:200]}")
                sess_data = sess_resp.json()
                sess_key = str(sess_data.get("key") or sess_data.get("id") or "")
                if not sess_key:
                    raise RuntimeError("ez-code /api/sessions did not return a session key")

                prompt_resp = await client.post(
                    f"{url}/api/sessions/{sess_key}/prompt",
                    json={"text": instruction, "model": target.model},
                )
                if prompt_resp.status_code >= 400:
                    raise RuntimeError(f"ez-code prompt failed: HTTP {prompt_resp.status_code} {prompt_resp.text[:200]}")

                deadline = time.monotonic() + guardrails.task_timeout_sec
                while time.monotonic() < deadline:
                    st_resp = await client.get(f"{url}/api/sessions/{sess_key}")
                    if st_resp.status_code != 200:
                        raise RuntimeError(f"ez-code session poll failed: HTTP {st_resp.status_code}")
                    st = st_resp.json()
                    status_str = str(st.get("status") or st.get("state") or "").lower()
                    usage = st.get("usage") if isinstance(st.get("usage"), dict) else {}
                    input_tok = max(input_tok, int(usage.get("input") or usage.get("input_tokens") or 0))
                    output_tok = max(output_tok, int(usage.get("output") or usage.get("output_tokens") or 0))
                    cached_tok = max(cached_tok, int(usage.get("cached") or usage.get("cached_tokens") or 0))
                    turns = max(turns, int(st.get("turns") or 1))
                    tool_calls = max(tool_calls, int(st.get("tool_calls") or 0))
                    if status_str in ("idle", "completed", "done", "error", "failed"):
                        if status_str in ("error", "failed"):
                            error_text = str(st.get("error") or "ez-code session ended with error")
                        break
                    await asyncio.sleep(0.25)
                else:
                    error_text = f"Timeout waiting for ez-code session {sess_key}"

            # Run local python unittest if present in copied workspace
            if not error_text and any(ws_dir.glob("test_*.py")):
                verifier_ran = True
                proc = subprocess.run(
                    ["python3", "-m", "unittest", "discover", "-s", str(ws_dir)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                verifier_output = f"{proc.stdout}\n{proc.stderr}".strip()
                passed = proc.returncode == 0
        except Exception as exc:
            error_text = f"{type(exc).__name__}: {exc}"

    dur = round(time.perf_counter() - t0, 2)
    metrics = TrialMetrics(
        passed=passed,
        reward=1.0 if passed else 0.0,
        duration_sec=dur,
        input_tokens=input_tok,
        output_tokens=output_tok,
        cached_tokens=cached_tok,
        total_tokens=input_tok + output_tok,
        turns=turns,
        tool_calls=tool_calls,
        metering_source="ez_code_daemon",
    )
    cat, reason = classify_trial_failure(
        passed=passed,
        metrics=metrics,
        error_text=error_text,
        verifier_output=verifier_output,
        timed_out="timeout" in error_text.lower(),
        max_turns=guardrails.max_turns,
        verifier_ran=verifier_ran,
    )
    trial.metrics = metrics
    trial.failure_category = cat
    trial.failure_reason = redact_text(reason)
    trial.verifier_output = redact_text(verifier_output)
    trial.status = TrialStatus.PASSED if passed else (TrialStatus.INFRA_ERROR if cat.is_infra else TrialStatus.FAILED)
    trial.finished_at = utc_now_iso()
    return store.upsert_trial(trial)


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
    trial.attempt += 1
    trial.status = TrialStatus.RUNNING
    store.upsert_trial(trial)

    if task_dir is None or not task_dir.is_dir():
        trial.status = TrialStatus.INFRA_ERROR
        trial.failure_category = FailureCategory.INFRA_CONTAINER
        trial.failure_reason = (
            f"Cached Harbor task directory not found for {trial.benchmark_id}/{trial.task_id}. "
            f"Run `ez-bench prefetch {trial.benchmark_id}` first."
        )
        trial.finished_at = utc_now_iso()
        return store.upsert_trial(trial)

    net = corp_net or CorporateNetworkConfig.discover()
    allow_env_vals, extra_secrets = _collect_allow_env_values(target)

    proxy_url_for_container: str | None = None
    proxy_active = False
    if proxy is not None and guardrails.use_metering_proxy and target.base_url:
        inject_headers: dict[str, str] = {}
        if target.api_key_env and target.api_key_env in allow_env_vals:
            inject_headers["Authorization"] = f"Bearer {allow_env_vals[target.api_key_env]}"
        proxy.register_trial(
            TrialProxyRoute(
                trial_id=trial.id,
                upstream_base_url=target.base_url,
                inject_headers=inject_headers,
                extra_secrets=extra_secrets,
            )
        )
        proxy_url_for_container = proxy.trial_base_url(trial.id, for_docker=True)
        proxy_active = True

    run_trials_dir = paths.trials_dir / trial.run_id
    run_trials_dir.mkdir(parents=True, exist_ok=True)

    # Extra docker-compose overlay: allow host.docker.internal on Linux/WSL2 so container reaches metering proxy
    overlay_path = paths.cache_dir / "docker-host-gateway-overlay.yaml"
    if not overlay_path.is_file():
        overlay_path.write_text(
            'services:\n  main:\n    extra_hosts:\n      - "host.docker.internal:host-gateway"\n',
            encoding="utf-8",
        )

    agent_kwargs: dict[str, Any] = {
        "harness": target.harness.value,
        "host_binary_path": target.executable,
        "profile_mode": profile_mode.value,
        "pin_single_model": pin_single_model,
        "thinking_level": thinking_level or target.thinking_level,
        "proxy_base_url": proxy_url_for_container,
        "corp_ca_path": net.ca_bundle_path,
        "corp_proxy_env": net.proxy_env if not proxy_active else {},
        "user_profile_dir": target.profile_dir,
        "native_config_path": target.native_config,
        "allow_env_values": allow_env_vals,
        "extra_args": target.extra_args,
        "task_timeout_sec": guardrails.task_timeout_sec,
    }

    cfg = TrialConfig(
        task=TaskConfig(path=task_dir),
        trial_name=trial.id,
        trials_dir=run_trials_dir,
        agent=AgentConfig(
            import_path="ez_bench.adapters.harbor_agent:EzBenchOfflineAgent",
            model_name=target.model,
            override_timeout_sec=guardrails.task_timeout_sec,
            kwargs=agent_kwargs,
        ),
        environment=EnvironmentConfig(
            type="docker",
            delete=True,
            extra_docker_compose=[overlay_path],
        ),
    )

    error_text = ""
    verifier_output = ""
    verifier_ran = False
    passed = False
    reward = 0.0
    timed_out = False
    ez_meta: dict[str, Any] = {}
    diff_excerpt = ""
    trace_events: list[dict[str, Any]] = []

    try:
        harbor_trial = await Trial.create(cfg)
        result = await harbor_trial.run()

        if result.exception_info is not None:
            error_text = f"{result.exception_info.exception_type}: {result.exception_info.exception_message}"
            if "timeout" in error_text.lower():
                timed_out = True

        if result.verifier_result is not None:
            verifier_ran = True
            rewards = result.verifier_result.rewards or {}
            reward = float(rewards.get("reward", 0.0) if isinstance(rewards, dict) else 0.0)
            passed = reward >= 1.0
            verifier_output = json.dumps(rewards, ensure_ascii=False)

        if result.agent_result is not None:
            if isinstance(result.agent_result.metadata, dict):
                ez_meta = dict(result.agent_result.metadata.get("ez_bench") or {})
            ez_meta.setdefault("input_tokens", result.agent_result.n_input_tokens or 0)
            ez_meta.setdefault("output_tokens", result.agent_result.n_output_tokens or 0)
            ez_meta.setdefault("cached_tokens", result.agent_result.n_cache_tokens or 0)
            ez_meta.setdefault("cost_usd", result.agent_result.cost_usd or 0.0)

        # Load stream log & diff written by EzBenchOfflineAgent
        stream_path = ez_meta.get("stream_path")
        if stream_path and Path(stream_path).is_file():
            raw = Path(stream_path).read_text(encoding="utf-8", errors="replace")
            parsed = parse_harness_jsonl(raw, target.harness)
            trace_events.extend(parsed.events[:400])
            if parsed.error_messages and not error_text:
                error_text = "; ".join(parsed.error_messages[:3])
        diff_path = ez_meta.get("diff_path")
        if diff_path and Path(diff_path).is_file():
            diff_excerpt = Path(diff_path).read_text(encoding="utf-8", errors="replace")[:16_000]
    except TimeoutError as exc:
        timed_out = True
        error_text = f"TimeoutError: {exc}"
    except Exception as exc:
        error_text = f"{type(exc).__name__}: {exc}"
    finally:
        proxy_summary = proxy.unregister_trial(trial.id) if (proxy is not None and proxy_active) else None

    duration = round(time.perf_counter() - t0, 2)

    # Merge proxy metrics + harness JSON metrics (hybrid dual collection)
    p_req = int(proxy_summary["http_requests"]) if proxy_summary else 0
    if proxy_summary and p_req > 0:
        metering_source = "hybrid" if ez_meta else "proxy"
        input_tok = max(int(proxy_summary["input_tokens"]), int(ez_meta.get("input_tokens") or 0))
        output_tok = max(int(proxy_summary["output_tokens"]), int(ez_meta.get("output_tokens") or 0))
        cached_tok = max(int(proxy_summary["cached_tokens"]), int(ez_meta.get("cached_tokens") or 0))
        ttft_ms = proxy_summary["ttft_ms"]
        tps = proxy_summary["tokens_per_sec"]
        sys_bytes = int(proxy_summary["system_prompt_bytes"])
        prompt_bytes = int(proxy_summary["prompt_bytes_total"])
        http_429 = int(proxy_summary["http_429_count"])
        http_5xx = int(proxy_summary["http_5xx_count"])
        http_retries = int(proxy_summary["http_retries"])
        if proxy_summary.get("request_logs"):
            trace_events.append({"type": "proxy_summary", "requests": proxy_summary["request_logs"][:50]})
    else:
        metering_source = "harness_json"
        input_tok = int(ez_meta.get("input_tokens") or 0)
        output_tok = int(ez_meta.get("output_tokens") or 0)
        cached_tok = int(ez_meta.get("cached_tokens") or 0)
        ttft_ms = None
        tps = None
        sys_bytes = 0
        prompt_bytes = 0
        http_429 = 0
        http_5xx = 0
        http_retries = 0

    metrics = TrialMetrics(
        passed=passed,
        reward=reward,
        duration_sec=duration,
        ttft_ms=ttft_ms,
        tokens_per_sec=tps,
        input_tokens=input_tok,
        output_tokens=output_tok,
        cached_tokens=cached_tok,
        total_tokens=input_tok + output_tok,
        prompt_bytes_total=prompt_bytes,
        system_prompt_bytes=sys_bytes,
        turns=int(ez_meta.get("turns") or 0),
        tool_calls=int(ez_meta.get("tool_calls") or 0),
        tool_errors=int(ez_meta.get("tool_errors") or 0),
        edit_calls=int(ez_meta.get("edit_calls") or 0),
        edit_errors=int(ez_meta.get("edit_errors") or 0),
        http_requests=p_req,
        http_retries=http_retries,
        http_429_count=http_429,
        http_5xx_count=http_5xx,
        cost_usd=float(ez_meta.get("cost_usd") or 0.0),
        metering_source=metering_source,
    )

    category, reason = classify_trial_failure(
        passed=passed,
        metrics=metrics,
        error_text=error_text,
        verifier_output=verifier_output,
        timed_out=timed_out,
        max_turns=guardrails.max_turns,
        verifier_ran=verifier_ran,
    )

    trial.metrics = metrics
    trial.failure_category = category
    trial.failure_reason = redact_text(reason, extra_secrets)
    trial.diff_excerpt = redact_text(diff_excerpt, extra_secrets)
    trial.verifier_output = redact_text(verifier_output, extra_secrets)
    trial.finished_at = utc_now_iso()

    if passed:
        trial.status = TrialStatus.PASSED
    elif category.is_infra:
        trial.status = TrialStatus.INFRA_ERROR
    else:
        trial.status = TrialStatus.FAILED

    if trace_events:
        trial.trace_path = store.write_trace_events(
            trial.run_id, trial.id, trace_events, extra_secrets=extra_secrets
        )

    return store.upsert_trial(trial)


async def execute_trial_mock(
    *,
    trial: TrialRecord,
    target: TargetSpec,
    store: BenchStore,
    guardrails: GuardrailConfig,
) -> TrialRecord:
    """Fast deterministic simulator for testing UI, scheduler, stats, and retry flows without LLM calls."""
    trial.started_at = utc_now_iso()
    trial.attempt += 1
    trial.status = TrialStatus.RUNNING
    store.upsert_trial(trial)

    await asyncio.sleep(0.05)

    seed = hashlib.sha256(f"{target.id}:{trial.benchmark_id}:{trial.task_id}:{trial.repeat_index}:{trial.attempt}".encode()).digest()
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
        )
        return store.upsert_trial(trial)

    passed = score_roll <= harness_bias
    turns = 3 + (seed[2] % 9)
    tool_calls = turns * 2
    edit_calls = 1 + (seed[3] % 4)
    edit_errors = 0 if passed else (1 + (seed[4] % 2))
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
        input_tokens=in_tok,
        output_tokens=out_tok,
        cached_tokens=int(in_tok * 0.45),
        total_tokens=in_tok + out_tok,
        prompt_bytes_total=in_tok * 4,
        system_prompt_bytes=sys_tax,
        turns=turns,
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
    trial.trace_path = store.write_trace_events(
        trial.run_id,
        trial.id,
        [
            {"type": "step_start", "harness": target.harness.value, "model": target.model, "task": trial.task_id},
            {"type": "tool_result", "tool": "edit", "isError": bool(edit_errors)},
            {"type": "verifier", "passed": passed, "reward": metrics.reward},
        ],
    )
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

    if spec.local_builtin:
        tasks = ensure_builtin_sanity_tasks(paths)
        return {
            "benchmark_id": benchmark_id,
            "cache_dir": str(benchmark_cache_dir(paths, benchmark_id)),
            "cached_tasks": len(tasks),
            "status": "ready_builtin",
        }

    dest = benchmark_cache_dir(paths, benchmark_id)
    dest.mkdir(parents=True, exist_ok=True)
    harbor_bin = shutil.which("harbor")
    if not harbor_bin:
        # Try venv sibling of current python
        cand = Path(os.sys.executable).parent / "harbor"
        if cand.is_file():
            harbor_bin = str(cand)

    if not harbor_bin:
        raise RuntimeError("harbor CLI not found in environment.")

    cmd = [harbor_bin, "datasets", "download", spec.harbor_dataset, "--output-dir", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
    tasks = discover_cached_tasks(paths, benchmark_id)

    built_images = 0
    if pull_images and tasks:
        docker = shutil.which("docker")
        if docker:
            for tdir in tasks[: (max_tasks or len(tasks))]:
                df = tdir / "environment" / "Dockerfile"
                if df.is_file():
                    tag = f"ez-bench-cache/{benchmark_id}-{tdir.name}:latest"
                    bproc = subprocess.run(
                        [docker, "build", "-q", "-t", tag, str(df.parent)],
                        capture_output=True,
                        text=True,
                        timeout=600,
                        check=False,
                    )
                    if bproc.returncode == 0:
                        built_images += 1

    return {
        "benchmark_id": benchmark_id,
        "dataset": spec.harbor_dataset,
        "cache_dir": str(dest),
        "cached_tasks": len(tasks),
        "built_images": built_images,
        "returncode": proc.returncode,
        "stderr_tail": redact_text(proc.stderr[-600:]) if proc.stderr else "",
    }


def export_offline_bundle(
    output_tar_gz: Path,
    paths: BenchPaths,
    *,
    benchmarks: list[str],
    include_docker_images: list[str] | None = None,
) -> dict[str, Any]:
    """Create a portable .tar.gz air-gap bundle of cached datasets + optional docker image tar."""
    output_tar_gz.parent.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "version": 1,
        "benchmarks": {},
        "docker_images": list(include_docker_images or []),
        "created_at": utc_now_iso(),
    }

    with tarfile.open(output_tar_gz, "w:gz") as tar:
        for bid in benchmarks:
            tasks = discover_cached_tasks(paths, bid)
            manifest["benchmarks"][bid] = [t.name for t in tasks]
            cdir = benchmark_cache_dir(paths, bid)
            if cdir.is_dir():
                tar.add(cdir, arcname=f"datasets/{bid}")

        if include_docker_images and shutil.which("docker"):
            img_tar = paths.cache_dir / "bundle-images.tar"
            proc = subprocess.run(
                ["docker", "save", "-o", str(img_tar), *include_docker_images],
                capture_output=True,
                text=True,
                timeout=1200,
                check=False,
            )
            if proc.returncode == 0 and img_tar.is_file():
                tar.add(img_tar, arcname="images/docker-images.tar")
                img_tar.unlink(missing_ok=True)

        manifest_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
        manifest_tmp = paths.cache_dir / "bundle-manifest.json"
        manifest_tmp.write_bytes(manifest_bytes)
        tar.add(manifest_tmp, arcname="manifest.json")
        manifest_tmp.unlink(missing_ok=True)

    sha256 = hashlib.sha256(output_tar_gz.read_bytes()).hexdigest()
    return {
        "bundle_path": str(output_tar_gz),
        "sha256": sha256,
        "size_bytes": output_tar_gz.stat().st_size,
        "manifest": manifest,
    }


def import_offline_bundle(bundle_tar_gz: Path, paths: BenchPaths) -> dict[str, Any]:
    """Import an air-gap bundle into local cache (and load Docker images if included)."""
    if not bundle_tar_gz.is_file():
        raise FileNotFoundError(str(bundle_tar_gz))

    paths.ensure_dirs()
    manifest: dict[str, Any] = {}
    loaded_images = False

    with tarfile.open(bundle_tar_gz, "r:gz") as tar:
        for member in tar.getmembers():
            # Prevent path traversal
            if member.name.startswith("/") or ".." in Path(member.name).parts:
                raise ValueError(f"Unsafe archive entry: {member.name}")
        tar.extractall(paths.cache_dir, filter="data")

    mpath = paths.cache_dir / "manifest.json"
    if mpath.is_file():
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        mpath.unlink(missing_ok=True)

    img_tar = paths.cache_dir / "images" / "docker-images.tar"
    if img_tar.is_file() and shutil.which("docker"):
        proc = subprocess.run(["docker", "load", "-i", str(img_tar)], capture_output=True, text=True, timeout=1200, check=False)
        loaded_images = proc.returncode == 0
        img_tar.unlink(missing_ok=True)

    return {"imported_to": str(paths.cache_dir), "manifest": manifest, "loaded_images": loaded_images}
