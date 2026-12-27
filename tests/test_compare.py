"""Statistics, cross-run data identity, shared charts and offline reports."""

import json
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from ez_bench.analysis.charts import summary_charts
from ez_bench.analysis.compare import compare_runs
from ez_bench.cli import app as cli
from ez_bench.config import BenchPaths
from ez_bench.models import FailureCategory, RunRecord, TargetSpec, TrialMetrics, TrialRecord, TrialStatus
from ez_bench.report import render_comparison_report, render_static_html_report
from ez_bench.server import create_app
from ez_bench.stats import build_comparison_matrix
from ez_bench.storage import BenchStore


def sample(rid, tid="pi", task="test", success=True, rep=0, benchmark="ez-sanity", digest="sha256:1"):
    return TrialRecord(
        id=f"{rid}-{tid}-{benchmark}-{task}-{rep}",
        run_id=rid,
        target_id=tid,
        harness="pi",
        model="demo/model",
        metrics_version=2,
        benchmark_id=benchmark,
        dataset_version="1.0",
        task_id=task,
        task_checksum=digest,
        repeat_index=rep,
        effective_timeout_sec=300,
        network_policy="offline",
        telemetry_status="complete",
        status=TrialStatus.PASSED if success else TrialStatus.FAILED,
        failure_category="none" if success else "model_test_fail",
        metrics=TrialMetrics(
            duration_sec=10,
            ttft_ms=125,
            tokens_per_sec=12,
            usage_samples=1,
            measured_requests=1,
            ttft_samples=1,
            total_tokens=50,
            input_tokens=30,
            output_tokens=10,
            cached_tokens=10,
            turns=1,
            tool_calls=2,
            passed=success,
        ),
    )


def record(rid, tid="pi", day=1, **kw):
    return RunRecord(
        id=rid,
        name="실행 " + rid,
        preset="sanity",
        metrics_version=2,
        benchmarks=["ez-sanity"],
        status="completed",
        target_ids=[tid],
        created_at=f"2026-01-{day:02d}T00:00:00+00:00",
        targets_snapshot=[
            TargetSpec(
                id=tid,
                name="타깃 " + tid,
                harness="pi",
                model="demo/model",
                executable="/private/profile/program",
                api_key_env="PRIVATE_SERVICE_KEY",
            )
        ],
        **kw,
    )


@pytest.fixture
def store():
    db = BenchStore(BenchPaths.resolve())
    yield db
    db.close()


def test_repeated_task_means_and_separate_benchmarks():
    r = record("r1", repeats=2)
    trials = [
        sample(r.id, "a", success=True),
        sample(r.id, "a", success=False, rep=1),
        sample(r.id, "b", success=True),
        sample(r.id, "b", success=True, rep=1),
    ]
    pair = build_comparison_matrix(r, trials).pairwise[0]
    assert pair.repeated and pair.delta_pass_rate == -0.5
    assert pair.mcnemar_p_value is None and pair.a_only_pass is None
    assert pair.delta_ci_low is None
    trials.extend([sample(r.id, "a", benchmark="b"), sample(r.id, "b", benchmark="b", success=False)])
    matrix = build_comparison_matrix(r, trials)
    assert matrix.overall_by_target[0].mean_at_k == 0.75
    overall = next(p for p in matrix.pairwise if p.benchmark_id == "ALL")
    assert overall.shared_tasks == 2 and overall.delta_pass_rate == 0.25
    assert overall.delta_ci_low <= 0.25 <= overall.delta_ci_high


def test_no_measurement_is_not_zero_and_quality_is_independent():
    r = record("run1")
    good = sample(r.id)
    missing = sample(r.id, task="missing", success=False)
    missing.metrics = TrialMetrics(duration_sec=20)
    missing.telemetry_status = "partial"
    infra = sample(r.id, task="error", success=False)
    infra.status = TrialStatus.INFRA_ERROR
    infra.failure_category = FailureCategory.INFRA_RATE_LIMIT
    infra.metrics = TrialMetrics(http_requests=2, http_429_count=2, http_retries=1)
    cell = build_comparison_matrix(r, [infra]).overall_by_target[0]
    assert cell.pass_rate is cell.avg_system_prompt_bytes is cell.tool_error_rate is None
    cell = build_comparison_matrix(r, [good, missing, infra]).overall_by_target[0]
    assert cell.pass_rate == 0.5 and cell.efficiency_trials == 2 and cell.usage_trials == 1
    assert cell.avg_total_tokens == 50 and cell.avg_input_tokens == 30 and cell.avg_duration_sec == 15
    assert cell.avg_system_prompt_bytes == 0 and cell.edit_error_rate is None and cell.tool_error_rate == 0
    assert cell.tokens_per_solved is None
    r.guardrails.strict_metering = True
    cell = build_comparison_matrix(r, [good, missing, infra]).overall_by_target[0]
    assert cell.efficiency_trials == cell.complete_trials == 1 and cell.pass_rate == 0.5
    assert cell.tokens_per_solved == 50 and cell.avg_duration_sec == 10 and cell.http_429_count == 2
    assert cell.http_retries == 1 and cell.infra_error_trials == 1
    good.metrics.ttft_samples = 0
    assert build_comparison_matrix(r, [good]).overall_by_target[0].efficiency_trials == 0


def seed(store):
    a = record("before")
    b = record("after", "new:pi", 2, profile_mode="user")
    for r in (a, b):
        store.create_run(r)
        rows = []
        for n in range(7):
            t = sample(r.id, r.target_ids[0], task=f"task{n}", success=n > 0 or r == b)
            if r == a:
                if n == 3:
                    t.task_checksum = None
                if n == 4:
                    t.task_checksum = "sha256:changed"
                if n == 5:
                    t.dataset_version = "2.0"
                if n == 6:
                    t.status = TrialStatus.INFRA_ERROR
                    t.failure_category = FailureCategory.INFRA_VERIFIER
            else:
                t.effective_timeout_sec = 900
            rows.append(t)
        store.bulk_create_trials(rows)
        store.recompute_run_counts(r.id)
    return ["before:pi", "after:new:pi"]


def test_comparison_uses_intersection_and_changes(store):
    picks = seed(store)
    res = compare_runs(store, ["after", "before"], picks=picks)
    assert res.run_ids == ["before", "after"]
    assert "ez-sanity@1.0" in res.points[0].datasets
    assert res.common_tasks == 3 and res.union_tasks == 7
    assert res.exclusions == {"unknown_checksum": 1, "data_mismatch": 2, "not_evaluated": 1}
    assert res.points[1].delta.delta_pass_rate == 0.3333 and res.points[1].delta.a_only_pass == 1
    assert res.points[1].reference == "before"
    assert "프로필" in res.changes and "과제별 시간 한도" in res.changes
    assert res.points[0].series == res.points[1].series
    assert "/private/profile" not in res.model_dump_json()
    with pytest.raises(ValueError):
        compare_runs(store, ["before", "before"])
    with pytest.raises(ValueError):
        compare_runs(store, ["after", "before"], picks=["before:pi"])
    with pytest.raises(ValueError):
        compare_runs(store, ["after", "before"], benchmark_id="other")
    assert not compare_runs(store, ["after", "before"]).points[1].delta


@pytest.mark.parametrize("mismatch", ["source", "origin"])
def test_different_modes_and_non_independent_runs_block_deltas(store, mismatch):
    a = record("r1")
    b = record(
        "r2", day=2, **({"reanalysis_of": a.id} if mismatch == "origin" else {"execution_mode": "mock"})
    )
    for r in (a, b):
        store.create_run(r)
        store.bulk_create_trials([sample(r.id)])
    res = compare_runs(store, [a.id, b.id])
    assert not res.common_tasks and not res.points[1].delta
    assert res.warnings and res.points[1].overall.pass_rate == 1


def test_cli_api_and_rendered_report_agree(tmp_path):
    app = create_app()
    with TestClient(app) as client:
        picks = seed(app.state.store)
        params = [
            ("run_id", "before"),
            ("run_id", "after"),
            ("charts", "true"),
            *[("pick", p) for p in picks],
        ]
        out = client.get("/api/compare-runs", params=params)
        assert out.status_code == 200
        api = out.json()
        assert len(api.pop("charts")) == 6
        assert client.get("/api/compare-runs?run_ids=before,after").is_success
        assert client.get("/api/compare-runs?run_id=after").status_code == 400
        assert client.get("/api/compare-runs?run_id=after&run_id=missing").status_code == 400
        runner = CliRunner()
        args = ["--pick", picks[0], "--pick", picks[1]]
        result = runner.invoke(cli, ["compare", "before", "after", *args])
        assert result.exit_code == 0
        assert json.loads(result.stdout) == api
        output = tmp_path / "comparison.html"
        result = runner.invoke(cli, ["report", "before", "--compare", "after", *args, "-o", str(output)])
        assert result.exit_code == 0
        data = client.get("/api/compare-runs/report.html", params=params).text
        assert output.read_text() == data and "https://" not in data and "공통 과제" in data and "—" in data
        assert data.count("<svg") == 6
        assert (
            render_comparison_report(compare_runs(app.state.store, ["before", "after"], picks=picks)) == data
        )
        assert len(client.get("/api/runs/before/matrix?charts=true").json()["charts"]) == 7


def test_escaped_local_svg_and_private_metadata():
    r = record("r")
    r.name = "</script><img src=x> & token=hidden-value"
    r.targets_snapshot[0].name = '<a> "quoted" & </text>'
    trials = [sample(r.id)]
    matrix = build_comparison_matrix(r, trials)
    charts = summary_charts(matrix.overall_by_target)
    doc = render_static_html_report(r, matrix, trials)
    assert len(charts) == 7 and doc.count("<svg") == 7
    assert all(
        s not in doc for s in ("<img", "hidden-value", "/private/profile", "PRIVATE_SERVICE_KEY", "https://")
    )
    assert "script-src" not in doc and "default-src 'none'" in doc
    for chart in charts:
        assert chart.svg() in doc
        assert ElementTree.fromstring(chart.svg()).tag == "svg"


def test_adapter_history_distinguishes_missing_version_and_option_changes(store):
    from ez_bench.adapters.harness import adapter_snapshot

    for day in range(1, 5):
        run = record(f"r{day}", day=day)
        t = run.targets_snapshot[0]
        if day > 1:
            t.adapter_snapshot = adapter_snapshot(
                t, profile=run.profile_mode, pinned=True, thinking=None, proxy=day != 4, offline=False
            )
            t.adapter_snapshot.version = 1 if day == 2 else 2
        store.create_run(run)
        store.upsert_trial(sample(run.id))
    missing = compare_runs(store, ["r1", "r2"])
    assert "어댑터 기록 유무" in missing.changes and "어댑터 버전" not in missing.changes
    assert store.get_run("r1").targets_snapshot[0].adapter_snapshot is None
    versions = compare_runs(store, ["r2", "r3"])
    assert "어댑터 버전" in versions.changes and "어댑터 옵션" not in versions.changes
    options = compare_runs(store, ["r3", "r4"])
    assert "어댑터 옵션" in options.changes and "어댑터 버전" not in options.changes
    assert "--no-session" in render_comparison_report(options)


def test_repeat_balance_mcnemar_and_disagreement(store):
    a = record("first", repeats=3)
    b = record("next", day=2, repeats=3)
    for r in (a, b):
        store.create_run(r)
        for task in ("stable", "partial", "mixed"):
            for i in range(3):
                tr = sample(r.id, task=task, rep=i, success=task != "mixed" or i == 0)
                if task == "partial" and r is a and i:
                    tr.status = TrialStatus.INFRA_ERROR
                    tr.failure_category = FailureCategory.INFRA_RATE_LIMIT
                store.upsert_trial(tr)
    all_rows = compare_runs(store, [a.id, b.id])
    assert all_rows.common_tasks == 3 and all_rows.balanced_tasks == 2
    fair = compare_runs(store, [a.id, b.id], require_complete=True)
    assert fair.common_tasks == 2 and fair.exclusions == {"incomplete_repeats": 1}
    cell = fair.points[0].overall
    assert cell.evaluated_tasks == 3 and cell.complete_tasks == 2
    assert cell.pass_at_k == 1 and cell.pass_all_k == cell.consistency == 0.5
    assert fair.points[1].delta.holm_p_value is None
    b.repeats = 2
    store.save_run(b)
    assert compare_runs(store, [a.id, b.id], require_complete=True).common_tasks == 0


def test_holm_and_repeat_index_validation():
    r = record("a")
    rows = [
        sample("a", t, task=str(i), success=(t == "a" or (t == "b" and i < 2)))
        for t in ("a", "b", "c")
        for i in range(8)
    ]
    m = build_comparison_matrix(r, rows)
    best = min(m.pairwise, key=lambda p: p.mcnemar_p_value)
    assert abs(best.holm_p_value - 3 / 128) < 0.000003
    assert best.win_rate == 1 and len(best.improved) == 8 and best.regressed == []
    r.repeats = 2
    m = build_comparison_matrix(r, rows + rows)
    assert m.balanced_pairwise == [] and m.cells[0].pass_at_k is None


def test_paired_rates_distinguish_baseline_and_unavailable():
    rows = [sample("r", "a", task=str(i), success=i < 2) for i in range(4)]
    rows += [sample("r", "b", task=str(i), success=i == 2) for i in range(4)]
    pair = build_comparison_matrix(record("r"), rows).pairwise[0]
    assert pair.regression_rate == 1
    assert pair.recovery_rate == 0.6667
    assert pair.win_rate == 0.5


def test_pinned_reference_and_annotation_persistence(store):
    early, late = record("early"), record("late", day=2)
    for r in (early, late):
        store.create_run(r)
        store.upsert_trial(sample(r.id, success=r is late))
    store.annotate(early.id, baseline=True)
    store.annotate(late.id, tags=["local", "local"], favorite=True, notes="first batch", baseline=True)
    store.save_run(late)
    assert not store.get_run("early").baseline
    assert store.get_run("late").baseline
    assert store.search_runs(q="first batch", tag="local", favorite=True)[1] == 1
    assert store.search_runs(q="demo/model")[1] == 2
    assert store.search_runs(q="2026-01-02")[1] == 1
    result = compare_runs(store, ["early", "late"])
    assert result.points[0].reference == "late"
    assert result.points[0].delta.delta_pass_rate == -1
    assert result.points[1].delta is None
    assert store.progress("late")["total_tokens"] == 50
