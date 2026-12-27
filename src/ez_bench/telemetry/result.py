"""Interpret Harbor evidence identically for fresh trials and offline reanalysis."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ez_bench.artifacts.workspace import workspace_diff
from ez_bench.failure_classifier import classify_trial_failure
from ez_bench.models import FailureCategory, TrialMetrics, TrialRecord, TrialStatus
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.telemetry.behavior import activity
from ez_bench.telemetry.diagnostics import MISSING_REWARD, diagnose, verifier_log
from ez_bench.telemetry.parser import ParsedHarnessTelemetry, parse_log

VERIFIER_SETUP = re.compile(
    r"dpkg was interrupted|(?:uvx|uv|pytest|python3): command not found|failed to download|"
    r"could not resolve host|unable to locate package|no module named ['\"]?pytest|"
    r"error setting certificate file|failed to fetch .*registry",
    re.I,
)


def read_tail(path: Path, size: int = 16000) -> str:
    if not path.is_file() or path.is_symlink():
        return ""
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - size))
        return f.read(size).decode("utf-8", "replace")


def elapsed(timing: dict | None) -> float | None:
    if not timing or not timing.get("finished_at") or not timing.get("started_at"):
        return None
    return round(
        (
            datetime.fromisoformat(timing["finished_at"]) - datetime.fromisoformat(timing["started_at"])
        ).total_seconds(),
        3,
    )


def merge_metrics(
    tel: ParsedHarnessTelemetry, result: dict, duration: float, proxy: dict | None
) -> TrialMetrics:
    p = proxy or {}
    requests = p.get("http_requests", 0)
    # Prefer the complete network sequence. Do not mix fields from different populations.
    use_proxy = bool(
        p.get("usage_samples")
        and p["usage_samples"] >= tel.usage_samples
        and p["usage_samples"] == p.get("successful_requests")
    )
    inp, out, cached, written, reasoning = (
        p[k] if use_proxy else getattr(tel, k)
        for k in ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens", "reasoning_tokens")
    )
    if use_proxy:
        inp = max(0, inp - cached - written)
    setup = [elapsed(result.get(k)) for k in ("environment_setup", "agent_setup")]
    return TrialMetrics(
        duration_sec=duration,
        agent_duration_sec=elapsed(result.get("agent_execution")),
        setup_duration_sec=sum(x for x in setup if x is not None)
        if any(x is not None for x in setup)
        else None,
        verifier_duration_sec=elapsed(result.get("verifier")),
        turns=tel.turns,
        completed_turns=tel.completed_turns,
        tool_calls=tel.tool_calls,
        tool_errors=tel.tool_errors,
        edit_calls=tel.edit_calls,
        edit_errors=tel.edit_errors,
        cost_usd=tel.cost_usd,
        cost_known=bool(
            tel.cost_samples
            and tel.cost_samples == tel.usage_samples
            and (not requests or tel.cost_samples == p.get("successful_requests"))
        ),
        request_ttft_ms=p.get("request_ttft_ms"),
        usage_samples=p["usage_samples"] if use_proxy else tel.usage_samples,
        usage_source="proxy" if use_proxy else ("harness_json" if tel.usage_samples else "unknown"),
        input_tokens=inp,
        output_tokens=out,
        cached_tokens=cached,
        cache_write_tokens=written,
        reasoning_tokens=reasoning,
        total_tokens=inp + cached + written + out,
        http_requests=requests,
        metering_source=("hybrid" if tel.turns else "proxy") if requests else "harness_json",
        **{
            key: p[key]
            for key in (
                "tokens_per_sec",
                "ttft_ms",
                "ttft_samples",
                "measured_requests",
                "prompt_bytes_total",
                "system_prompt_bytes",
                "http_auth_error_count",
                "http_429_count",
                "http_5xx_count",
                "http_retries",
            )
            if key in p
        },
    )


def _resolve_exception_state(
    result: dict, tel: ParsedHarnessTelemetry, error: str, secrets: tuple[str, ...], cancelled: bool
) -> tuple[str, str, str, bool, str]:
    exc = result.get("exception_info") or {}
    kind = redact_text(exc.get("exception_type") or "", secrets)
    if not kind and error.startswith(MISSING_REWARD):
        kind = MISSING_REWARD
    message = redact_text(exc.get("exception_message") or "", secrets)
    timed_out = kind == "AgentTimeoutError" or error.startswith("TimeoutError:")
    resolved_error = error
    if tel.error_messages:
        resolved_error = tel.error_messages[-1]
    elif kind == "NonZeroAgentExitCodeError" and tel.diagnostic:
        resolved_error = tel.diagnostic
    elif kind:
        resolved_error = f"{kind}: {message[:400]}"
    termination = (
        "cancelled"
        if cancelled
        else "agent_timeout"
        if timed_out
        else "nonzero_exit"
        if kind == "NonZeroAgentExitCodeError"
        else kind or ("runtime_error" if resolved_error else "completed")
    )
    return kind, message, resolved_error, timed_out, termination


def _evaluate_verifier(
    result: dict, verifier: Path, kind: str, secrets: tuple[str, ...]
) -> tuple[float, str, str, bool, bool, bool]:
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    reward = float(rewards.get("reward") or 0)
    first, output = verifier_log(verifier, secrets)
    ran = bool(result.get("verifier") or rewards or kind == MISSING_REWARD)
    invalid = ran and (
        kind == MISSING_REWARD
        or not result.get("reward_valid", True)
        or "reward" not in rewards
        or (reward < 1 and not (verifier / "ctrf.json").is_file() and bool(VERIFIER_SETUP.search(output)))
    )
    passed = reward >= 1 and not invalid
    rendered = redact_text(output.strip() or (json.dumps(rewards) if rewards else ""), secrets)
    return reward, first, rendered, ran, invalid, passed


def _collect_trial_warnings(
    trial: TrialRecord,
    tel: ParsedHarnessTelemetry,
    *,
    message: str,
    error: str,
    secrets: tuple[str, ...],
) -> bool:
    if not trial.metrics.measured_requests:
        trial.warnings.append("프록시 요청 미관측 · 네트워크 지표 없음")
    input_required = bool(tel.input_request) or any(
        "request for input this run cannot answer" in text.lower()
        for text in (message, error, tel.diagnostic, *tel.error_messages)
    )
    if input_required:
        tool = "Web Search " if tel.input_request == "Web Search" or "web search" in message.lower() else ""
        trial.warnings.append(f"비대화형 실행에서 {tool}도구가 사용자 입력을 요청했습니다.")
    if error:
        trial.warnings.append(redact_text(error, secrets)[:400])
    if tel.incomplete_lines:
        trial.warnings.append(f"미완성 JSON 이벤트 {tel.incomplete_lines}건")
    if trial.diff_status in ("unavailable", "partial"):
        trial.warnings.append("Diff 일부 또는 전체 미수집")
    return input_required


def _compute_telemetry_status(
    tel: ParsedHarnessTelemetry, m: TrialMetrics, *, error: str, cancelled: bool
) -> str:
    if not tel.events and not m.http_requests:
        return "missing"
    if (
        error
        or cancelled
        or tel.incomplete_lines
        or not m.usage_samples
        or not m.measured_requests
        or m.completed_turns < m.turns
    ):
        return "partial"
    return "complete"


def finalize_trial(
    trial: TrialRecord,
    directory: Path,
    result: dict,
    *,
    duration: float,
    max_turns: int,
    proxy: dict | None = None,
    error: str = "",
    secrets: tuple[str, ...] = (),
    cancelled: bool = False,
    provider_version: str | None = None,
) -> list[dict[str, Any]]:
    agent = directory / "agent"
    verifier = directory / "verifier"
    if agent.is_symlink() or verifier.is_symlink():
        raise ValueError("Invalid Harbor evidence directory")
    tel = parse_log(agent / "ez-bench-stream.jsonl", trial.harness, secrets=secrets)
    trial.metrics_version = 2
    trial.metrics = m = merge_metrics(tel, result, duration, proxy)
    trial.task_checksum = trial.task_checksum or result.get("task_checksum")
    trial.harness_version = (
        redact_text((result.get("agent_info") or {}).get("version") or "", secrets) or None
    )
    trial.last_output = redact_text(tel.last_output, secrets)
    trial.last_tool = redact_text(tel.last_tool, secrets)
    diff, trial.diff_status = workspace_diff(agent)
    if trial.diff_status == "unavailable":
        diff = read_tail(agent / "ez-bench.diff", 64000)
        if diff:
            trial.diff_status = "git"
    trial.diff_excerpt = redact_text(diff, secrets)
    kind, message, error, timed_out, trial.termination_reason = _resolve_exception_state(
        result, tel, error, secrets, cancelled
    )
    m.reward, first, trial.verifier_output, ran, invalid, m.passed = _evaluate_verifier(
        result, verifier, kind, secrets
    )
    trial.verifier_status = "invalid" if invalid else "valid" if ran else "not_run"
    input_required = _collect_trial_warnings(trial, tel, message=message, error=error, secrets=secrets)
    trial.telemetry_status = _compute_telemetry_status(tel, m, error=error, cancelled=cancelled)
    cat, reason = classify_trial_failure(
        passed=m.passed,
        metrics=m,
        error_text=error,
        verifier_output=trial.verifier_output,
        timed_out=timed_out,
        max_turns=max_turns,
        verifier_ran=ran,
        verifier_invalid=invalid,
        terminal_status=(proxy or {}).get("terminal_status"),
    )
    if not m.passed and not cat.is_infra and kind == "NonZeroAgentExitCodeError":
        cat, reason = FailureCategory.MODEL_RUNTIME_ERROR, error
    trial.status = (
        TrialStatus.PASSED if m.passed else (TrialStatus.INFRA_ERROR if cat.is_infra else TrialStatus.FAILED)
    )
    trial.failure_category = cat
    trial.failure_reason = MISSING_REWARD if kind == MISSING_REWARD else redact_text(reason, secrets)[:500]
    trial.diagnostics = diagnose(
        trial,
        provider_version,
        first=first,
        incomplete=bool(tel.incomplete_lines or tel.error_messages),
        input_required=input_required,
        proxy_mismatch=bool((proxy or {}).get("model_mismatch")),
    )
    trial.diagnostics.activity = activity(
        trial, tel.events, (result.get("agent_execution") or {}).get("started_at"), error
    )
    trial.diagnostics.delegation_calls = tel.delegation_calls if tel.events else None
    trial.diagnostics.repeated_tool_name_errors = tel.repeated_tool_name_errors if tel.events else None
    trial.diagnostics.harness_usage_samples = tel.usage_samples if tel.events else None
    trial.diagnostics.proxy_usage_samples = (proxy or {}).get("usage_samples")
    if tel.delegation_calls and not trial.diagnostics.proxy_complete:
        trial.warnings.append("위임 도구 관측 · 하위 요청의 전체 사용량을 확인할 수 없습니다.")
    if tel.repeated_tool_name_errors:
        trial.warnings.append(f"도구 이름이 중복된 호출 오류 {tel.repeated_tool_name_errors}건")
    if cancelled:
        trial.status = TrialStatus.CANCELLED
        trial.failure_category = FailureCategory.NONE
        trial.failure_reason = "Cancelled"
    events = tel.events
    events.extend({"type": "http", **row} for row in (proxy or {}).get("request_logs", []))
    events.append(
        {
            "type": "termination",
            "reason": trial.termination_reason,
            "verifier": trial.verifier_status,
            "detail": trial.failure_reason,
        }
    )
    return redact_obj(events, secrets)


def publish_evidence(destination: Path, trial: TrialRecord, result: dict, secrets: tuple[str, ...]) -> None:
    """Publish only the safe projection, never the raw config, credentials or complete stdout."""
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    clean = {
        k: result[k]
        for k in (
            "agent_execution",
            "agent_setup",
            "environment_setup",
            "verifier",
            "task_checksum",
            "agent_info",
            "reward_valid",
            "verifier_result",
        )
        if k in result
    }
    clean["termination_reason"] = trial.termination_reason
    clean["metrics"] = trial.metrics.model_dump()
    if trial.adapter_snapshot:
        clean["adapter_snapshot"] = trial.adapter_snapshot.model_dump(mode="json")
    if trial.diagnostics:
        clean["diagnostics"] = trial.diagnostics.model_dump()
    (destination / "result.json").write_text(
        json.dumps(redact_obj(clean, secrets), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (destination / "verifier.txt").write_text(trial.verifier_output, encoding="utf-8")
    (destination / "ez-bench.diff").write_text(trial.diff_excerpt, encoding="utf-8")
