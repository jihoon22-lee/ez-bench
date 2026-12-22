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

from harbor.models.trial.config import AgentConfig, EnvironmentConfig, TaskConfig, TrialConfig
from harbor.trial.trial import Trial

from ez_bench.adapters.native import binary_digest, prepare_native
from ez_bench.catalog import (
    benchmark_cache_dir,
    discover_cached_tasks,
    ensure_builtin_sanity_tasks,
    get_benchmark,
)
from ez_bench.config import BenchPaths, CorporateNetworkConfig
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
    try:
        native = await asyncio.to_thread(prepare_native, target, profile_mode, allow_env_vals)
        if target.binary_digest and target.binary_digest != await asyncio.to_thread(binary_digest, target):
            raise ValueError("하네스 바이너리가 변경됐습니다. 새 실행을 구성하세요.")
        if target.config_digest and target.config_digest != native.digest:
            raise ValueError("하네스 설정이 변경됐습니다. 새 실행을 구성하세요.")
        if guardrails.strict_metering and (
            not native.upstream or not proxy or not guardrails.use_metering_proxy
        ):
            raise ValueError("엄격 계측에 사용할 수 있는 프록시 경로가 없습니다.")
    except (OSError, ValueError, TypeError) as exc:
        trial.status = TrialStatus.INFRA_ERROR
        trial.failure_category = FailureCategory.INFRA_CONTAINER
        trial.termination_reason = "configuration_error"
        trial.failure_reason = redact_text(str(exc), extra_secrets)
        trial.finished_at = utc_now_iso()
        return store.upsert_trial(trial)
    if native.api_key:
        extra_secrets = (*extra_secrets, native.api_key)
    if proxy is not None and guardrails.use_metering_proxy and native.upstream:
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
                pin_single_model=pin_single_model,
            )
        )
        proxy_url_for_container = proxy.trial_base_url(trial.id, for_docker=True)
        proxy_active = True
        extra_secrets = (*extra_secrets, proxy_url_for_container)

    trial.effective_timeout_sec = guardrails.task_timeout_sec
    trial.metrics_version = 2
    destination = paths.trials_dir / trial.run_id / trial.id / f"attempt-{trial.attempt}"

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
        "corp_ca_path": net.ca_bundle_path,
        "user_profile_dir": target.profile_dir,
        "native_config_path": target.native_config,
        "extra_args": target.extra_args,
        "task_timeout_sec": guardrails.task_timeout_sec,
    }

    error = ""
    cancelled = False
    result_data: dict[str, Any] = {}
    # Keep Harbor's raw files in a private temporary workspace. Only publish
    # the redacted projection; never serialize secret env values in AgentConfig.
    with tempfile.TemporaryDirectory(prefix="ez-bench-trial-") as tmp:
        trial_name = f"{trial.id}-a{trial.attempt}"
        try:
            cfg = TrialConfig(
                task=TaskConfig(path=task_dir),
                trial_name=trial_name,
                trials_dir=Path(tmp),
                agent=AgentConfig(
                    import_path="ez_bench.adapters.harbor_agent:EzBenchOfflineAgent",
                    model_name=target.model,
                    override_timeout_sec=guardrails.task_timeout_sec,
                    kwargs=agent_kwargs,
                ),
                environment=EnvironmentConfig(
                    type="docker", delete=True, extra_docker_compose=[overlay_path]
                ),
            )
            harbor_trial = await Trial.create(cfg)
            harbor_trial.agent.target = target
            harbor_trial.agent.native = native
            harbor_trial.agent.allow_env_values = allow_env_vals
            harbor_trial.agent.corp_proxy_env = net.proxy_env if not proxy_active else {}
            harbor_trial.agent.proxy_base_url = proxy_url_for_container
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
        )
        if (
            target.provider_version
            and trial.harness_version
            and target.provider_version not in trial.harness_version
        ):
            trial.warnings.append(f"등록 버전 {target.provider_version} · 실행 버전 {trial.harness_version}")
        if summary and summary.get("successful_requests", 0) < trial.metrics.usage_samples:
            trial.telemetry_status = "partial"
            trial.warnings.append("확인된 모델 응답 수보다 프록시 성공 요청 수가 적습니다.")
        if summary and summary.get("model_mismatch"):
            trial.warnings.append("모델 고정 위반 · 다른 모델 요청이 감지됐습니다.")
            trial.telemetry_status = "partial"
        if guardrails.strict_metering and not trial.metrics.measured_requests:
            trial.warnings.append("엄격 계측 · 요청 미관측으로 효율성 비교에서 제외")
        publish_evidence(destination, trial, result_data, extra_secrets)
        trial.trace_path = store.write_trace_events(trial.run_id, trial.id, events, attempt=trial.attempt)
        trial.finished_at = utc_now_iso()
        store.upsert_trial(trial)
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
    trial.attempt += 1
    trial.metrics_version = 2
    trial.telemetry_status = "simulated"
    trial.termination_reason = "completed"
    trial.verifier_status = "valid"
    trial.effective_timeout_sec = guardrails.task_timeout_sec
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
    trial.trace_path = store.write_trace_events(
        trial.run_id,
        trial.id,
        [
            {
                "type": "step_start",
                "harness": target.harness.value,
                "model": target.model,
                "task": trial.task_id,
            },
            {"type": "tool_result", "tool": "edit", "isError": bool(edit_errors)},
            {"type": "verifier", "passed": passed, "reward": metrics.reward},
        ],
        attempt=trial.attempt,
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
        proc = subprocess.run(
            ["docker", "load", "-i", str(img_tar)], capture_output=True, text=True, timeout=1200, check=False
        )
        loaded_images = proc.returncode == 0
        img_tar.unlink(missing_ok=True)

    return {"imported_to": str(paths.cache_dir), "manifest": manifest, "loaded_images": loaded_images}
