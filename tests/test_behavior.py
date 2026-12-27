"""Small deterministic streams with known timing, token and retry populations."""

import json

import pytest

from ez_bench.models import HarnessKind, TrialRecord
from ez_bench.stats import aggregate_cell
from ez_bench.telemetry.behavior import activity
from ez_bench.telemetry.parser import parse_harness_jsonl
from ez_bench.telemetry.result import merge_metrics


def row():
    return TrialRecord(
        id="t",
        run_id="r",
        target_id="p",
        model="demo",
        harness="pi",
        benchmark_id="b",
        task_id="task",
        status="passed",
    )


def test_action_timing_repeated_attempts_and_recovery():
    events = []
    for i, tool in enumerate(["edit", "edit", "read", "bash", "find", "misc"]):
        events.extend(
            [
                {
                    "type": "tool_execution_start",
                    "toolCallId": str(i),
                    "toolName": tool,
                    "args": {"file": "file1"},
                    "timestamp": 1700000001000 + i * 1000,
                },
                {
                    "type": "tool_execution_end",
                    "toolCallId": str(i),
                    "toolName": tool,
                    "isError": i == 0,
                    "timestamp": 1700000001500 + i * 1000,
                },
            ]
        )
    tel = parse_harness_jsonl("\n".join(map(json.dumps, events)), HarnessKind.PI)
    a = activity(row(), tel.events, "2023-11-14T22:13:20+00:00")
    assert a.calls["edit"] == 2 and a.errors["edit"] == 1
    assert a.categories == {"edit": 2, "read": 1, "shell": 1, "search": 1, "other": 1}
    assert a.edit_recoveries == 1 and a.repeated_calls == 1
    assert a.first_tool_sec == 1 and a.first_edit_sec == 2.5
    assert a.first_error_event == 1 and a.last_success_event == 11
    assert activity(row(), [], None) is None
    assert activity(row(), tel.events, None).first_edit_sec is None


def test_bounded_diagnostics():
    events = [{"type": "tool_result", "tool": "edit", "args": "a", "isError": True}] * 5
    t = row()
    t.diff_status = "unchanged"
    t.termination_reason = "agent_timeout"
    a = activity(t, events, "unknown", "context_length_exceeded invalid_request_error")
    assert set(a.signals) == {
        "context_limit",
        "request_format",
        "repeated_calls",
        "edit_not_recovered",
        "no_change",
        "timeout",
    }


def test_request_populations_and_cost_completeness():
    tel = parse_harness_jsonl(
        '{"type":"step_finish","part":{"tokens":{"input":8,"output":8},"cost":0.08}}', HarnessKind.OPENCODE
    )
    first, second = row(), row()
    first.metrics = merge_metrics(tel, {}, 10, {"request_ttft_ms": [10.0]})
    second.metrics = merge_metrics(
        tel, {}, 2, {"request_ttft_ms": [1.0, 2.0, 3.0], "http_requests": 3, "successful_requests": 3}
    )
    assert first.metrics.cost_known and not second.metrics.cost_known
    cell = aggregate_cell(target_id="p", target_name="P", benchmark_id="b", trials=[first, second])
    assert cell.latency_samples == 4 and cell.request_latency["p50"] == 2.5
    assert cell.request_latency["p95"] == pytest.approx(8.95)
    assert cell.seconds_per_solved == 6 and cell.total_cost_usd is None
