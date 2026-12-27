"""Independent public result contract. No live profiles, models or Daemon."""

import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from ez_bench.analysis.latest import latest_results
from ez_bench.cli import app as cli
from ez_bench.config import BenchPaths
from ez_bench.models import RunRecord, TargetSpec, TrialMetrics, TrialRecord
from ez_bench.server import create_app

ENDPOINT = "/api/v1/results/latest"
MODEL = "lab/테스트 모델/A+#"
KEYS = set(
    """run_id finished_at provider_id harness model thinking profile benchmark_id dataset_version
task_count repeats pin_single_model timeout_policy strict_metering provider_version harness_versions
version_status passed_trials evaluated_trials infra_error_trials pass_rate wilson_low wilson_high avg_ttft_ms
avg_tokens_per_sec tokens_per_solved avg_duration_sec tool_error_rate edit_error_rate complete_trials
proxy_complete_trials harness_complete_trials termination_counts warnings""".split()
)


@pytest.fixture
def api(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("results must not discover targets or connect to ez-code")

    monkeypatch.setattr("ez_bench.server.discover_all_targets", unexpected)
    monkeypatch.setattr("ez_bench.integrations.ez_code.client.EzCodeClient.__init__", unexpected)
    app = create_app()
    with TestClient(app) as client:
        yield client, app.state.store


def seed(
    store,
    rid,
    *,
    harness="pi",
    provider="lab-pi",
    version="1.2.3",
    reported=("0.0.0",),
    thinking=None,
    profile="stock",
    dataset="1.0",
    models=(MODEL,),
    invalid=False,
    **extra,
):
    targets = [
        TargetSpec(
            id=f"ticket@{model}",
            name="private",
            harness=harness,
            model=model,
            available_models=list(models),
            ez_code_provider_id=provider,
            thinking_level=thinking,
            provider_version=version,
            profile_dir="/private",
            extra_args=["private"],
        )
        for model in models
    ]
    store.create_run(
        RunRecord(
            **dict(
                dict(
                    id=rid,
                    name="private",
                    status="completed",
                    preset="sanity",
                    metrics_version=2,
                    benchmarks=["ez-sanity"],
                    target_ids=[t.id for t in targets],
                    targets_snapshot=targets,
                    guardrails={"strict_metering": True},
                    profile_mode=profile,
                    finished_at="2026-01-01T00:00:00+00:00",
                ),
                **extra,
            )
        )
    )
    for i, target in enumerate(targets):
        for j, actual in enumerate(reported):
            store.upsert_trial(
                TrialRecord(
                    id=f"{rid}-{i}-{j}",
                    run_id=rid,
                    target_id=target.id,
                    model=target.model,
                    harness=harness,
                    metrics_version=2,
                    harness_version=actual,
                    attempt=1,
                    benchmark_id="ez-sanity",
                    task_id=f"task-{j}",
                    dataset_version=dataset,
                    status="infra_error" if invalid else "passed",
                    failure_category="infra_verifier" if invalid else "none",
                    telemetry_status="partial" if invalid else "complete",
                    termination_reason="RewardFileNotFoundError" if invalid else "completed",
                    verifier_status="invalid" if invalid else "valid",
                    verifier_output="CMake build failed" if invalid else "private",
                    diff_excerpt="private",
                    warnings=["private"],
                    last_output="private",
                    metrics=TrialMetrics(
                        passed=not invalid,
                        reward=float(not invalid),
                        duration_sec=8,
                        turns=2,
                        completed_turns=2,
                        ttft_ms=17,
                        tokens_per_sec=12.5,
                        usage_samples=2,
                        usage_source="proxy",
                        total_tokens=55,
                        http_requests=2,
                        measured_requests=2,
                        ttft_samples=2,
                        tool_calls=2,
                        tool_errors=1,
                    ),
                )
            )


def test_filters_and_cli(api):
    client, store = api
    seed(store, "stock", models=(MODEL, "lab/테스트 모델/A"))
    seed(store, "high", thinking="high")
    seed(store, "user", profile="user")
    params = dict(
        provider_id="lab-pi",
        harness="pi",
        model=MODEL,
        thinking="high",
        profile="stock",
        benchmark_id="ez-sanity",
    )
    data = client.get(ENDPOINT, params=params).json()
    assert data["api_version"] == 1
    (row,) = data["results"]
    assert set(row) == KEYS and row["run_id"] == "high" and row["model"] == MODEL
    assert row["version_status"] == "unknown" and row["harness_versions"] == ["0.0.0"]
    assert row["warnings"] == ["small_sample", "version_unknown"]
    assert row["tool_error_rate"] == 0.5 and row["edit_error_rate"] is None
    assert row["avg_ttft_ms"] == 17 and row["tokens_per_solved"] == 55
    args = [v for k, value in params.items() for v in ("--" + k.replace("_", "-"), value)]
    out = CliRunner().invoke(cli, ["results", "latest", *args])
    assert out.exit_code == 0 and json.loads(out.stdout) == data
    assert "private" not in out.stdout and "ticket" not in out.stdout
    rows = client.get(ENDPOINT).json()["results"]
    assert len(rows) == 2 and all(
        r["run_id"] == "stock" and r["thinking"] is None and r["task_count"] == 1 for r in rows
    )
    assert client.get(ENDPOINT, params={"thinking": ""}).json()["results"] == rows
    assert client.get(ENDPOINT, params={"profile": "user"}).json()["results"][0]["run_id"] == "user"
    for name, value in dict(
        provider_id="lab", harness="omp", model=MODEL.lower(), thinking="low", benchmark_id="other"
    ).items():
        assert client.get(ENDPOINT, params={**params, name: value}).json() == {
            "api_version": 1,
            "results": [],
        }
    for bad in ({"harness": "other"}, {"profile": "default"}):
        assert client.get(ENDPOINT, params=bad).status_code == 422


def test_latest_invalid_survives_version_and_deletion(api):
    client, store = api
    seed(store, "prior", finished_at="2025-12-31T00:00:00+00:00")
    seed(store, "a")
    seed(store, "b", invalid=True)
    seed(store, "c", execution_mode="mock")
    seed(store, "d", status="cancelled")
    seed(store, "e", reanalysis_of="b")
    seed(store, "f", metrics_version=1)
    seed(store, "g", status="running")
    seed(store, "h", finished_at=None)
    seed(store, "i", execution_mode="ez_code_daemon")
    before = store.get_trial("b-0-0")
    (row,) = client.get(ENDPOINT).json()["results"]
    assert row["run_id"] == "b" and row["pass_rate"] is row["avg_ttft_ms"] is row["wilson_low"] is None
    assert row["infra_error_trials"] == 1 and not row["evaluated_trials"]
    assert row["proxy_complete_trials"] == row["harness_complete_trials"] == 1
    assert {"verifier_invalid", "build_failed"} <= set(row["warnings"])
    assert row["termination_counts"] == {"unknown": 1}
    assert store.get_trial("b-0-0") == before and before.diagnostics is None
    store.delete_finished_run("b")
    assert client.get(ENDPOINT).json()["results"][0]["run_id"] == "a"
    seed(store, "v", version="2.0.0")
    seed(store, "dataset", dataset="2.0")
    assert {r["run_id"] for r in client.get(ENDPOINT).json()["results"]} == {"a", "v", "dataset"}


def test_version_groups_and_safe_codes(api):
    client, store = api
    seed(store, "one", provider=None, version=None, reported=("1.0.0",))
    seed(store, "two", provider=None, version=None, reported=("2.0.0",))
    seed(store, "omp", harness="omp", reported=("omp/1.2.3",))
    seed(store, "mixed", reported=("0.0.0", "1.2.3", "1.2.4"))
    seed(store, "oc", harness="opencode", reported=("OpenCode v1.2.3", "v1.2.3"))
    first, second = store.list_trials("oc")
    first.termination_reason = "nonzero_exit"
    first.telemetry_status = "partial"
    first.warnings = ["Cancelled a request for input this run cannot answer: Web Search"]
    second.termination_reason = "private"
    for t in (first, second):
        store.upsert_trial(t)
    rows = {r["run_id"]: r for r in client.get(ENDPOINT).json()["results"]}
    assert len(rows) == 5 and rows["one"]["provider_id"] is rows["two"]["provider_id"] is None
    assert rows["mixed"]["version_status"] == "mismatch" and "version_mismatch" in rows["mixed"]["warnings"]
    assert rows["omp"]["version_status"] == "match" and rows["omp"]["harness_versions"] == ["1.2.3"]
    oc = rows["oc"]
    assert oc["version_status"] == "match" and oc["harness_versions"] == ["1.2.3"]
    assert oc["passed_trials"] == oc["proxy_complete_trials"] == 2 and oc["complete_trials"] == 1
    assert oc["termination_counts"] == {"nonzero_exit": 1, "unknown": 1}
    assert {"nonzero_exit", "input_required", "partial_harness"} <= set(oc["warnings"])
    assert "private" not in str(rows)


def test_no_db_created():
    path = BenchPaths.resolve().db_path
    assert latest_results(path) == {"api_version": 1, "results": []}
    assert not path.exists()


def test_only_latest_group_payload_loaded_and_codes_whitelisted(api, monkeypatch):
    from ez_bench.telemetry.diagnostics import diagnose_saved

    client, store = api
    seed(store, "older")
    seed(store, "winner", finished_at="2026-02-01T00:00:00+00:00", reported=("omp/1.2.3",), harness="omp")
    seed(store, "loser", reported=("omp/1.2.3",), harness="omp")
    t = store.get_trial("winner-0-0")
    t.diff_excerpt = t.verifier_output = "long-private-data" * 2000
    t.diagnostics = diagnose_saved(t, "1.2.3")
    t.diagnostics.warning_codes.append("private")
    t.diagnostics.agent_termination = "private"
    store.upsert_trial(t)
    original = TrialRecord.model_validate_json
    loaded = []

    def check(payload):
        assert "long-private-data" not in payload
        record = original(payload)
        loaded.append(record.run_id)
        return record

    monkeypatch.setattr(TrialRecord, "model_validate_json", check)
    (row,) = client.get(ENDPOINT, params={"harness": "omp"}).json()["results"]
    assert loaded == ["winner"] and "private" not in str(row)
    assert row["termination_counts"] == {"unknown": 1}


def test_live_events_do_not_recompute_completed_result(api, monkeypatch):
    from ez_bench.analysis import latest

    client, store = api
    seed(store, "finished")
    seed(store, "active", status="running")
    before = client.get(ENDPOINT).json()
    assert before["results"]

    def unexpected(*args, **kwargs):
        raise AssertionError("unchanged results must stay cached")

    monkeypatch.setattr(latest, "summarize", unexpected)
    store.append_event("active", "trial_stage", "progress")
    store.update_trial_stage("active-0-0", "agent-start", "2026-01-05T00:00:00Z")
    assert client.get(ENDPOINT).json() == before
