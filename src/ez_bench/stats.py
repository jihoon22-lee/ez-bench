"""Statistical analysis engine: Wilson 95% CI, pass@k, mean@k, variance, and exact McNemar test."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from itertools import combinations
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
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def paired_bootstrap_delta_ci(
    deltas: list[float],
    *,
    resamples: int = 2000,
    seed: int = 42,
) -> tuple[float, float]:
    """Deterministic paired bootstrap 95% CI for mean(A - B) across shared tasks."""
    n = len(deltas)
    if n == 0:
        return 0.0, 0.0
    if n == 1:
        v = round(deltas[0], 4)
        return v, v
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(resamples):
        total = 0.0
        for _ in range(n):
            total += deltas[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    lo = means[int(0.025 * (resamples - 1))]
    hi = means[int(0.975 * (resamples - 1))]
    return round(lo, 4), round(hi, 4)


def _aggregate_cell(
    *,
    target_id: str,
    target_name: str,
    benchmark_id: str,
    trials: list[TrialRecord],
) -> CellStats:
    first = trials[0]
    total = len(trials)
    infra_errs = [t for t in trials if t.status == TrialStatus.INFRA_ERROR or t.failure_category.is_infra]
    evaluated = [
        t
        for t in trials
        if t.status in {TrialStatus.PASSED, TrialStatus.FAILED} and not t.failure_category.is_infra
    ]
    passed = [t for t in evaluated if t.status == TrialStatus.PASSED]
    model_failed = [t for t in evaluated if t.status == TrialStatus.FAILED]

    n_eval = len(evaluated)
    n_pass = len(passed)
    pass_rate = round(n_pass / n_eval, 4) if n_eval > 0 else 0.0
    w_low, w_high = wilson_interval(n_pass, n_eval)

    # Group evaluated trials by task_id for mean@k, pass@1, and task-level variance
    by_task: dict[str, list[TrialRecord]] = defaultdict(list)
    for t in evaluated:
        by_task[t.task_id].append(t)

    task_means: list[float] = []
    task_pass1: list[float] = []
    for task_trials in by_task.values():
        n_t = len(task_trials)
        c_t = sum(1 for x in task_trials if x.status == TrialStatus.PASSED)
        task_means.append(c_t / n_t)
        task_pass1.append(pass_at_k(n_t, c_t, 1))

    mean_k = round(sum(task_means) / len(task_means), 4) if task_means else 0.0
    p1 = round(sum(task_pass1) / len(task_pass1), 4) if task_pass1 else 0.0
    if len(task_means) > 1:
        avg_tm = sum(task_means) / len(task_means)
        task_std = round(math.sqrt(sum((x - avg_tm) ** 2 for x in task_means) / (len(task_means) - 1)), 4)
    else:
        task_std = 0.0

    # Efficiency metrics across evaluated trials
    durations = [t.metrics.duration_sec for t in evaluated if t.metrics.duration_sec > 0]
    ttfts = [t.metrics.ttft_ms for t in evaluated if t.metrics.ttft_ms is not None]
    tps = [t.metrics.tokens_per_sec for t in evaluated if t.metrics.tokens_per_sec is not None]
    tokens = [t.metrics.total_tokens for t in evaluated]
    sys_bytes = [t.metrics.system_prompt_bytes for t in evaluated if t.metrics.system_prompt_bytes > 0]
    turns = [t.metrics.turns for t in evaluated]
    tot_tools = sum(t.metrics.tool_calls for t in evaluated)
    err_tools = sum(t.metrics.tool_errors for t in evaluated)
    tot_edits = sum(t.metrics.edit_calls for t in evaluated)
    err_edits = sum(t.metrics.edit_errors for t in evaluated)

    breakdown: dict[str, int] = defaultdict(int)
    for t in trials:
        if t.failure_category.value != "none":
            breakdown[t.failure_category.value] += 1

    total_tokens_sum = sum(tokens)
    tokens_per_solved = round(total_tokens_sum / n_pass, 1) if n_pass > 0 and total_tokens_sum > 0 else None

    return CellStats(
        target_id=target_id,
        target_name=target_name,
        harness=first.harness,
        model=first.model,
        benchmark_id=benchmark_id,
        total_trials=total,
        evaluated_trials=n_eval,
        passed_trials=n_pass,
        model_failed_trials=len(model_failed),
        infra_error_trials=len(infra_errs),
        pass_rate=pass_rate,
        wilson_low=w_low,
        wilson_high=w_high,
        mean_at_k=mean_k,
        pass_at_1=p1,
        task_std=task_std,
        avg_duration_sec=round(sum(durations) / len(durations), 2) if durations else 0.0,
        p50_duration_sec=round(percentile(durations, 50), 2) if durations else 0.0,
        p95_duration_sec=round(percentile(durations, 95), 2) if durations else 0.0,
        avg_ttft_ms=round(sum(ttfts) / len(ttfts), 1) if ttfts else None,
        p50_ttft_ms=round(percentile(ttfts, 50), 1) if ttfts else None,
        p95_ttft_ms=round(percentile(ttfts, 95), 1) if ttfts else None,
        avg_tokens_per_sec=round(sum(tps) / len(tps), 2) if tps else None,
        avg_total_tokens=round(total_tokens_sum / len(tokens), 1) if tokens else 0.0,
        tokens_per_solved=tokens_per_solved,
        avg_system_prompt_bytes=round(sum(sys_bytes) / len(sys_bytes), 1) if sys_bytes else 0.0,
        avg_turns=round(sum(turns) / len(turns), 2) if turns else 0.0,
        tool_error_rate=round(err_tools / tot_tools, 4) if tot_tools > 0 else 0.0,
        edit_error_rate=round(err_edits / tot_edits, 4) if tot_edits > 0 else 0.0,
        total_cost_usd=round(sum(t.metrics.cost_usd for t in evaluated), 6),
        failure_breakdown=dict(sorted(breakdown.items())),
    )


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
            _aggregate_cell(
                target_id=tid,
                target_name=target_names.get(tid, tid),
                benchmark_id=bid,
                trials=group,
            )
        )

    overall: list[CellStats] = []
    for tid, group in sorted(by_target.items()):
        overall.append(
            _aggregate_cell(
                target_id=tid,
                target_name=target_names.get(tid, tid),
                benchmark_id="ALL",
                trials=group,
            )
        )

    # Paired McNemar significance across target pairs (per benchmark and ALL)
    pairwise: list[PairwiseComparison] = []
    target_ids = sorted(by_target.keys())
    benchmarks = sorted({t.benchmark_id for t in trials})
    scopes = [*benchmarks, "ALL"] if len(benchmarks) > 1 else benchmarks

    # Map (target_id, benchmark_id, task_id) -> majority/mean pass boolean on evaluated trials
    task_outcome: dict[tuple[str, str, str], bool] = {}
    grouped_outcome: dict[tuple[str, str, str], list[bool]] = defaultdict(list)
    for tr in trials:
        if tr.status in {TrialStatus.PASSED, TrialStatus.FAILED} and not tr.failure_category.is_infra:
            grouped_outcome[(tr.target_id, tr.benchmark_id, tr.task_id)].append(tr.status == TrialStatus.PASSED)
    for key, vals in grouped_outcome.items():
        task_outcome[key] = (sum(vals) / len(vals)) >= 0.5

    for scope in scopes:
        for ta, tb in combinations(target_ids, 2):
            shared: list[tuple[str, str]] = []
            for (tid, bid, task_id) in task_outcome:
                if tid != ta:
                    continue
                if scope != "ALL" and bid != scope:
                    continue
                if (tb, bid, task_id) in task_outcome:
                    shared.append((bid, task_id))
            if not shared:
                continue
            both_pass = a_only = b_only = both_fail = 0
            task_deltas: list[float] = []
            for bid, task_id in shared:
                pa = task_outcome[(ta, bid, task_id)]
                pb = task_outcome[(tb, bid, task_id)]
                task_deltas.append((1.0 if pa else 0.0) - (1.0 if pb else 0.0))
                if pa and pb:
                    both_pass += 1
                elif pa and not pb:
                    a_only += 1
                elif not pa and pb:
                    b_only += 1
                else:
                    both_fail += 1
            n = len(shared)
            ra = (both_pass + a_only) / n
            rb = (both_pass + b_only) / n
            pval = mcnemar_exact_p(a_only, b_only)
            ci_lo, ci_hi = paired_bootstrap_delta_ci(task_deltas)
            pairwise.append(
                PairwiseComparison(
                    target_a=ta,
                    target_b=tb,
                    benchmark_id=scope,
                    shared_tasks=n,
                    a_pass_rate=round(ra, 4),
                    b_pass_rate=round(rb, 4),
                    delta_pass_rate=round(ra - rb, 4),
                    delta_ci_low=ci_lo,
                    delta_ci_high=ci_hi,
                    both_pass=both_pass,
                    a_only_pass=a_only,
                    b_only_pass=b_only,
                    both_fail=both_fail,
                    mcnemar_p_value=pval,
                    significant_005=pval < 0.05,
                )
            )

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
        task_matrix=list(task_rows_map.values()),
    )
