"""Sanitized event shapes from all three harnesses and interrupted Harbor trials."""

import json
from pathlib import Path

import pytest

from ez_bench.analysis.replay import reanalyze
from ez_bench.config import BenchPaths
from ez_bench.failure_classifier import classify_trial_failure
from ez_bench.models import (
    FailureCategory,
    HarnessKind,
    RunRecord,
    RunStatus,
    TrialMetrics,
    TrialRecord,
    TrialStatus,
)
from ez_bench.redaction import redact_obj
from ez_bench.storage import BenchStore
from ez_bench.telemetry.parser import parse_harness_jsonl
from ez_bench.telemetry.result import finalize_trial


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
