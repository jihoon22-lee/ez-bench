"""Sanitized event shapes from all three harnesses and interrupted Harbor trials."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from ez_bench.analysis.replay import reanalyze
from ez_bench.cli import app as cli
from ez_bench.config import BenchPaths
from ez_bench.failure_classifier import classify_trial_failure
from ez_bench.models import (
    FailureCategory,
    HarnessKind,
    RunRecord,
    RunStatus,
    TargetSpec,
    TrialMetrics,
    TrialRecord,
    TrialStatus,
)
from ez_bench.redaction import redact_obj
from ez_bench.report import render_static_html_report
from ez_bench.server import create_app
from ez_bench.stats import build_comparison_matrix, complete_metering
from ez_bench.storage import BenchStore
from ez_bench.telemetry.parser import parse_harness_jsonl
from ez_bench.telemetry.result import finalize_trial, publish_evidence


def stream(events):
    return "\n".join(map(json.dumps, events))


def trial():
    return TrialRecord(
        id="tr1",
        run_id="run1",
        target_id="test",
        harness="opencode",
        model="provider/model",
        benchmark_id="ez-sanity",
        task_id="task",
        attempt=1,
        status="failed",
    )


def write_log(tmp_path):
    (tmp_path / "agent").mkdir(parents=True)
    (tmp_path / "agent/ez-bench-stream.jsonl").write_text(
        stream(
            [
                {"type": "step_start", "part": {"type": "step-start"}},
                {
                    "type": "tool_use",
                    "part": {"type": "tool", "tool": "edit", "state": {"status": "completed"}},
                },
                {
                    "type": "step_finish",
                    "part": {
                        "type": "step-finish",
                        "tokens": {"input": 10, "output": 15, "cache": {"read": 9}},
                    },
                },
                {"type": "step_start", "part": {"type": "step-start"}},
                {"type": "text", "part": {"text": "remaining work: Bearer abc123456789"}},
            ]
        )
        + '\n{"type":"partial'
    )


@pytest.mark.parametrize("harness", [HarnessKind.PI, HarnessKind.OMP])
def test_single_usage_per_assistant_response_and_partial_tool(harness):
    msg = {"role": "assistant", "usage": {"input": 10, "output": 2, "cacheRead": 4}}
    events = [
        {"type": "turn_start"},
        {"type": "message_start"},
        {"type": "message_update", "usage": {"input": 20}},
        {"type": "message_end", "message": msg},
        {"type": "message_start"},
        {"type": "tool_execution_end", "toolName": "edit", "toolCallId": "one", "isError": True},
        {"type": "tool_result", "toolName": "edit", "toolCallId": "one"},
        {"type": "turn_end", "message": msg},
        {"type": "turn_start"},
        {"type": "turn_end", "message": msg},
        {"type": "turn_start"},
        {"type": "tool_execution_start", "toolName": "bash"},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "last"}},
    ]
    tel = parse_harness_jsonl(stream(events), harness)
    assert (tel.turns, tel.completed_turns, tel.usage_samples) == (3, 2, 2)
    assert (tel.tool_calls, tel.tool_errors, tel.edit_errors) == (1, 1, 1)
    assert (tel.input_tokens, tel.output_tokens, tel.cached_tokens) == (20, 4, 8)
    assert tel.last_tool == "bash" and tel.last_output == "last"


@pytest.mark.parametrize("reward", [1, 0])
def test_timeout_and_verifier_are_orthogonal(tmp_path, reward):
    write_log(tmp_path)
    t = trial()
    result = {
        "exception_info": {"exception_type": "AgentTimeoutError"},
        "verifier_result": {"rewards": {"reward": reward}},
    }
    events = finalize_trial(t, tmp_path, result, duration=610, max_turns=60)
    assert t.status == (TrialStatus.PASSED if reward else TrialStatus.FAILED)
    assert t.termination_reason == "agent_timeout" and t.telemetry_status == "partial"
    assert t.metrics.turns == 2 and t.metrics.completed_turns == 1
    assert t.metrics.total_tokens == 34 and t.last_tool == "edit"
    assert "abc123456789" not in json.dumps(events) + t.last_output
    assert len(events) > 1


def test_invalid_verifier_and_nonzero(tmp_path):
    write_log(tmp_path)
    verifier = tmp_path / "verifier"
    verifier.mkdir()
    (verifier / "test-stdout.txt").write_text("uvx: command not found")
    record = trial()
    result = {
        "exception_info": {"exception_type": "NonZeroAgentExitCodeError"},
        "verifier_result": {"rewards": {"reward": 0}},
    }
    finalize_trial(record, tmp_path, result, duration=188, max_turns=60)
    assert record.failure_category == FailureCategory.INFRA_VERIFIER
    assert record.termination_reason == "nonzero_exit" and record.verifier_status == "invalid"
    assert (
        classify_trial_failure(
            passed=False,
            metrics=TrialMetrics(http_429_count=1),
            verifier_ran=True,
            error_text="429 lines processed",
        )[0]
        == FailureCategory.MODEL_TEST_FAIL
    )


def test_metrics_redacted_selectively():
    data = redact_obj(
        {
            "token": "private",
            "input_tokens": 56,
            "tokens": {"input": 30, "output": 5},
            "api_key_env": "UPSTREAM_API_KEY",
            "secret": "never",
        }
    )
    assert data["token"] == data["secret"] == "[REDACTED]"
    assert (
        data["input_tokens"] == 56
        and data["tokens"]["input"] == 30
        and data["api_key_env"] == "UPSTREAM_API_KEY"
    )


def test_reanalysis_is_independent(tmp_path: Path):
    store = BenchStore(BenchPaths.resolve(data_dir=tmp_path / "data", config_dir=tmp_path / "config"))
    store.create_run(
        RunRecord(
            id="run1",
            name="Test",
            preset="sanity",
            benchmarks=["ez-sanity"],
            target_ids=["test"],
            status=RunStatus.RUNNING,
        )
    )
    store.upsert_trial(trial())
    with pytest.raises(ValueError):
        reanalyze(store, "run1")
    with store.run_lock("run1"):
        assert store.mark_interrupted_runs_paused() == 0
    source = store.get_run("run1")
    source.status = RunStatus.COMPLETED
    store.save_run(source)
    folder = store.paths.trials_dir / "run1/tr1"
    write_log(folder)
    (folder / "result.json").write_text(json.dumps({"verifier_result": {"rewards": {"reward": 1}}}))
    result = reanalyze(store, "run1")
    assert result.reanalysis_of == "run1" and result.metrics_version == 2
    assert store.get_trial("tr1").metrics.turns == 0
    new = store.list_trials(result.id)[0]
    assert new.metrics.turns == 2 and result.passed_trials == 1
    assert store.read_trace_events(result.id, new.id, offset=1, limit=1)[0]["tool"] == "edit"
    store.close()


def test_attempts_and_pagination(tmp_path):
    store = BenchStore(BenchPaths.resolve())
    store.create_run(
        RunRecord(id="run1", name="Test", preset="sanity", benchmarks=["ez-sanity"], target_ids=["test"])
    )
    t = trial()
    store.upsert_trial(t)
    store.write_trace_events(t.run_id, t.id, [{"seq": i} for i in range(801)], attempt=1)
    t.attempt = 2
    t.status = TrialStatus.PASSED
    store.upsert_trial(t)
    store.write_trace_events(t.run_id, t.id, [{"seq": 9}], attempt=2)
    assert [r.status for r in store.attempts(t.id)] == ["failed", "passed"]
    assert store.read_trace_events(t.run_id, t.id, attempt=1, offset=800) == [{"seq": 800}]
    assert store.read_trace_events(t.run_id, t.id) == [{"seq": 9}]
    store.close()


def test_diagnostics_are_not_failures_and_names_do_not_disclose_tokens(tmp_path):
    write_log(tmp_path)
    with (tmp_path / "agent/ez-bench-stream.jsonl").open("a") as fh:
        fh.write("\nerror-free: https://example.invalid/?token=private\n")
    t = trial()
    events = finalize_trial(
        t, tmp_path, {"verifier_result": {"rewards": {"reward": 1}}}, duration=1, max_turns=60
    )
    assert t.termination_reason == "completed" and "private" not in json.dumps(events)
    assert "private" not in json.dumps(
        redact_obj({"tokens": {"input": "private", "cache": {"read": "private"}}})
    )


def test_interactive_tool_and_verifier_setup_are_both_preserved(tmp_path):
    write_log(tmp_path)
    with (tmp_path / "agent/ez-bench-stream.jsonl").open("a") as fh:
        fh.write(
            '\n{"type":"error","message":"Cancelled a request for input this run cannot answer: Web Search"}\n'
        )
    verifier = tmp_path / "verifier"
    verifier.mkdir(exist_ok=True)
    out = verifier / "test-stdout.txt"
    out.write_text("Preparing environment\nE: dpkg was interrupted\n")
    t = trial()
    finalize_trial(
        t,
        tmp_path,
        {
            "exception_info": {"exception_type": "NonZeroAgentExitCodeError"},
            "verifier_result": {"rewards": {"reward": 0}},
        },
        duration=10,
        max_turns=60,
    )
    assert t.termination_reason == "nonzero_exit" and t.failure_category.value == "infra_verifier"
    assert "dpkg was interrupted" in t.failure_reason and any("비대화형" in w for w in t.warnings)
    out.write_text("test session starts\ncollected 4 items\nE     AssertionError: output type mismatch\n")
    t = trial()
    finalize_trial(t, tmp_path, {"verifier_result": {"rewards": {"reward": 0}}}, duration=10, max_turns=60)
    assert t.failure_reason == "AssertionError: output type mismatch"


def proxy_summary(n=1):
    return dict(
        http_requests=n,
        successful_requests=n,
        measured_requests=n,
        ttft_samples=n,
        usage_samples=n,
        ttft_ms=35,
        tokens_per_sec=12,
        input_tokens=20,
        output_tokens=10,
        cached_tokens=0,
        cache_write_tokens=0,
        reasoning_tokens=0,
    )


def test_compile_diagnostic_separate_from_reward_and_strict(tmp_path):
    t = trial()
    t.harness = HarnessKind.OMP
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent/ez-bench-stream.jsonl").write_text(
        stream([{"type": "turn_start"}, {"type": "turn_end", "usage": {"input": 20}}] * 16)
    )
    logs = tmp_path / "verifier"
    logs.mkdir()
    (logs / "test-stdout.txt").write_text("CMake Error: setup\nfile.cpp:1: warning: message\n")
    (logs / "test-stderr.txt").write_text(
        "file.cpp:3: note: ignored\n/private/source.cpp:17:9: \x1b[31merror:\x1b[0m unexpected '<' "
        "Bearer hidden-value opaque-literal\n"
        + "more.cpp:10: error: next\n" * 2500
        + "X" * 70000
        + "\nCookie: session=private-data\nCMake build failed\n"
    )
    result = {"exception_info": {"exception_type": "RewardFileNotFoundError"}}
    events = finalize_trial(
        t, tmp_path, result, duration=30, max_turns=60, proxy=proxy_summary(16), secrets=("opaque-literal",)
    )
    d = t.diagnostics
    assert t.status == TrialStatus.INFRA_ERROR and t.failure_category == FailureCategory.INFRA_VERIFIER
    assert t.verifier_status == "invalid" and d.score is None
    assert d.verifier_error == "RewardFileNotFoundError" and d.agent_termination == "unknown"
    assert d.submission_issue == "compile_error" and d.build_failed
    assert "compile_error" in d.warning_codes and "build_failed" not in d.warning_codes
    assert "source.cpp:17:9: error: unexpected" in d.first_diagnostic
    assert "source.cpp" not in t.verifier_output and t.verifier_output.endswith("CMake build failed")
    assert len(t.verifier_output) <= 20001 and len(d.first_diagnostic) <= 500
    assert d.proxy_complete and d.harness_complete and not complete_metering(t)
    publish_evidence(tmp_path / "saved", t, result, ("opaque-literal",))
    saved = "".join(f.read_text() for f in (tmp_path / "saved").iterdir())
    for marker in ("hidden-value", "private-data", "opaque-literal"):
        assert marker not in saved + t.model_dump_json() + json.dumps(events)
    r = diagnostic_run()
    matrix = build_comparison_matrix(r, [t, trial().model_copy(update={"status": TrialStatus.RUNNING})])
    cell = matrix.overall_by_target[0]
    assert cell.evaluated_trials == cell.efficiency_trials == cell.complete_trials == 0
    assert cell.pass_rate is None and cell.infra_error_trials == 1 and cell.http_requests == 16
    assert cell.finished_trials == cell.proxy_complete_trials == cell.harness_complete_trials == 1
    doc = render_static_html_report(r, matrix, [t])
    assert "17행 9열" in doc and "compile_error" in doc and "RewardFileNotFoundError" in doc
    assert "/private" not in doc and "CMake build failed" not in doc


def diagnostic_run():
    return RunRecord(
        id="run1",
        name="test",
        preset="sanity",
        metrics_version=2,
        status="completed",
        benchmarks=["ez-sanity"],
        target_ids=["test"],
        total_trials=1,
        guardrails={"strict_metering": True},
        targets_snapshot=[
            TargetSpec(id="test", name="Test", harness="pi", model="demo/model", provider_version="1.2.0")
        ],
    )


def test_pass_with_nonzero_exit_and_input_required(tmp_path):
    t = trial()
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent/ez-bench-stream.jsonl").write_text(
        stream(
            [
                {"type": "step_start"},
                {"type": "step_finish"},
                {
                    "type": "error",
                    "message": "Cancelled a request for input this run cannot answer: Web Search",
                },
                {"type": "error", "message": "exit 1"},
            ]
        )
    )
    result = {
        "exception_info": {"exception_type": "NonZeroAgentExitCodeError"},
        "agent_info": {"version": "opencode v1.2.0"},
        "verifier_result": {"rewards": {"reward": 1}},
    }
    finalize_trial(
        t, tmp_path, result, duration=2, max_turns=5, proxy=proxy_summary(), provider_version="1.2.0"
    )
    d = t.diagnostics
    assert t.status == TrialStatus.PASSED and t.failure_category == FailureCategory.NONE
    assert d.score == 1 and d.version_status == "match"
    assert d.proxy_complete and not d.harness_complete
    assert set(d.warning_codes) == {"nonzero_exit", "input_required", "partial_harness"}
    assert "Web Search" in "".join(t.warnings)
    matrix = build_comparison_matrix(diagnostic_run(), [t])
    c = matrix.overall_by_target[0]
    assert c.pass_rate == 1 and c.efficiency_trials == c.complete_trials == 0 and c.avg_ttft_ms is None
    assert c.proxy_complete_trials == 1 and c.harness_complete_trials == 0
    doc = render_static_html_report(diagnostic_run(), matrix, [t])
    assert "input_required" in doc and "Web Search" in doc


@pytest.mark.parametrize(
    ("reported", "status"),
    [("0.0.0", "unknown"), ("pi v0.0.0", "unknown"), ("1.2.01", "mismatch"), ("1.2.0", "match")],
)
def test_versions_and_independent_harness(tmp_path, reported, status):
    t = trial()
    t.harness = HarnessKind.PI
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent/ez-bench-stream.jsonl").write_text(
        stream([{"type": "turn_start"}, {"type": "turn_end", "usage": {"output": 1}}])
    )
    finalize_trial(
        t,
        tmp_path,
        {"agent_info": {"version": reported}, "verifier_result": {"rewards": {"reward": 0}}},
        duration=2,
        max_turns=5,
        provider_version="1.2.0",
        proxy={**proxy_summary(), "usage_samples": 0},
    )
    assert t.diagnostics.version_status == status and t.harness_version == reported
    assert t.diagnostics.harness_complete and not t.diagnostics.proxy_complete
    assert t.diagnostics.score == 0 and t.failure_category == FailureCategory.MODEL_TEST_FAIL


def test_v2_reanalysis_preserves_attempts_original_and_score(tmp_path):
    app = create_app(paths=BenchPaths.resolve())
    with TestClient(app) as client:
        store = app.state.store
        store.create_run(diagnostic_run())
        t = trial()
        t.metrics_version = 2
        t.harness = HarnessKind.PI
        t.harness_version = "0.0.0"
        t.status = TrialStatus.INFRA_ERROR
        t.failure_category = FailureCategory.INFRA_VERIFIER
        t.termination_reason = "RewardFileNotFoundError"
        t.verifier_status = "invalid"
        t.verifier_output = "main.cc:2: error: unexpected end"
        store.upsert_trial(t)
        store.write_trace_events(t.run_id, t.id, [{"type": "error", "detail": "first"}], attempt=1)
        t.attempt = 2
        t.verifier_output = "CMake build failed"
        t.effective_timeout_sec = 81
        store.upsert_trial(t)
        before = store.get_trial(t.id)
        run_before = store.get_run(t.run_id)
        assert before.diagnostics is None
        reply = client.post("/api/runs/run1/reanalyze")
        rid = reply.json()["run"]["id"]
        copied = store.list_trials(rid)[0]
        assert copied.metrics == t.metrics and copied.effective_timeout_sec == 81
        assert copied.status == t.status and copied.failure_category == t.failure_category
        assert copied.diagnostics.build_failed and not copied.diagnostics.submission_issue
        assert {"verifier_invalid", "build_failed", "version_unknown"} <= set(
            copied.diagnostics.warning_codes
        )
        assert (
            copied.diagnostics.version_status == "unknown" and copied.diagnostics.provider_version == "1.2.0"
        )
        assert (
            not copied.diagnostics.first_diagnostic
            and "compile_error" not in copied.diagnostics.warning_codes
        )
        assert client.post(f"/api/runs/{rid}/reanalyze").status_code == 409
        trace = client.get(f"/api/runs/{rid}/trials/{copied.id}/trace?attempt=1").json()
        assert trace["attempts"] == [1, 2] and trace["events"][0]["detail"] == "first"
        assert trace["trial"]["diagnostics"]["submission_issue"] == "compile_error"
        out = CliRunner().invoke(cli, ["trials", rid])
        assert json.loads(out.stdout)[0]["diagnostics"] == copied.diagnostics.model_dump()
        assert "빌드 실패 · 원인 미상" in client.get(f"/api/runs/{rid}/report.html").text
        assert store.get_trial(t.id) == before and store.get_run(t.run_id) == run_before
        assert all(a.diagnostics is None for a in store.attempts(t.id))
        assert store.reset_trials_for_retry(t.run_id, infra_only=True)[0].diagnostics is None


@pytest.mark.parametrize(("harness", "tool"), [("opencode", "read.read"), ("pi", "bash.bash")])
def test_failed_repeated_tool_names_are_evidence_only(tmp_path, harness, tool):
    record = trial()
    record.harness = HarnessKind(harness)
    folder = tmp_path / "agent"
    folder.mkdir()
    events = [
        {
            "type": "tool_use",
            "part": {"type": "tool", "tool": tool, "callID": "bad", "state": {"status": "error"}},
        },
        {"type": "tool_execution_end", "toolName": tool, "toolCallId": "bad", "isError": True},
        {"type": "tool_execution_end", "toolName": tool, "toolCallId": "success"},
        {"type": "tool_execution_end", "toolName": "namespace.read", "toolCallId": "other", "isError": True},
    ]
    (folder / "ez-bench-stream.jsonl").write_text(stream(events))
    trace = finalize_trial(
        record, tmp_path, {"verifier_result": {"rewards": {"reward": 1}}}, duration=2, max_turns=9
    )
    assert record.status == TrialStatus.PASSED and record.diagnostics.repeated_tool_name_errors == 1
    assert record.metrics.tool_calls == 3 and record.metrics.tool_errors == 2
    assert [ev["tool"] for ev in trace if ev.get("issue") == "repeated_tool_name"] == [tool]


def test_omp_nested_tool_and_usage_envelopes_are_not_additive(tmp_path):
    folder = tmp_path / "agent"
    folder.mkdir()
    parent = {"id": "p1", "role": "assistant", "usage": {"input": 70, "output": 10}}
    child = {"id": "child", "role": "assistant", "usage": {"input": 20, "output": 5}}
    result = {"role": "toolResult", "details": {"messages": [child], "usage": child["usage"]}}
    final = {**parent, "id": "p2"}
    log = stream(
        [
            {"type": "turn_start"},
            {"type": "message_update", "usage": parent["usage"]},
            {"type": "message_end", "message": parent},
            {"type": "message_end", "message": parent},
            {"type": "tool_execution_end", "toolCallId": "one", "toolName": "task", "result": result},
            {"type": "tool_result", "toolCallId": "one", "toolName": "task", "result": result},
            {"type": "message_end", "message": result},
            {"type": "turn_end", "message": parent},
            {"type": "turn_start"},
            {"type": "message_end", "message": final},
            {"type": "turn_end", "message": final},
            {"type": "agent_end", "messages": [parent, result, final]},
        ]
    )
    (folder / "ez-bench-stream.jsonl").write_text(log)
    t = trial()
    t.harness = HarnessKind.OMP
    proxy = {**proxy_summary(3), "input_tokens": 160, "output_tokens": 25}
    finalize_trial(t, tmp_path, {}, duration=2, max_turns=20, proxy=proxy)
    assert t.diagnostics.delegation_calls == t.metrics.tool_calls == 1
    assert t.diagnostics.harness_usage_samples == 2 and t.diagnostics.proxy_usage_samples == 3
    assert t.metrics.usage_source == "proxy" and t.metrics.total_tokens == 185
    finalize_trial(t, tmp_path, {}, duration=2, max_turns=20)
    assert t.metrics.usage_source == "harness_json" and t.metrics.total_tokens == 160
    assert t.diagnostics.proxy_usage_samples is None
    assert any("하위 요청" in w for w in t.warnings)
