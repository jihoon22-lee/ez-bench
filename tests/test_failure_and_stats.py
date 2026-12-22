"""Tests for failure taxonomy classifier, Wilson CI, pass@k, exact McNemar test, and HTML report."""

from __future__ import annotations

from ez_bench.failure_classifier import classify_trial_failure
from ez_bench.models import (
    FailureCategory,
    HarnessKind,
    RunRecord,
    TargetSpec,
    TrialMetrics,
    TrialRecord,
    TrialStatus,
)
from ez_bench.report import render_static_html_report
from ez_bench.stats import build_comparison_matrix, mcnemar_exact_p, pass_at_k, wilson_interval


def test_failure_classifier_separates_infra_from_model() -> None:
    cat, _ = classify_trial_failure(passed=False, metrics=TrialMetrics(http_429_count=2), error_text="429 rate limit")
    assert cat == FailureCategory.INFRA_RATE_LIMIT
    assert cat.is_infra

    cat, _ = classify_trial_failure(passed=False, metrics=TrialMetrics(), error_text="GLIBC_2.38 not found")
    assert cat == FailureCategory.INFRA_CONTAINER
    assert cat.is_infra

    cat, _ = classify_trial_failure(passed=False, metrics=TrialMetrics(turns=60), max_turns=60)
    assert cat == FailureCategory.MODEL_LOOP
    assert cat.is_model

    cat, _ = classify_trial_failure(
        passed=False, metrics=TrialMetrics(edit_calls=4, edit_errors=3), verifier_ran=True
    )
    assert cat == FailureCategory.MODEL_EDIT_ERROR

    cat, _ = classify_trial_failure(passed=False, metrics=TrialMetrics(), verifier_ran=True, verifier_output="1 failed")
    assert cat == FailureCategory.MODEL_TEST_FAIL


def test_stats_wilson_passk_mcnemar_and_zero_cdn_report() -> None:
    lo, hi = wilson_interval(80, 100)
    assert 0.70 < lo < 0.74
    assert 0.85 < hi < 0.89

    assert round(pass_at_k(3, 1, 1), 4) == round(1 / 3, 4)
    assert pass_at_k(3, 3, 1) == 1.0
    assert mcnemar_exact_p(10, 0) < 0.005
    assert mcnemar_exact_p(5, 5) == 1.0

    run = RunRecord(
        id="run-stat",
        name="Stat Test",
        preset="balanced",
        benchmarks=["terminal-bench"],
        target_ids=["ta", "tb"],
        targets_snapshot=[
            TargetSpec(id="ta", name="OMP · PICS", harness=HarnessKind.OMP, model="pics/PICS LLM"),
            TargetSpec(id="tb", name="Pi · PICS", harness=HarnessKind.PI, model="pics/PICS LLM"),
        ],
    )
    trials: list[TrialRecord] = []
    for i in range(12):
        # ta passes 11/12, tb passes 2/12 -> significant difference
        trials.append(
            TrialRecord(
                id=f"ta-{i}",
                run_id=run.id,
                target_id="ta",
                harness=HarnessKind.OMP,
                model="pics/PICS LLM",
                benchmark_id="terminal-bench",
                task_id=f"t-{i}",
                status=TrialStatus.PASSED if i < 11 else TrialStatus.FAILED,
                metrics=TrialMetrics(passed=i < 11, duration_sec=10.0, system_prompt_bytes=12_000, total_tokens=5000),
            )
        )
        trials.append(
            TrialRecord(
                id=f"tb-{i}",
                run_id=run.id,
                target_id="tb",
                harness=HarnessKind.PI,
                model="pics/PICS LLM",
                benchmark_id="terminal-bench",
                task_id=f"t-{i}",
                status=TrialStatus.PASSED if i < 2 else TrialStatus.FAILED,
                metrics=TrialMetrics(passed=i < 2, duration_sec=8.0, system_prompt_bytes=4_000, total_tokens=3000),
            )
        )

    matrix = build_comparison_matrix(run, trials)
    assert len(matrix.overall_by_target) == 2
    assert len(matrix.pairwise) == 1
    assert matrix.pairwise[0].significant_005 is True
    assert matrix.pairwise[0].a_only_pass == 9
    assert matrix.pairwise[0].b_only_pass == 0

    html_doc = render_static_html_report(run, matrix, trials)
    assert "OMP · PICS" in html_doc
    assert "https://" not in html_doc  # zero external CDN links
