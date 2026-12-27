"""Statistical analysis engine: Wilson 95% CI, pass@k, mean@k, variance, and exact McNemar test."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations
from statistics import fmean, stdev
from typing import Any

from ez_bench.models import (
    CellStats,
    ComparisonMatrix,
    PairwiseComparison,
    RunRecord,
    TrialRecord,
    TrialStatus,
)

Z_95 = 1.959963984540054


def wilson_interval(successes: int, total: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if total <= 0:
        return 0.0, 0.0
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)


def pass_at_k(n: int, c: int, k: int = 1) -> float:
    """Unbiased pass@k estimator from Chen et al. (2021)."""
    if n <= 0 or k <= 0:
        return 0.0
    k_eff = min(k, n)
    if n - c < k_eff:
        return 1.0
    return 1.0 - (math.comb(n - c, k_eff) / math.comb(n, k_eff))


def mcnemar_exact_p(a_only: int, b_only: int) -> float:
    """Exact two-sided McNemar binomial p-value for discordant pairs."""
    n = a_only + b_only
    if n == 0:
        return 1.0
    k = min(a_only, b_only)
    # Two-sided exact binomial test with p = 0.5
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2**n)
    return round(min(1.0, 2.0 * tail), 6)


def percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (0..100)."""
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * (pct / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def paired_bootstrap_delta_ci(
    deltas: list[float],
    *,
    resamples: int = 2000,
    seed: int = 42,
) -> tuple[float, float]:
    """Task-level paired bootstrap. Resample counts of equal deltas together."""
    if not deltas:
        return 0.0, 0.0
    return _bootstrap(tuple(sorted(Counter(deltas).items())), resamples, seed)


@lru_cache(maxsize=512)
def _bootstrap(counts: tuple[tuple[float, int], ...], resamples: int, seed: int) -> tuple[float, float]:
    if len(counts) == 1:
        value = round(counts[0][0], 4)
        return value, value
    rng = random.Random(seed)
    n = sum(count for _, count in counts)
    remaining = n
    distribution = []
    for value, count in counts[:-1]:
        distribution.append((value, count / remaining))
        remaining -= count
    means = []
    for _ in range(resamples):
        left = n
        total = 0.0
        for value, probability in distribution:
            if not left:
                break
            draw = rng.binomialvariate(left, probability)
            total += draw * value
            left -= draw
        means.append((total + left * counts[-1][0]) / n)
    means.sort()
    return round(means[int(0.025 * (resamples - 1))], 4), round(means[int(0.975 * (resamples - 1))], 4)


def is_evaluated(t: TrialRecord) -> bool:
    return t.status in (TrialStatus.PASSED, TrialStatus.FAILED) and not t.failure_category.is_infra


def complete_metering(t: TrialRecord) -> bool:
    """A strict comparison requires comparable generation, timing and usage samples."""
    m = t.metrics
    return t.telemetry_status in ("complete", "simulated") and (
        m.measured_requests > 0
        and m.measured_requests == m.ttft_samples == m.usage_samples
        and m.ttft_ms is not None
        and m.tokens_per_sec is not None
    )


def average(values: list[float], digits: int = 2) -> float | None:
    return round(fmean(values), digits) if values else None


def aggregate_cell(
    *,
    target_id: str,
    target_name: str,
    benchmark_id: str,
    trials: list[TrialRecord],
    strict_metering: bool = False,
    repeats: int = 1,
) -> CellStats:
    first = trials[0]
    infra = sum(t.status == TrialStatus.INFRA_ERROR or t.failure_category.is_infra for t in trials)
    evaluated = [t for t in trials if is_evaluated(t)]
    n = len(evaluated)
    passed = sum(t.status == TrialStatus.PASSED for t in evaluated)
    low, high = wilson_interval(passed, n) if n else (None, None)
    tasks = outcomes(evaluated)
    means = [fmean(vals) for vals in tasks.values()]
    complete = list(complete_outcomes(evaluated, repeats).values())
    efficient = [t for t in evaluated if not strict_metering or complete_metering(t)]
    measured = [t.metrics for t in efficient]
    solved = sum(t.status == TrialStatus.PASSED for t in efficient)
    durations = [m.duration_sec for m in measured if m.duration_sec > 0]
    ttfts = [m.ttft_ms for m in measured if m.ttft_ms is not None]
    tps = [m.tokens_per_sec for m in measured if m.tokens_per_sec is not None]
    usage = [m for m in measured if m.usage_samples or m.total_tokens > 0]
    total = sum(m.total_tokens for m in usage)
    tax = [m.system_prompt_bytes for m in measured if m.measured_requests or m.system_prompt_bytes > 0]
    tools = sum(m.tool_calls for m in measured)
    edits = sum(m.edit_calls for m in measured)
    breakdown = Counter(
        t.failure_category.value
        for t in trials
        if t.failure_category.value != "none" and t.status in (TrialStatus.FAILED, TrialStatus.INFRA_ERROR)
    )
    # Request failures (including terminal infrastructure errors) must stay visible
    # even when the trial has been excluded from the quality/efficiency denominator.
    finished = [
        t for t in trials if t.status in (TrialStatus.PASSED, TrialStatus.FAILED, TrialStatus.INFRA_ERROR)
    ]
    network = [t.metrics for t in finished]
    diagnostics = [t.diagnostics for t in finished if t.diagnostics]
    covered = len(diagnostics) == len(finished)
    requests = [ms for m in measured for ms in (m.request_ttft_ms or [])]
    failures = [t.metrics for t in efficient if t.status == TrialStatus.FAILED]
    retried = [t for t in finished if t.attempt > 1]
    cache_input = sum(m.input_tokens + m.cached_tokens + m.cache_write_tokens for m in usage)
    return CellStats(
        target_id=target_id,
        target_name=target_name,
        harness=first.harness,
        model=first.model,
        benchmark_id=benchmark_id,
        total_trials=len(trials),
        evaluated_trials=n,
        passed_trials=passed,
        model_failed_trials=n - passed,
        infra_error_trials=infra,
        pass_rate=round(passed / n, 4) if n else None,
        wilson_low=low,
        wilson_high=high,
        planned_repeats=repeats,
        evaluated_tasks=len(tasks),
        complete_tasks=len(complete),
        pass_at_k=average([float(any(v)) for v in complete], 4),
        pass_all_k=average([float(all(v)) for v in complete], 4),
        consistency=average([float(len(set(v)) == 1) for v in complete], 4) if repeats > 1 else None,
        mean_at_k=average(means, 4),
        pass_at_1=average([pass_at_k(len(vals), sum(vals)) for vals in tasks.values()], 4),
        task_std=round(stdev(means), 4) if len(means) > 1 else None,
        efficiency_trials=len(measured),
        complete_trials=sum(complete_metering(t) for t in evaluated),
        finished_trials=len(finished),
        proxy_complete_trials=sum(d.proxy_complete for d in diagnostics) if covered else None,
        harness_complete_trials=sum(d.harness_complete for d in diagnostics) if covered else None,
        proxy_trials=sum(t.metrics.measured_requests > 0 for t in evaluated),
        usage_trials=len(usage),
        ttft_trials=len(ttfts),
        throughput_trials=len(tps),
        avg_duration_sec=average(durations),
        p50_duration_sec=round(percentile(durations, 50), 2) if durations else None,
        p95_duration_sec=round(percentile(durations, 95), 2) if durations else None,
        avg_ttft_ms=average(ttfts, 1),
        p50_ttft_ms=round(percentile(ttfts, 50), 1) if ttfts else None,
        p95_ttft_ms=round(percentile(ttfts, 95), 1) if ttfts else None,
        avg_tokens_per_sec=average(tps),
        avg_total_tokens=average([m.total_tokens for m in usage], 1),
        avg_input_tokens=average([m.input_tokens for m in usage], 1),
        avg_output_tokens=average([m.output_tokens for m in usage], 1),
        avg_cached_tokens=average([m.cached_tokens for m in usage], 1),
        avg_cache_write_tokens=average([m.cache_write_tokens for m in usage], 1),
        avg_reasoning_tokens=average([m.reasoning_tokens for m in usage], 1),
        tokens_per_solved=round(total / solved, 1) if solved and len(usage) == len(measured) else None,
        avg_system_prompt_bytes=average(tax, 1),
        avg_turns=average([m.turns for m in measured if m.turns > 0]),
        tool_calls=tools,
        edit_calls=edits,
        tool_error_rate=round(sum(m.tool_errors for m in measured) / tools, 4) if tools else None,
        edit_error_rate=round(sum(m.edit_errors for m in measured) / edits, 4) if edits else None,
        latency_samples=len(requests),
        request_latency={
            "mean": average(requests),
            **{f"p{q}": round(percentile(requests, q), 2) for q in (50, 90, 95, 99)},
        }
        if requests
        else None,
        avg_setup_sec=average([m.setup_duration_sec for m in measured if m.setup_duration_sec is not None]),
        avg_agent_sec=average([m.agent_duration_sec for m in measured if m.agent_duration_sec is not None]),
        avg_verifier_sec=average(
            [m.verifier_duration_sec for m in measured if m.verifier_duration_sec is not None]
        ),
        seconds_per_solved=round(sum(durations) / solved, 2)
        if solved and len(durations) == len(measured)
        else None,
        failed_tokens=sum(m.total_tokens for m in failures)
        if measured and all(m.usage_samples for m in failures)
        else None,
        previous_tokens=sum(t.previous_tokens or 0 for t in retried)
        if retried and all(t.previous_tokens is not None for t in retried)
        else None,
        cache_read_ratio=round(sum(m.cached_tokens for m in usage) / cache_input, 4)
        if cache_input and len(usage) == len(measured)
        else None,
        p10_tokens_per_sec=round(percentile(tps, 10), 2) if tps else None,
        p50_tokens_per_sec=round(percentile(tps, 50), 2) if tps else None,
        total_cost_usd=round(sum(m.cost_usd for m in measured), 6)
        if measured and all(m.cost_known for m in measured)
        else None,
        failure_breakdown=dict(sorted(breakdown.items())),
        **{
            key: sum(getattr(m, key) for m in network)
            for key in (
                "http_requests",
                "measured_requests",
                "ttft_samples",
                "http_429_count",
                "http_5xx_count",
                "http_auth_error_count",
                "http_retries",
            )
        },
    )


type TaskKey = tuple[str, str, str]
type Outcomes = dict[TaskKey, list[bool]]


def task_key(t: TrialRecord) -> TaskKey:
    return t.benchmark_id, t.task_id, t.task_checksum or ""


def outcomes(trials: list[TrialRecord]) -> Outcomes:
    result = defaultdict(list)
    for t in trials:
        if is_evaluated(t):
            result[task_key(t)].append(t.status == TrialStatus.PASSED)
    return dict(result)


def complete_outcomes(trials: list[TrialRecord], repeats: int) -> Outcomes:
    """Every planned repeat must have exactly one evaluated outcome."""
    groups = defaultdict(list)
    for t in trials:
        if is_evaluated(t):
            groups[task_key(t)].append(t)
    wanted = set(range(repeats))
    return {
        key: [t.status == TrialStatus.PASSED for t in group]
        for key, group in groups.items()
        if len(group) == repeats and {t.repeat_index for t in group} == wanted
    }


def correct_multiple_tests(pairs: list[PairwiseComparison]) -> None:
    """Apply step-down Holm adjustment within each family of reported tests."""
    tests = sorted((p for p in pairs if p.mcnemar_p_value is not None), key=lambda p: p.mcnemar_p_value)
    bound = 0.0
    for index, pair in enumerate(tests):
        bound = max(bound, (len(tests) - index) * pair.mcnemar_p_value)
        pair.holm_p_value = round(min(1.0, bound), 6)


def paired_result(
    a: Outcomes, b: Outcomes, *, label_a: str, label_b: str, scope: str, repeated: bool = False
) -> PairwiseComparison | None:
    keys = sorted(k for k in a.keys() & b.keys() if scope == "ALL" or scope == k[0])
    if not keys:
        return None
    repeated = repeated or any(len(a[k]) != 1 or len(b[k]) != 1 for k in keys)
    left = [fmean(a[k]) for k in keys]
    right = [fmean(b[k]) for k in keys]
    delta = [x - y for x, y in zip(left, right, strict=True)]
    low, high = paired_bootstrap_delta_ci(delta) if len(keys) > 1 else (None, None)
    result = PairwiseComparison(
        target_a=label_a,
        target_b=label_b,
        benchmark_id=scope,
        shared_tasks=len(keys),
        a_pass_rate=round(fmean(left), 4),
        b_pass_rate=round(fmean(right), 4),
        delta_pass_rate=round(fmean(delta), 4),
        delta_ci_low=low,
        delta_ci_high=high,
        repeated=repeated,
        improved=[key[:2] for key, d in zip(keys, delta, strict=True) if d > 0],
        regressed=[key[:2] for key, d in zip(keys, delta, strict=True) if d < 0],
        win_rate=round(sum(d > 0 for d in delta) / len(keys), 4),
        regression_rate=average(
            [float(d < 0) for d, b_mean in zip(delta, right, strict=True) if b_mean > 0], 4
        ),
        recovery_rate=average(
            [float(d > 0) for d, b_mean in zip(delta, right, strict=True) if b_mean < 1], 4
        ),
    )
    if not repeated:
        result.both_pass = sum(x == 1 and y == 1 for x, y in zip(left, right, strict=True))
        result.a_only_pass = delta.count(1.0)
        result.b_only_pass = delta.count(-1.0)
        result.both_fail = sum(x == 0 and y == 0 for x, y in zip(left, right, strict=True))
        result.mcnemar_p_value = mcnemar_exact_p(result.a_only_pass, result.b_only_pass)
        result.significant_005 = result.mcnemar_p_value < 0.05
    return result


def build_comparison_matrix(run: RunRecord, trials: list[TrialRecord]) -> ComparisonMatrix:
    """Compute per-cell stats, overall target rollups, paired McNemar tests, and task matrix."""
    target_names = {t.id: t.name for t in run.targets_snapshot}

    by_cell: dict[tuple[str, str], list[TrialRecord]] = defaultdict(list)
    by_target: dict[str, list[TrialRecord]] = defaultdict(list)
    for tr in trials:
        by_cell[(tr.target_id, tr.benchmark_id)].append(tr)
        by_target[tr.target_id].append(tr)

    cells: list[CellStats] = []
    for (tid, bid), group in sorted(by_cell.items()):
        cells.append(
            aggregate_cell(
                target_id=tid,
                target_name=target_names.get(tid, tid),
                benchmark_id=bid,
                trials=group,
                strict_metering=run.guardrails.strict_metering,
                repeats=run.repeats,
            )
        )

    overall: list[CellStats] = []
    for tid, group in sorted(by_target.items()):
        overall.append(
            aggregate_cell(
                target_id=tid,
                target_name=target_names.get(tid, tid),
                benchmark_id="ALL",
                trials=group,
                strict_metering=run.guardrails.strict_metering,
                repeats=run.repeats,
            )
        )

    # Paired McNemar significance across target pairs (per benchmark and ALL)
    pairwise: list[PairwiseComparison] = []
    target_ids = sorted(by_target.keys())
    benchmarks = sorted({t.benchmark_id for t in trials})
    scopes = [*benchmarks, "ALL"] if len(benchmarks) > 1 else benchmarks

    grouped = {tid: outcomes(group) for tid, group in by_target.items()}
    balanced = {tid: complete_outcomes(group, run.repeats) for tid, group in by_target.items()}
    balanced_pairs = []
    for scope in scopes:
        for ta, tb in combinations(target_ids, 2):
            pair = paired_result(
                grouped[ta], grouped[tb], label_a=ta, label_b=tb, scope=scope, repeated=run.repeats > 1
            )
            if pair:
                pairwise.append(pair)
            full = paired_result(
                balanced[ta], balanced[tb], label_a=ta, label_b=tb, scope=scope, repeated=run.repeats > 1
            )
            if full:
                balanced_pairs.append(full)

    correct_multiple_tests(pairwise)
    correct_multiple_tests(balanced_pairs)

    # Task matrix (benchmark + task -> outcomes per target)
    task_rows_map: dict[tuple[str, str], dict[str, Any]] = {}
    for tr in trials:
        key = (tr.benchmark_id, tr.task_id)
        if key not in task_rows_map:
            task_rows_map[key] = {
                "benchmark_id": tr.benchmark_id,
                "task_id": tr.task_id,
                "targets": {},
            }
        t_entry = task_rows_map[key]["targets"].setdefault(
            tr.target_id,
            {"passed": 0, "total": 0, "infra_errors": 0, "trial_ids": [], "statuses": []},
        )
        t_entry["total"] += 1
        t_entry["trial_ids"].append(tr.id)
        t_entry["statuses"].append(tr.status.value)
        if tr.status == TrialStatus.PASSED:
            t_entry["passed"] += 1
        elif tr.status == TrialStatus.INFRA_ERROR:
            t_entry["infra_errors"] += 1

    return ComparisonMatrix(
        run_id=run.id,
        run_name=run.name,
        preset=run.preset,
        status=run.status,
        cells=cells,
        overall_by_target=overall,
        pairwise=pairwise,
        balanced_pairwise=balanced_pairs,
        task_matrix=list(task_rows_map.values()),
    )
